"""SQLite FTS5 + 이중 시간축(Bi-Temporal) 장기 서사 메모리.

설계 원칙 (Galaxy Book 4 Pro 16인치, 28W PL1, 공유 RAM 최적화):
- 매 캡처 쓰기 시 LLM 호출 0회 (불변 로그 append-only 저장).
- 최근 N턴 슬라이딩 윈도우 + FTS5 조회로 현재 유효 상태(`valid_to_turn IS NULL`)만 압축 주입.
- 관계/호칭/어투 변화 추출은 설정 주기(기본 50턴) 또는 장면 전환 트리거 시 백그라운드 비동기 실행.
- 외부 그래프 DB(Neo4j 등) 및 Mem0식 매 턴 LLM 추출 금지.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from config import (
    APP_DIR,
    NARRATIVE_GAME_TITLE,
    NARRATIVE_REFRESH_INTERVAL,
    NARRATIVE_WINDOW_TURNS,
)

NARRATIVE_DB_PATH = APP_DIR / "narrative.db"

_ENTITY_STATE_ATTRS = ("성별", "1인칭", "호칭", "어투", "관계", "gender", "first_person", "honorific", "tone", "relation")
_FTS_TOKEN_RE = re.compile(r"[\w\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sanitize_fts_query(query: str) -> str:
    """FTS5 MATCH 구문 오류를 방지하도록 특수문자를 제거하고 안전 토큰으로 조합."""
    tokens = [t for t in _FTS_TOKEN_RE.findall(query or "") if len(t) >= 2]
    if not tokens:
        cleaned = "".join(ch for ch in (query or "").strip() if ch.isalnum())
        if not cleaned:
            return ""
        tokens = [cleaned]
    # 중복 제거(순서 유지) 및 최대 8개 제한
    unique = list(dict.fromkeys(tokens))[:8]
    return " OR ".join(f'"{t}"' for t in unique)


@dataclass
class NarrativeContext:
    """번역 프롬프트 주입 및 캐시 키 분리용 압축 서사 컨텍스트."""

    recent_turns: list[dict] = field(default_factory=list)
    entity_states: list[dict] = field(default_factory=list)
    glossary: dict[str, str] = field(default_factory=dict)
    context_signature: str = ""
    formatted_prompt: str = ""

    def is_empty(self) -> bool:
        return not (self.recent_turns or self.entity_states or self.glossary)


_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS dialogue_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sync_id         TEXT UNIQUE,
    session_id      TEXT NOT NULL DEFAULT '',
    game_title      TEXT NOT NULL DEFAULT 'default',
    turn_idx        INTEGER NOT NULL,
    speaker_id      TEXT NOT NULL DEFAULT '',
    source_text     TEXT NOT NULL,
    translated_text TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    deleted_at      TEXT
);

CREATE TABLE IF NOT EXISTS entity_states (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sync_id         TEXT UNIQUE,
    game_title      TEXT NOT NULL DEFAULT 'default',
    entity_name     TEXT NOT NULL,
    target_entity   TEXT NOT NULL DEFAULT '',
    attribute       TEXT NOT NULL,
    value           TEXT NOT NULL,
    valid_from_turn INTEGER NOT NULL,
    valid_to_turn   INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    deleted_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_dialogue_log_game_turn
    ON dialogue_log(game_title, turn_idx DESC);
CREATE INDEX IF NOT EXISTS idx_dialogue_log_updated
    ON dialogue_log(updated_at);
CREATE INDEX IF NOT EXISTS idx_entity_states_active
    ON entity_states(game_title, entity_name, valid_to_turn);
CREATE INDEX IF NOT EXISTS idx_entity_states_updated
    ON entity_states(updated_at);
"""


def _create_fts_objects(conn: sqlite3.Connection) -> str:
    """FTS5 가상 테이블 및 동기화 트리거 생성 (trigram 우선, 미지원 시 unicode61 폴백)."""
    for tokenizer in ("trigram", "unicode61"):
        try:
            conn.execute(
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS dialogue_fts USING fts5(
                    source_text,
                    translated_text,
                    speaker_id,
                    game_title,
                    content='dialogue_log',
                    content_rowid='id',
                    tokenize='{tokenizer}'
                )
                """
            )
            conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS trg_dialogue_log_ai AFTER INSERT ON dialogue_log BEGIN
                    INSERT INTO dialogue_fts(rowid, source_text, translated_text, speaker_id, game_title)
                    VALUES (new.id, new.source_text, new.translated_text, new.speaker_id, new.game_title);
                END;
                CREATE TRIGGER IF NOT EXISTS trg_dialogue_log_ad AFTER DELETE ON dialogue_log BEGIN
                    INSERT INTO dialogue_fts(dialogue_fts, rowid, source_text, translated_text, speaker_id, game_title)
                    VALUES ('delete', old.id, old.source_text, old.translated_text, old.speaker_id, old.game_title);
                END;
                CREATE TRIGGER IF NOT EXISTS trg_dialogue_log_au AFTER UPDATE ON dialogue_log BEGIN
                    INSERT INTO dialogue_fts(dialogue_fts, rowid, source_text, translated_text, speaker_id, game_title)
                    VALUES ('delete', old.id, old.source_text, old.translated_text, old.speaker_id, old.game_title);
                    INSERT INTO dialogue_fts(rowid, source_text, translated_text, speaker_id, game_title)
                    VALUES (new.id, new.source_text, new.translated_text, new.speaker_id, new.game_title);
                END;
                """
            )
            return tokenizer
        except sqlite3.OperationalError:
            conn.execute("DROP TABLE IF EXISTS dialogue_fts")
            continue
    return ""


class NarrativeMemory:
    """SQLite FTS5 + Bi-Temporal 장기 서사 메모리 저장소."""

    def __init__(
        self,
        path: Path | str = NARRATIVE_DB_PATH,
        *,
        default_game_title: str = NARRATIVE_GAME_TITLE,
        default_session_id: str | None = None,
    ):
        db_path = Path(path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._path = db_path
        self._lock = threading.RLock()
        self._default_game_title = (default_game_title or "default").strip() or "default"
        self._default_session_id = (default_session_id or uuid.uuid4().hex[:12]).strip()
        self._refresh_in_flight = False
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.fts_tokenizer = ""
        try:
            with self._lock:
                try:
                    self.conn.execute("PRAGMA journal_mode=WAL")
                    self.conn.execute("PRAGMA synchronous=NORMAL")
                except sqlite3.Error:
                    pass
                self.conn.executescript(_BASE_SCHEMA)
                self._migrate()
        except Exception:
            self.conn.close()
            raise

    def __enter__(self) -> NarrativeMemory:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _migrate(self) -> None:
        """기존 DB 마이그레이션(멱등): sync 메타 컬럼 보강 및 FTS5 테이블 생성."""
        for table in ("dialogue_log", "entity_states"):
            cols = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if "sync_id" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN sync_id TEXT")
            if "updated_at" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN updated_at TEXT DEFAULT ''")
            if "deleted_at" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN deleted_at TEXT")
            self.conn.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_sync_id ON {table}(sync_id)"
            )
            missing = self.conn.execute(
                f"SELECT id FROM {table} WHERE sync_id IS NULL OR sync_id = ''"
            ).fetchall()
            for row in missing:
                self.conn.execute(
                    f"UPDATE {table} SET sync_id = ? WHERE id = ?",
                    (str(uuid.uuid4()), row["id"]),
                )
            now = _utc_now_iso()
            self.conn.execute(
                f"UPDATE {table} SET updated_at = ? WHERE updated_at IS NULL OR updated_at = ''",
                (now,),
            )

        self.fts_tokenizer = _create_fts_objects(self.conn)
        self.conn.commit()

    def _resolve_game(self, game_title: str | None) -> str:
        return (game_title or self._default_game_title).strip() or "default"

    def _next_turn_idx(self, game_title: str) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(turn_idx), 0) AS max_turn FROM dialogue_log WHERE game_title = ?",
            (game_title,),
        ).fetchone()
        return int(row["max_turn"] or 0) + 1

    def get_current_turn_idx(self, game_title: str | None = None) -> int:
        game = self._resolve_game(game_title)
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(turn_idx), 0) AS max_turn FROM dialogue_log WHERE game_title = ?",
                (game,),
            ).fetchone()
            return int(row["max_turn"] or 0)

    def append_turn(
        self,
        source_text: str,
        translated_text: str = "",
        *,
        speaker_id: str = "",
        game_title: str | None = None,
        session_id: str | None = None,
    ) -> int:
        """대사를 불변 로그로 저장하고 할당된 turn_idx를 반환 (LLM 호출 0회)."""
        src = (source_text or "").strip()
        if not src:
            return 0
        game = self._resolve_game(game_title)
        sess = (session_id or self._default_session_id).strip()
        now = _utc_now_iso()
        sync_id = str(uuid.uuid4())
        with self._lock:
            turn_idx = self._next_turn_idx(game)
            self.conn.execute(
                """
                INSERT INTO dialogue_log
                    (sync_id, session_id, game_title, turn_idx, speaker_id,
                     source_text, translated_text, created_at, updated_at, deleted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    sync_id,
                    sess,
                    game,
                    turn_idx,
                    (speaker_id or "").strip(),
                    src,
                    (translated_text or "").strip(),
                    now,
                    now,
                ),
            )
            self.conn.commit()
            return turn_idx

    def get_recent_turns(
        self,
        limit: int = NARRATIVE_WINDOW_TURNS,
        *,
        game_title: str | None = None,
        session_id: str | None = None,
    ) -> list[dict]:
        """최근 N턴 대사를 시간순(오래된 것→최신)으로 반환."""
        if limit <= 0:
            return []
        game = self._resolve_game(game_title)
        conditions = ["game_title = ?", "deleted_at IS NULL"]
        params: list = [game]
        if session_id:
            conditions.append("session_id = ?")
            params.append(session_id)
        params.append(int(limit))
        sql = (
            f"SELECT * FROM dialogue_log WHERE {' AND '.join(conditions)} "
            "ORDER BY turn_idx DESC, id DESC LIMIT ?"
        )
        with self._lock:
            rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def search_dialogue(
        self,
        query: str,
        *,
        game_title: str | None = None,
        limit: int = 5,
    ) -> list[dict]:
        """FTS5 기반 과거 대사 고속 조회 (미지원 환경에서는 LIKE 폴백)."""
        clean_q = (query or "").strip()
        if not clean_q or limit <= 0:
            return []
        game = self._resolve_game(game_title)
        with self._lock:
            if self.fts_tokenizer:
                fts_q = _sanitize_fts_query(clean_q)
                if fts_q:
                    try:
                        rows = self.conn.execute(
                            """
                            SELECT d.* FROM dialogue_fts f
                            JOIN dialogue_log d ON d.id = f.rowid
                            WHERE dialogue_fts MATCH ?
                              AND d.game_title = ?
                              AND d.deleted_at IS NULL
                            ORDER BY d.turn_idx DESC
                            LIMIT ?
                            """,
                            (fts_q, game, int(limit)),
                        ).fetchall()
                        if rows:
                            return [dict(r) for r in rows]
                    except sqlite3.OperationalError:
                        pass
            # trigram 최소 길이(3자) 미만의 짧은 일본어 단어 등은 LIKE 보조 조회로 보장
            like = f"%{clean_q}%"
            rows = self.conn.execute(
                """
                SELECT * FROM dialogue_log
                WHERE game_title = ?
                  AND deleted_at IS NULL
                  AND (source_text LIKE ? OR translated_text LIKE ? OR speaker_id LIKE ?)
                ORDER BY turn_idx DESC
                LIMIT ?
                """,
                (game, like, like, like, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_entity_state(
        self,
        entity_name: str,
        attribute: str,
        value: str,
        *,
        target_entity: str = "",
        turn_idx: int | None = None,
        game_title: str | None = None,
    ) -> str:
        """Bi-Temporal 상태 갱신: 기존 활성 상태가 다르면 valid_to_turn을 닫고 새 행 삽입."""
        ent = (entity_name or "").strip()
        attr = (attribute or "").strip()
        val = (value or "").strip()
        tgt = (target_entity or "").strip()
        if not ent or not attr or not val:
            return ""
        game = self._resolve_game(game_title)
        now = _utc_now_iso()
        with self._lock:
            effective_turn = (
                int(turn_idx) if turn_idx is not None else self.get_current_turn_idx(game)
            )
            active_rows = self.conn.execute(
                """
                SELECT id, sync_id, value FROM entity_states
                WHERE game_title = ?
                  AND entity_name = ?
                  AND target_entity = ?
                  AND attribute = ?
                  AND valid_to_turn IS NULL
                  AND deleted_at IS NULL
                ORDER BY valid_from_turn DESC, id DESC
                """,
                (game, ent, tgt, attr),
            ).fetchall()
            if active_rows:
                if len(active_rows) == 1 and str(active_rows[0]["value"]) == val:
                    return str(active_rows[0]["sync_id"] or "")
                self.conn.execute(
                    """
                    UPDATE entity_states
                    SET valid_to_turn = ?, updated_at = ?
                    WHERE game_title = ?
                      AND entity_name = ?
                      AND target_entity = ?
                      AND attribute = ?
                      AND valid_to_turn IS NULL
                      AND deleted_at IS NULL
                    """,
                    (effective_turn, now, game, ent, tgt, attr),
                )
            new_sync_id = str(uuid.uuid4())
            self.conn.execute(
                """
                INSERT INTO entity_states
                    (sync_id, game_title, entity_name, target_entity, attribute, value,
                     valid_from_turn, valid_to_turn, created_at, updated_at, deleted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, NULL)
                """,
                (new_sync_id, game, ent, tgt, attr, val, effective_turn, now, now),
            )
            self.conn.commit()
            return new_sync_id

    def get_active_entity_states(
        self,
        *,
        game_title: str | None = None,
        entity_names: list[str] | set[str] | None = None,
    ) -> list[dict]:
        """현재 유효 상태(valid_to_turn IS NULL AND deleted_at IS NULL)만 조회."""
        game = self._resolve_game(game_title)
        conditions = [
            "game_title = ?",
            "valid_to_turn IS NULL",
            "deleted_at IS NULL",
        ]
        params: list = [game]
        if entity_names:
            names = [n.strip() for n in entity_names if n and n.strip()]
            if not names:
                return []
            placeholders = ", ".join("?" for _ in names)
            conditions.append(
                f"(entity_name IN ({placeholders}) OR target_entity IN ({placeholders}))"
            )
            params.extend(names)
            params.extend(names)
        sql = (
            f"SELECT * FROM entity_states WHERE {' AND '.join(conditions)} "
            "ORDER BY entity_name ASC, attribute ASC, valid_from_turn DESC"
        )
        with self._lock:
            rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def get_entity_history(
        self,
        entity_name: str,
        *,
        attribute: str | None = None,
        game_title: str | None = None,
    ) -> list[dict]:
        """특정 엔티티의 Bi-Temporal 변경 이력 전체 반환."""
        game = self._resolve_game(game_title)
        conditions = ["game_title = ?", "entity_name = ?", "deleted_at IS NULL"]
        params: list = [game, (entity_name or "").strip()]
        if attribute:
            conditions.append("attribute = ?")
            params.append(attribute.strip())
        sql = (
            f"SELECT * FROM entity_states WHERE {' AND '.join(conditions)} "
            "ORDER BY valid_from_turn ASC, id ASC"
        )
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def build_prompt_context(
        self,
        current_text: str,
        *,
        speaker_id: str = "",
        game_title: str | None = None,
        window_turns: int = NARRATIVE_WINDOW_TURNS,
    ) -> NarrativeContext:
        """최근 N턴 + FTS5/문자열 매칭 기반 유효 상태를 압축 요약해 프롬프트 컨텍스트 생성."""
        game = self._resolve_game(game_title)
        cur = (current_text or "").strip()
        spk = (speaker_id or "").strip()

        recent = self.get_recent_turns(limit=window_turns, game_title=game)
        all_active = self.get_active_entity_states(game_title=game)

        # 현재 문장 + 최근 대사 + 화자명에서 언급된 엔티티 식별
        corpus_parts = [cur, spk]
        for t in recent:
            corpus_parts.append(str(t.get("source_text") or ""))
            corpus_parts.append(str(t.get("speaker_id") or ""))
        corpus = "\n".join(p for p in corpus_parts if p)

        # FTS5 조회 결과의 화자/원문도 매칭 풀에 추가
        if cur:
            for hit in self.search_dialogue(cur, game_title=game, limit=3):
                h_spk = str(hit.get("speaker_id") or "")
                if h_spk:
                    corpus += f"\n{h_spk}"

        matched_states: list[dict] = []
        glossary: dict[str, str] = {}
        for st in all_active:
            ent = str(st.get("entity_name") or "").strip()
            tgt = str(st.get("target_entity") or "").strip()
            attr = str(st.get("attribute") or "").strip()
            val = str(st.get("value") or "").strip()
            if (ent and ent in corpus) or (tgt and tgt in corpus) or (spk and ent == spk):
                matched_states.append(st)
                if not tgt and attr in ("glossary", "용어", "번역") and ent:
                    glossary[ent] = val

        # 압축 프롬프트 조립
        lines: list[str] = []
        if recent:
            lines.append("[이전 문맥]")
            for t in recent:
                t_spk = str(t.get("speaker_id") or "").strip()
                src = str(t.get("source_text") or "").strip()
                tr = str(t.get("translated_text") or "").strip()
                prefix = f"{t_spk}: " if t_spk else ""
                if tr:
                    lines.append(f"- {prefix}{src} => {tr}")
                else:
                    lines.append(f"- {prefix}{src}")

        if matched_states:
            lines.append("[인물·호칭·어투]")
            for st in matched_states:
                ent = st.get("entity_name") or ""
                tgt = st.get("target_entity") or ""
                attr = st.get("attribute") or ""
                val = st.get("value") or ""
                if tgt:
                    lines.append(f"- {ent}→{tgt} {attr}: {val}")
                else:
                    lines.append(f"- {ent} {attr}: {val}")

        formatted = "\n".join(lines).strip()
        if not formatted:
            return NarrativeContext()

        sig_payload = "\n".join(
            [
                game,
                "|".join(
                    f"{t.get('turn_idx')}:{t.get('speaker_id')}:{t.get('source_text')}"
                    for t in recent
                ),
                "|".join(
                    f"{s.get('entity_name')}:{s.get('target_entity')}:{s.get('attribute')}:{s.get('value')}"
                    for s in matched_states
                ),
            ]
        )
        context_sig = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:12]
        return NarrativeContext(
            recent_turns=recent,
            entity_states=matched_states,
            glossary=glossary,
            context_signature=context_sig,
            formatted_prompt=formatted,
        )

    @staticmethod
    def should_refresh_relations(
        turn_idx: int, interval: int = NARRATIVE_REFRESH_INTERVAL
    ) -> bool:
        """설정된 턴 주기(기본 50턴)마다만 백그라운드 관계 갱신 수행."""
        return turn_idx > 0 and interval > 0 and (turn_idx % interval == 0)

    def schedule_relation_refresh(
        self,
        extractor_fn: Callable[[list[dict], list[dict]], list[dict]],
        *,
        game_title: str | None = None,
        window_turns: int = NARRATIVE_REFRESH_INTERVAL,
        force: bool = False,
        callback: Callable[[int], None] | None = None,
    ) -> bool:
        """비동기 관계 변화분 추출 훅: 백그라운드 스레드에서 실행 후 Bi-Temporal 갱신."""
        game = self._resolve_game(game_title)
        cur_turn = self.get_current_turn_idx(game)
        if not force and not self.should_refresh_relations(cur_turn, window_turns):
            return False
        with self._lock:
            if self._refresh_in_flight:
                return False
            self._refresh_in_flight = True

        def _worker() -> None:
            applied = 0
            try:
                turns = self.get_recent_turns(limit=window_turns, game_title=game)
                active = self.get_active_entity_states(game_title=game)
                updates = extractor_fn(turns, active) or []
                for upd in updates:
                    if not isinstance(upd, dict):
                        continue
                    ent = str(upd.get("entity_name") or "").strip()
                    attr = str(upd.get("attribute") or "").strip()
                    val = str(upd.get("value") or "").strip()
                    tgt = str(upd.get("target_entity") or "").strip()
                    if ent and attr and val:
                        self.upsert_entity_state(
                            ent,
                            attr,
                            val,
                            target_entity=tgt,
                            turn_idx=upd.get("turn_idx", cur_turn),
                            game_title=game,
                        )
                        applied += 1
            except Exception:  # noqa: BLE001
                pass
            finally:
                with self._lock:
                    self._refresh_in_flight = False
                if callback is not None:
                    try:
                        callback(applied)
                    except Exception:  # noqa: BLE001
                        pass

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def close(self) -> None:
        with self._lock:
            self.conn.close()
