"""단어장(저장 후 복습) 저장소 (SQLite).

개선 사항:
1. ORDER BY 화이트리스트 검증으로 SQL 인젝션 취약점 제거.
2. 스레드 안전성(check_same_thread=False + RLock) 확보.
3. 오버레이 기등록 단어 배지(★) 표시용 has_lemma(), get_saved_lemmas() 추가.
4. 단어장 창 인라인 편집용 update_word() 및 ★ 중요 단어 필터 지원.
5. 검색 대상에 reading(히라가나 읽기)과 context(예문) 추가.
"""

from __future__ import annotations

import csv
import hashlib
import html
import json
import sqlite3
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from config import APP_DIR

# 사용자 홈에 저장 — frozen exe 에선 __file__ 이 번들 내부(쓰기 불가)라 거기 못 만듦
DB_PATH = APP_DIR / "userdata.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS saved_words (
  id          INTEGER PRIMARY KEY,
  lemma       TEXT UNIQUE,     -- 중복제거 키 (구절은 표면 구절 문자열)
  surface     TEXT,            -- 처음 본 표면형
  reading     TEXT,
  pos         TEXT,
  gloss       TEXT,            -- 사전 뜻
  explanation TEXT,            -- LLM 한국어 설명(있으면)
  context     TEXT,            -- 원문 문장(문맥)
  seen_count  INTEGER DEFAULT 1,
  first_seen  TEXT,            -- ISO 타임스탬프
  last_seen   TEXT,
  starred     INTEGER DEFAULT 0,
  -- SRS(간격반복) 스케줄. due NULL = 신규 = 즉시 복습 대상.
  srs_due      TEXT,
  srs_interval INTEGER DEFAULT 0,
  srs_ease     REAL DEFAULT 2.5,
  srs_reps     INTEGER DEFAULT 0,
  srs_lapses   INTEGER DEFAULT 0,
  jlpt         TEXT DEFAULT '',
  refined      INTEGER DEFAULT 0,
  sync_id      TEXT UNIQUE,
  updated_at   TEXT DEFAULT '',
  deleted_at   TEXT
);

CREATE TABLE IF NOT EXISTS review_logs (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  sync_id            TEXT UNIQUE,
  card_id            INTEGER NOT NULL,
  card_sync_id       TEXT NOT NULL DEFAULT '',
  reviewed_at_ms     INTEGER NOT NULL,
  rating             INTEGER NOT NULL,
  elapsed_days       REAL DEFAULT 0.0,
  scheduled_days     INTEGER DEFAULT 0,
  answer_time_ms     INTEGER DEFAULT 0,
  grade_time_ms      INTEGER DEFAULT 0,
  daily_review_count INTEGER DEFAULT 0,
  daily_new_count    INTEGER DEFAULT 0,
  sibling_group_id   TEXT DEFAULT '',
  updated_at         TEXT NOT NULL,
  deleted_at         TEXT
);
"""

_SRS_COLUMNS = [
    ("srs_due", "TEXT"),
    ("srs_interval", "INTEGER DEFAULT 0"),
    ("srs_ease", "REAL DEFAULT 2.5"),
    ("srs_reps", "INTEGER DEFAULT 0"),
    ("srs_lapses", "INTEGER DEFAULT 0"),
    ("jlpt", "TEXT DEFAULT ''"),
    ("refined", "INTEGER DEFAULT 0"),
    ("sync_id", "TEXT"),
    ("updated_at", "TEXT DEFAULT ''"),
    ("deleted_at", "TEXT"),
]

_ALLOWED_ORDERS = {
    "last_seen DESC": "last_seen DESC, id DESC",
    "last_seen ASC": "last_seen ASC, id ASC",
    "first_seen DESC": "first_seen DESC, id DESC",
    "first_seen ASC": "first_seen ASC, id ASC",
    "seen_count DESC": "seen_count DESC, last_seen DESC",
    "lemma ASC": "lemma ASC",
    "srs_due ASC": "(srs_due IS NULL) DESC, srs_due ASC, last_seen DESC",
}


@dataclass
class Saved:
    lemma: str
    surface: str = ""
    reading: str = ""
    pos: str = ""
    gloss: str = ""
    explanation: str = ""
    context: str = ""
    jlpt: str = ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def compute_sibling_group_id(context: str = "", lemma: str = "") -> str:
    """동일 출처 문장 또는 동일 핵심 한자를 공유하는 형제 카드 식별자 생성."""
    ctx_first = (context or "").strip().splitlines()[0].strip() if (context or "").strip() else ""
    if ctx_first:
        return "ctx:" + hashlib.sha256(ctx_first.encode("utf-8")).hexdigest()[:12]
    kanji_chars = sorted(
        {ch for ch in (lemma or "") if "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"}
    )
    if kanji_chars:
        return "kanji:" + hashlib.sha256("".join(kanji_chars).encode("utf-8")).hexdigest()[:12]
    if lemma and lemma.strip():
        return "lemma:" + hashlib.sha256(lemma.strip().encode("utf-8")).hexdigest()[:12]
    return ""


_MAX_CONTEXTS = 3
LEECH_LAPSE_THRESHOLD = 4
_STRUCTURED_TAGS = ("[핵심]", "[문맥]", "[한자]")


def _is_structured_explanation(text: str | None) -> bool:
    s = text or ""
    return any(tag in s for tag in _STRUCTURED_TAGS)


def _normalize_jlpt(jlpt: str | None, default: str = "") -> str:
    val = (jlpt or "").strip().upper()
    return val if val else default


def _sanitize_csv_cell(val):
    if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@"):
        return f"'{val}"
    return val


def _ankiconnect_invoke(
    url: str, action: str, params: dict | None = None, timeout_sec: float = 5.0
):
    payload = {"action": action, "version": 6, "params": params or {}}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("error"):
        raise RuntimeError(f"AnkiConnect {action} 실패: {data['error']}")
    return data.get("result")


def _merge_contexts(existing: str, incoming: str, limit: int = _MAX_CONTEXTS) -> str:
    """기존 예문과 새 예문을 중복 없이 최대 limit개까지 줄바꿈(\\n)으로 누적."""
    items: list[str] = []
    seen: set[str] = set()
    for block in (existing or "", incoming or ""):
        for line in block.splitlines():
            clean = line.strip()
            if clean and clean not in seen:
                seen.add(clean)
                items.append(clean)
                if len(items) >= limit:
                    return "\n".join(items)
    return "\n".join(items)


class VocabStore:
    def __init__(self, path: Path | str = DB_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:
            with self._lock:
                try:
                    self.conn.execute("PRAGMA journal_mode=WAL")
                    self.conn.execute("PRAGMA synchronous=NORMAL")
                except sqlite3.Error:
                    pass
                self.conn.executescript(_SCHEMA)
                self._migrate()
        except Exception:
            self.conn.close()
            raise

    def __enter__(self) -> VocabStore:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _migrate(self) -> None:
        """기존 DB에 SRS 컬럼이 없으면 추가(멱등). 기존 행·데이터 보존."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(saved_words)")}
        for name, decl in _SRS_COLUMNS:
            if name not in have:
                self.conn.execute(f"ALTER TABLE saved_words ADD COLUMN {name} {decl}")
        self.conn.execute(
            "UPDATE saved_words SET srs_due = substr(srs_due, 1, 10) "
            "WHERE srs_due IS NOT NULL AND length(srs_due) > 10"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_saved_words_srs_due ON saved_words(srs_due)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_saved_words_last_seen ON saved_words(last_seen DESC)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_saved_words_jlpt ON saved_words(jlpt)"
        )
        missing_words = self.conn.execute(
            "SELECT id FROM saved_words WHERE sync_id IS NULL OR sync_id = ''"
        ).fetchall()
        for r in missing_words:
            self.conn.execute(
                "UPDATE saved_words SET sync_id = ? WHERE id = ?",
                (str(uuid.uuid4()), r["id"]),
            )
        missing_updated = self.conn.execute(
            "SELECT id FROM saved_words WHERE updated_at IS NULL OR updated_at = '' ORDER BY id ASC"
        ).fetchall()
        base_dt = datetime.now(timezone.utc)
        for i, r in enumerate(missing_updated):
            ts_str = (
                (base_dt + timedelta(milliseconds=i))
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
            self.conn.execute(
                "UPDATE saved_words SET updated_at = ? WHERE id = ?",
                (ts_str, r["id"]),
            )
        rl_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(review_logs)")}
        if "card_sync_id" not in rl_cols:
            self.conn.execute(
                "ALTER TABLE review_logs ADD COLUMN card_sync_id TEXT NOT NULL DEFAULT ''"
            )
        self.conn.execute(
            """
            UPDATE review_logs
            SET card_sync_id = COALESCE(
                (SELECT sw.sync_id FROM saved_words sw WHERE sw.id = review_logs.card_id),
                ''
            )
            WHERE card_sync_id IS NULL OR card_sync_id = ''
            """
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_words_sync_id ON saved_words(sync_id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_saved_words_updated_at ON saved_words(updated_at)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_logs_card_id ON review_logs(card_id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_logs_card_sync_id ON review_logs(card_sync_id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_logs_reviewed_at ON review_logs(reviewed_at_ms)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_logs_updated_at ON review_logs(updated_at)"
        )
        self.conn.commit()

    def save(self, e: Saved) -> None:
        """있으면 seen_count+1·last_seen 갱신 및 새 예문 누적(최대 3개), 없으면 삽입(UPSERT)."""
        lemma = (e.lemma or "").strip() or (e.surface or "").strip()
        if not lemma:
            raise ValueError("lemma must not be empty")
        surface = (e.surface or "").strip() or lemma
        now = _now()
        now_utc = _utc_now_iso()
        jlpt_val = _normalize_jlpt(getattr(e, "jlpt", ""), default="")
        incoming_exp = (e.explanation or "").strip()
        with self._lock:
            row = self.conn.execute(
                "SELECT context, explanation, deleted_at FROM saved_words WHERE lemma = ?", (lemma,)
            ).fetchone()
            was_deleted = row is not None and row["deleted_at"] is not None
            merged_context = (
                (e.context or "").strip()
                if was_deleted
                else (
                    _merge_contexts(row["context"] or "", e.context or "")
                    if row is not None
                    else (e.context or "").strip()
                )
            )
            if row is not None and not was_deleted:
                existing_exp = (row["explanation"] or "").strip()
                if not incoming_exp or (
                    _is_structured_explanation(existing_exp)
                    and not _is_structured_explanation(incoming_exp)
                ):
                    merged_explanation = existing_exp
                else:
                    merged_explanation = incoming_exp
            else:
                merged_explanation = incoming_exp
            is_refined = 1 if _is_structured_explanation(merged_explanation) else 0
            self.conn.execute(
                """
                INSERT INTO saved_words
                    (lemma, surface, reading, pos, gloss, explanation, context,
                     first_seen, last_seen, jlpt, refined, sync_id, updated_at, deleted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(lemma) DO UPDATE SET
                    surface      = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN excluded.surface ELSE saved_words.surface END,
                    pos          = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN excluded.pos ELSE saved_words.pos END,
                    seen_count   = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN 1 ELSE seen_count + 1 END,
                    first_seen   = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN excluded.first_seen ELSE saved_words.first_seen END,
                    last_seen    = excluded.last_seen,
                    starred      = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN 0 ELSE saved_words.starred END,
                    srs_due      = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN NULL ELSE saved_words.srs_due END,
                    srs_interval = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN 0 ELSE saved_words.srs_interval END,
                    srs_ease     = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN 2.5 ELSE saved_words.srs_ease END,
                    srs_reps     = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN 0 ELSE saved_words.srs_reps END,
                    srs_lapses   = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN 0 ELSE saved_words.srs_lapses END,
                    gloss        = CASE WHEN saved_words.deleted_at IS NOT NULL OR COALESCE(saved_words.gloss, '') = ''
                                        THEN excluded.gloss ELSE saved_words.gloss END,
                    explanation  = CASE WHEN saved_words.deleted_at IS NOT NULL OR excluded.explanation != ''
                                        THEN excluded.explanation ELSE saved_words.explanation END,
                    reading      = CASE WHEN saved_words.deleted_at IS NOT NULL OR COALESCE(saved_words.reading, '') = ''
                                        THEN excluded.reading ELSE saved_words.reading END,
                    context      = CASE WHEN saved_words.deleted_at IS NOT NULL OR excluded.context != ''
                                        THEN excluded.context ELSE saved_words.context END,
                    jlpt         = CASE WHEN saved_words.deleted_at IS NOT NULL OR COALESCE(saved_words.jlpt, '') = ''
                                        THEN excluded.jlpt ELSE saved_words.jlpt END,
                    refined      = CASE WHEN saved_words.deleted_at IS NOT NULL
                                        THEN excluded.refined
                                        WHEN COALESCE(saved_words.refined, 0) = 1 OR excluded.refined = 1
                                        THEN 1 ELSE 0 END,
                    sync_id      = COALESCE(NULLIF(saved_words.sync_id, ''), excluded.sync_id),
                    updated_at   = excluded.updated_at,
                    deleted_at   = NULL
                """,
                (
                    lemma,
                    surface,
                    (e.reading or "").strip(),
                    (e.pos or "").strip(),
                    (e.gloss or "").strip(),
                    merged_explanation,
                    merged_context,
                    now,
                    now,
                    jlpt_val,
                    is_refined,
                    str(uuid.uuid4()),
                    now_utc,
                ),
            )
            self.conn.commit()


    def has_lemma(self, lemma: str) -> bool:
        """해당 기본형(lemma)이 이미 단어장에 저장되어 있는지 확인."""
        clean = (lemma or "").strip()
        if not clean:
            return False
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM saved_words WHERE lemma = ? AND deleted_at IS NULL LIMIT 1", (clean,)
            ).fetchone()
            return row is not None

    def get_saved_lemmas(self) -> set[str]:
        """단어장에 등록된 모든 lemma 집합 반환 (오버레이 ★ 배지 표시용)."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT lemma FROM saved_words WHERE deleted_at IS NULL"
            ).fetchall()
            return {r["lemma"] for r in rows if r["lemma"]}

    def update_word(
        self,
        row_id: int,
        reading: str | None = None,
        explanation: str | None = None,
        context: str | None = None,
        jlpt: str | None = None,
    ) -> None:
        """단어장 창에서 사용자가 직접 수정한 읽기·설명·예문·JLPT를 반영."""
        updates: list[str] = []
        params: list = []
        if reading is not None:
            updates.append("reading = ?")
            params.append(reading.strip())
        if explanation is not None:
            clean_exp = explanation.strip()
            updates.append("explanation = ?")
            params.append(clean_exp)
            updates.append("refined = 1")
            if jlpt is None and clean_exp:
                updates.append("jlpt = CASE WHEN COALESCE(jlpt, '') = '' THEN '기타' ELSE jlpt END")
        if context is not None:
            updates.append("context = ?")
            params.append(context.strip())
        if jlpt is not None:
            updates.append("jlpt = ?")
            params.append(_normalize_jlpt(jlpt, default=""))
            if explanation is None:
                updates.append("refined = 1")
        if not updates:
            return
        updates.append("updated_at = ?")
        params.append(_utc_now_iso())
        params.append(row_id)
        with self._lock:
            self.conn.execute(
                f"UPDATE saved_words SET {', '.join(updates)} WHERE id = ?",
                tuple(params),
            )
            self.conn.commit()

    def update_refined(self, row_id: int, jlpt: str, explanation: str) -> None:
        """AI 단어 정밀화 결과(JLPT 등급, 문맥 기반 심층 설명)를 저장."""
        norm_jlpt = _normalize_jlpt(jlpt, default="기타")
        clean_exp = (explanation or "").strip()
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET jlpt = ?, refined = 1, updated_at = ?, "
                "explanation = CASE WHEN ? != '' THEN ? ELSE COALESCE(explanation, '') END "
                "WHERE id = ?",
                (norm_jlpt, _utc_now_iso(), clean_exp, clean_exp, row_id),
            )
            self.conn.commit()

    def update_refined_by_lemma(self, lemma: str, jlpt: str, explanation: str) -> bool:
        """lemma 기준으로 AI 단어 정밀화 결과(JLPT 등급, 문맥 기반 심층 설명)를 저장."""
        clean_lemma = (lemma or "").strip()
        if not clean_lemma:
            return False
        norm_jlpt = _normalize_jlpt(jlpt, default="기타")
        clean_exp = (explanation or "").strip()
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET jlpt = ?, refined = 1, updated_at = ?, "
                "explanation = CASE WHEN ? != '' THEN ? ELSE COALESCE(explanation, '') END "
                "WHERE lemma = ? AND deleted_at IS NULL",
                (norm_jlpt, _utc_now_iso(), clean_exp, clean_exp, clean_lemma),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def get_unrefined_words(self, limit: int = 20) -> list[sqlite3.Row]:
        """미정제(JLPT 누락 또는 1줄 요약만 있는 미정제) 단어 목록을 반환."""
        with self._lock:
            sql = (
                "SELECT * FROM saved_words "
                "WHERE deleted_at IS NULL "
                "  AND (COALESCE(jlpt, '') = '' "
                "       OR (COALESCE(refined, 0) = 0 "
                "           AND COALESCE(explanation, '') NOT LIKE '%[핵심]%' "
                "           AND COALESCE(explanation, '') NOT LIKE '%[문맥]%' "
                "           AND COALESCE(explanation, '') NOT LIKE '%[한자]%')) "
                "ORDER BY last_seen DESC"
            )
            if limit > 0:
                sql += " LIMIT ?"
                return self.conn.execute(sql, (limit,)).fetchall()
            return self.conn.execute(sql).fetchall()

    def all(
        self,
        order: str = "last_seen DESC",
        starred_only: bool = False,
        jlpt_filter: str | None = None,
    ) -> list[sqlite3.Row]:
        safe_order = _ALLOWED_ORDERS.get(order, _ALLOWED_ORDERS["last_seen DESC"])
        conditions: list[str] = ["deleted_at IS NULL"]
        params: list = []

        if starred_only:
            conditions.append("starred = 1")

        if jlpt_filter and jlpt_filter != "전체":
            if jlpt_filter == "기타":
                conditions.append("(jlpt = '기타' OR (jlpt != '' AND UPPER(jlpt) NOT IN ('N1', 'N2', 'N3', 'N4', 'N5')))")
            else:
                conditions.append("jlpt = ? COLLATE NOCASE")
                params.append(jlpt_filter)

        where = f"WHERE {' AND '.join(conditions)} " if conditions else ""
        with self._lock:
            return self.conn.execute(
                f"SELECT * FROM saved_words {where}ORDER BY {safe_order}",
                tuple(params),
            ).fetchall()

    def search(
        self,
        q: str,
        starred_only: bool = False,
        jlpt_filter: str | None = None,
    ) -> list[sqlite3.Row]:
        escaped_q = (q or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped_q}%"
        conditions: list[str] = [
            "deleted_at IS NULL",
            "(lemma LIKE ? ESCAPE '\\' OR surface LIKE ? ESCAPE '\\' OR reading LIKE ? ESCAPE '\\' "
            "OR gloss LIKE ? ESCAPE '\\' OR explanation LIKE ? ESCAPE '\\' OR context LIKE ? ESCAPE '\\')",
        ]
        params: list = [like, like, like, like, like, like]

        if starred_only:
            conditions.append("starred = 1")

        if jlpt_filter and jlpt_filter != "전체":
            if jlpt_filter == "기타":
                conditions.append("(jlpt = '기타' OR (jlpt != '' AND UPPER(jlpt) NOT IN ('N1', 'N2', 'N3', 'N4', 'N5')))")
            else:
                conditions.append("jlpt = ? COLLATE NOCASE")
                params.append(jlpt_filter)

        where = f"WHERE {' AND '.join(conditions)} "
        with self._lock:
            return self.conn.execute(
                f"SELECT * FROM saved_words {where}ORDER BY last_seen DESC",
                tuple(params),
            ).fetchall()


    def delete(self, row_id: int) -> None:
        """소프트 삭제(Supabase LWW 동기화 호환): deleted_at 및 updated_at 기록."""
        now_utc = _utc_now_iso()
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET deleted_at = ?, updated_at = ? WHERE id = ?",
                (now_utc, now_utc, row_id),
            )
            self.conn.commit()

    def set_star(self, row_id: int, starred: bool) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET starred = ?, updated_at = ? WHERE id = ?",
                (int(starred), _utc_now_iso(), row_id),
            )
            self.conn.commit()

    def count(self) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE deleted_at IS NULL"
            ).fetchone()[0]

    # ---------- SRS 복습 ----------
    def due_cards(self, limit: int | None = None, now: str | None = None) -> list[sqlite3.Row]:
        """복습 대상 카드: srs_due 가 NULL(신규) 이거나 now 이하."""
        now = (now or date.today().isoformat()).strip()[:10]
        sql = (
            "SELECT * FROM saved_words "
            "WHERE deleted_at IS NULL AND (srs_due IS NULL OR srs_due <= ?) "
            "ORDER BY (srs_due IS NULL) DESC, srs_due ASC, last_seen DESC"
        )
        params: tuple = (now,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (now, limit)
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def due_count(self, now: str | None = None) -> int:
        """오늘 복습할 카드 수 (버튼 라벨용)."""
        now = (now or date.today().isoformat()).strip()[:10]
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM saved_words "
                "WHERE deleted_at IS NULL AND (srs_due IS NULL OR srs_due <= ?)",
                (now,),
            ).fetchone()[0]

    def update_srs(
        self, row_id: int, due: str, interval: int, ease: float, reps: int, lapses: int
    ) -> None:
        """채점 후 SRS 스케줄 영속화."""
        clean_due = (due or "").strip()[:10] or None
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET srs_due=?, srs_interval=?, srs_ease=?, "
                "srs_reps=?, srs_lapses=?, updated_at=? WHERE id=?",
                (clean_due, interval, ease, reps, lapses, _utc_now_iso(), row_id),
            )
            self.conn.commit()

    def get_daily_review_counts(self, today: date | None = None) -> tuple[int, int]:
        """당일 누적 (복습 로그 수, 신규 카드 복습 수) 반환."""
        d = today or date.today()
        next_d = d + timedelta(days=1)
        start_ms = int(datetime(d.year, d.month, d.day).timestamp() * 1000)
        end_ms = int(datetime(next_d.year, next_d.month, next_d.day).timestamp() * 1000)
        with self._lock:
            row = self.conn.execute(
                """
                SELECT
                    COUNT(*) AS rev_cnt,
                    COALESCE(MAX(daily_new_count), 0) AS max_new
                FROM review_logs
                WHERE reviewed_at_ms >= ? AND reviewed_at_ms < ? AND deleted_at IS NULL
                """,
                (start_ms, end_ms),
            ).fetchone()
            return int(row["rev_cnt"] or 0), int(row["max_new"] or 0)

    def log_review(
        self,
        card_id: int,
        rating: int,
        *,
        reviewed_at_ms: int | None = None,
        elapsed_days: float = 0.0,
        scheduled_days: int = 0,
        answer_time_ms: int = 0,
        grade_time_ms: int = 0,
        daily_review_count: int | None = None,
        daily_new_count: int | None = None,
        sibling_group_id: str = "",
        is_new_card: bool = False,
        today: date | None = None,
    ) -> int:
        """차세대 신경망 SRS(RWKV-P / RWKV-Curve / FSRS-7) 학습용 정밀 복습 로그 저장."""
        ts_ms = int(reviewed_at_ms) if reviewed_at_ms is not None else int(time.time() * 1000)
        effective_today = today if today is not None else datetime.fromtimestamp(ts_ms / 1000.0).date()
        now_utc = _utc_now_iso()
        with self._lock:
            sw_row = self.conn.execute(
                "SELECT sync_id FROM saved_words WHERE id = ? LIMIT 1",
                (int(card_id),),
            ).fetchone()
            card_sync_id = str(sw_row["sync_id"] or "") if sw_row is not None else ""
            if daily_review_count is None or daily_new_count is None:
                cur_rev, cur_new = self.get_daily_review_counts(today=effective_today)
                if daily_review_count is None:
                    daily_review_count = cur_rev + 1
                if daily_new_count is None:
                    daily_new_count = cur_new + (1 if is_new_card else 0)
            cur = self.conn.execute(
                """
                INSERT INTO review_logs
                    (sync_id, card_id, card_sync_id, reviewed_at_ms, rating, elapsed_days,
                     scheduled_days, answer_time_ms, grade_time_ms, daily_review_count,
                     daily_new_count, sibling_group_id, updated_at, deleted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    str(uuid.uuid4()),
                    int(card_id),
                    card_sync_id,
                    ts_ms,
                    int(rating),
                    float(elapsed_days),
                    int(scheduled_days),
                    max(0, int(answer_time_ms)),
                    max(0, int(grade_time_ms)),
                    int(daily_review_count),
                    int(daily_new_count),
                    (sibling_group_id or "").strip(),
                    now_utc,
                ),
            )
            self.conn.commit()
            return int(cur.lastrowid or 0)

    def get_review_logs(self, card_id: int | None = None, limit: int = 100) -> list[sqlite3.Row]:
        """복습 로그 조회 (최신순)."""
        conditions = ["deleted_at IS NULL"]
        params: list = []
        if card_id is not None:
            conditions.append("card_id = ?")
            params.append(int(card_id))
        params.append(int(limit))
        sql = (
            f"SELECT * FROM review_logs WHERE {' AND '.join(conditions)} "
            "ORDER BY reviewed_at_ms DESC, id DESC LIMIT ?"
        )
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def export_csv(self, path: Path | str) -> int:
        rows = self.all(order="first_seen ASC")
        cols = [
            "lemma", "surface", "reading", "pos", "gloss",
            "explanation", "context", "seen_count", "first_seen", "last_seen", "starred",
            "jlpt",
        ]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: Excel 호환
            w = csv.writer(f)
            w.writerow(cols)
            for r in rows:
                w.writerow([_sanitize_csv_cell(r[c]) for c in cols])
        return len(rows)

    def export_anki_tsv(self, path: Path | str) -> int:
        """Anki 가져오기용 TSV(탭 구분 + HTML + 태그) 내보내기."""
        rows = self.all(order="first_seen ASC")
        lines = ["#separator:tab", "#html:true", "#tags column:6"]
        for r in rows:
            lemma = (r["lemma"] or "").strip()
            surface = (r["surface"] or lemma).strip()
            reading = (r["reading"] or "").strip()
            pos = (r["pos"] or "").strip()
            meaning = (r["explanation"] or r["gloss"] or "").strip()
            context = (r["context"] or "").strip()
            jlpt = (r["jlpt"] or "").strip().upper()

            headword = lemma or surface
            front = html.escape(headword)
            meaning_html = html.escape(meaning).replace("\n", "<br>").replace("\t", " ")
            context_html = html.escape(context).replace("\n", "<br>").replace("\t", " ")
            tags = ["screen-translater"]
            if jlpt:
                tags.append(f"JLPT::{jlpt}")
            if pos:
                tags.append(pos.replace(" ", "_"))
            fields = [
                front.replace("\t", " "),
                html.escape(reading).replace("\t", " "),
                meaning_html,
                context_html,
                html.escape(jlpt),
                " ".join(tags),
            ]
            lines.append("\t".join(fields))

        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        return len(rows)

    def get_by_id(self, row_id: int) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM saved_words WHERE id=? AND deleted_at IS NULL", (row_id,)
            ).fetchone()

    def get_study_stats(self, now: str | None = None) -> dict[str, int]:
        """단어장 학습 현황 요약(총 단어, 오늘 복습 대상, 중요, 취약 Leech, 장기 기억 완료)."""
        now = (now or date.today().isoformat()).strip()[:10]
        with self._lock:
            row = self.conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN srs_due IS NULL OR srs_due <= ? THEN 1 ELSE 0 END), 0) AS due,
                    COALESCE(SUM(CASE WHEN starred = 1 THEN 1 ELSE 0 END), 0) AS starred,
                    COALESCE(SUM(CASE WHEN COALESCE(srs_lapses, 0) >= ? THEN 1 ELSE 0 END), 0) AS leeches,
                    COALESCE(SUM(CASE WHEN COALESCE(srs_interval, 0) >= 21 THEN 1 ELSE 0 END), 0) AS mastered
                FROM saved_words
                WHERE deleted_at IS NULL
                """,
                (now, LEECH_LAPSE_THRESHOLD),
            ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "due": int(row["due"] or 0),
            "starred": int(row["starred"] or 0),
            "leeches": int(row["leeches"] or 0),
            "mastered": int(row["mastered"] or 0),
        }

    def sync_ankiconnect(
        self,
        deck_name: str = "ScreenTranslater",
        model_name: str = "Basic",
        url: str = "http://127.0.0.1:8765",
        timeout_sec: float = 5.0,
    ) -> dict[str, int]:
        """로컬 AnkiConnect(기본 127.0.0.1:8765)로 전체 단어장 실시간 추가/업데이트 동기화."""
        rows = self.all(order="first_seen ASC")
        _ankiconnect_invoke(url, "createDeck", {"deck": deck_name}, timeout_sec=timeout_sec)
        if not rows:
            return {"added": 0, "updated": 0, "failed": 0}

        notes = []
        fronts = []
        for r in rows:
            lemma = (r["lemma"] or "").strip()
            surface = (r["surface"] or lemma).strip()
            reading = (r["reading"] or "").strip()
            pos = (r["pos"] or "").strip()
            meaning = (r["explanation"] or r["gloss"] or "").strip()
            context = (r["context"] or "").strip()
            jlpt = (r["jlpt"] or "").strip().upper()
            lapses = r["srs_lapses"] or 0

            word_disp = lemma or surface
            front_html = html.escape(word_disp)
            if reading and reading != word_disp:
                front_html += f"<br><small>{html.escape(reading)}</small>"

            back_parts = []
            if meaning:
                back_parts.append(html.escape(meaning).replace("\n", "<br>"))
            if context:
                back_parts.append(
                    "<hr><small>" + html.escape(context).replace("\n", "<br>") + "</small>"
                )
            back_html = "".join(back_parts) or "-"

            tags = ["screen-translater"]
            if jlpt:
                tags.append(f"JLPT::{jlpt}")
            if pos:
                tags.append(pos.replace(" ", "_"))
            if lapses >= LEECH_LAPSE_THRESHOLD:
                tags.append("leech")

            fronts.append(word_disp)
            notes.append(
                {
                    "deckName": deck_name,
                    "modelName": model_name,
                    "fields": {"Front": front_html, "Back": back_html},
                    "options": {"allowDuplicate": False},
                    "tags": tags,
                }
            )

        results = _ankiconnect_invoke(
            url, "addNotes", {"notes": notes}, timeout_sec=timeout_sec
        )
        added = 0
        updated = 0
        failed = 0
        for idx, note_id in enumerate(results or []):
            if note_id is not None:
                added += 1
                continue
            # 이미 동일 노트가 있으면 찾아서 내용 갱신
            safe_deck = deck_name.replace("\\", "\\\\").replace('"', '\\"')
            query_front = fronts[idx].replace("\\", "\\\\").replace('"', '\\"')
            try:
                existing_ids = _ankiconnect_invoke(
                    url,
                    "findNotes",
                    {"query": f'deck:"{safe_deck}" front:"{query_front}*"'},
                    timeout_sec=timeout_sec,
                )
                if existing_ids:
                    _ankiconnect_invoke(
                        url,
                        "updateNoteFields",
                        {
                            "note": {
                                "id": existing_ids[0],
                                "fields": notes[idx]["fields"],
                            }
                        },
                        timeout_sec=timeout_sec,
                    )
                    updated += 1
                else:
                    failed += 1
            except Exception:
                failed += 1

        return {"added": added, "updated": updated, "failed": failed}

    def close(self) -> None:
        with self._lock:
            self.conn.close()
