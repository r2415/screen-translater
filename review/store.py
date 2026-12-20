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
import html
import json
import os
import sqlite3
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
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
  manual_edited INTEGER DEFAULT 0
);
"""

_SCHEMA_VERSION = 2

_SRS_COLUMNS = [
    ("srs_due", "TEXT"),
    ("srs_interval", "INTEGER DEFAULT 0"),
    ("srs_ease", "REAL DEFAULT 2.5"),
    ("srs_reps", "INTEGER DEFAULT 0"),
    ("srs_lapses", "INTEGER DEFAULT 0"),
    ("jlpt", "TEXT DEFAULT ''"),
    ("manual_edited", "INTEGER DEFAULT 0"),
]

_ALLOWED_ORDERS = {
    "last_seen DESC",
    "last_seen ASC",
    "first_seen DESC",
    "first_seen ASC",
    "seen_count DESC",
    "lemma ASC",
    "srs_due ASC",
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
    return datetime.now().isoformat(timespec="microseconds")


_MAX_CONTEXTS = 3
LEECH_LAPSE_THRESHOLD = 4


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


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(val):
    """Excel/스프레드시트 수식 주입(CSV Injection) 방지."""
    if not isinstance(val, str) or not val:
        return val
    stripped = val.lstrip(" \t\r\n")
    if val[0] in _CSV_FORMULA_PREFIXES or (stripped and stripped[0] in ("=", "+", "-", "@")):
        return f"'{val}"
    return val


def _atomic_write_text(path: Path | str, writer_fn, *, encoding: str, newline: str) -> None:
    """동일 디렉터리의 임시 파일에 작성한 뒤 os.replace()로 원자적 교체."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
            encoding=encoding,
            newline=newline,
        ) as f:
            tmp_path = f.name
            writer_fn(f)
            f.flush()
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _is_structured_explanation(text: str | None) -> bool:
    return any(tag in (text or "") for tag in ("[핵심]", "[문맥]", "[한자]"))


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
        with self._lock:
            try:
                self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error:
                pass
            self.conn.executescript(_SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """기존 DB에 SRS 컬럼이 없으면 추가(멱등). 기존 행·데이터 보존."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(saved_words)")}
        for name, decl in _SRS_COLUMNS:
            if name not in have:
                self.conn.execute(f"ALTER TABLE saved_words ADD COLUMN {name} {decl}")
        user_version = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
        if user_version < _SCHEMA_VERSION:
            # v1은 기존 비구조화 설명과 이후 수동 편집을 이미 표시했다.
            # 그 뒤 저장된 유등급 원샷 요약(manual_edited=0)은 정제 대상으로 유지한다.
            # 편집 여부를 알 수 없는 구버전 설명은 사용자가 정제를 허용할 때까지 보호한다.
            self.conn.execute(
                """
                UPDATE saved_words
                SET manual_edited = 1
                WHERE COALESCE(manual_edited, 0) = 0
                  AND (
                    ? != 1 OR COALESCE(TRIM(jlpt), '') = ''
                    OR COALESCE(TRIM(explanation), '') = ''
                    OR explanation LIKE '%[핵심]%'
                    OR explanation LIKE '%[문맥]%'
                    OR explanation LIKE '%[한자]%'
                  )
                """,
                (user_version if "manual_edited" in have else 0,),
            )
            self.conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        self.conn.commit()

    def save(self, e: Saved, *, overwrite_explanation: bool = False) -> None:
        """있으면 seen_count+1·last_seen 갱신 및 새 예문 누적(최대 3개), 없으면 삽입(UPSERT).

        수동 편집(manual_edited=1)되거나 이미 구조화 정제된 설명은 비구조화 요약으로 덮어쓰지 않는다.
        """
        now = _now()
        jlpt_val = getattr(e, "jlpt", "") or ""
        new_exp = (e.explanation or "").strip()
        with self._lock:
            row = self.conn.execute(
                "SELECT context, explanation, manual_edited FROM saved_words WHERE lemma = ?",
                (e.lemma,),
            ).fetchone()
            if row is not None:
                merged_context = _merge_contexts(row["context"] or "", e.context or "")
                old_exp = (row["explanation"] or "").strip()
                is_manual = bool(row["manual_edited"])
                if overwrite_explanation:
                    final_exp = new_exp or old_exp
                elif is_manual:
                    final_exp = old_exp
                elif _is_structured_explanation(old_exp) and not _is_structured_explanation(new_exp):
                    final_exp = old_exp
                else:
                    final_exp = new_exp or old_exp
            else:
                merged_context = (e.context or "").strip()
                final_exp = new_exp
            self.conn.execute(
                """
                INSERT INTO saved_words
                    (lemma, surface, reading, pos, gloss, explanation, context, first_seen, last_seen, jlpt)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lemma) DO UPDATE SET
                    seen_count  = seen_count + 1,
                    last_seen   = excluded.last_seen,
                    gloss       = CASE WHEN COALESCE(saved_words.gloss, '') = ''
                                       THEN excluded.gloss ELSE saved_words.gloss END,
                    explanation = CASE WHEN excluded.explanation != ''
                                       THEN excluded.explanation ELSE saved_words.explanation END,
                    reading     = CASE WHEN COALESCE(saved_words.reading, '') = ''
                                       THEN excluded.reading ELSE saved_words.reading END,
                    context     = CASE WHEN excluded.context != ''
                                       THEN excluded.context ELSE saved_words.context END,
                    jlpt        = CASE WHEN COALESCE(saved_words.jlpt, '') = ''
                                       THEN excluded.jlpt ELSE saved_words.jlpt END
                """,
                (
                    e.lemma,
                    e.surface,
                    e.reading,
                    e.pos,
                    e.gloss,
                    final_exp,
                    merged_context,
                    now,
                    now,
                    jlpt_val,
                ),
            )
            self.conn.commit()


    def has_lemma(self, lemma: str) -> bool:
        """해당 기본형(lemma)이 이미 단어장에 저장되어 있는지 확인."""
        if not lemma:
            return False
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM saved_words WHERE lemma = ? LIMIT 1", (lemma,)
            ).fetchone()
            return row is not None

    def get_saved_lemmas(self) -> set[str]:
        """단어장에 등록된 모든 lemma 집합 반환 (오버레이 ★ 배지 표시용)."""
        with self._lock:
            rows = self.conn.execute("SELECT lemma FROM saved_words").fetchall()
            return {r["lemma"] for r in rows if r["lemma"]}

    def update_word(
        self,
        row_id: int,
        reading: str | None = None,
        explanation: str | None = None,
        context: str | None = None,
        jlpt: str | None = None,
        *,
        allow_ai_refine: bool = False,
    ) -> None:
        """단어장 창에서 사용자가 직접 수정한 읽기·설명·예문·JLPT를 반영."""
        updates: list[str] = []
        params: list = []
        if reading is not None:
            updates.append("reading = ?")
            params.append(reading.strip())
        if explanation is not None:
            updates.append("explanation = ?")
            params.append(explanation.strip())
            updates.append("manual_edited = ?")
            params.append(0 if allow_ai_refine else 1)
        if context is not None:
            updates.append("context = ?")
            params.append(context.strip())
        if jlpt is not None:
            updates.append("jlpt = ?")
            params.append(jlpt.strip())
        if not updates:
            return
        params.append(row_id)
        with self._lock:
            self.conn.execute(
                f"UPDATE saved_words SET {', '.join(updates)} WHERE id = ?",
                tuple(params),
            )
            self.conn.commit()

    def update_refined(self, row_id: int, jlpt: str, explanation: str) -> None:
        """AI 단어 정밀화 결과(JLPT 등급, 문맥 기반 심층 설명)를 저장."""
        norm_jlpt = (jlpt or "").strip().upper() or "기타"
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET jlpt = ?, explanation = ? WHERE id = ?",
                (norm_jlpt, explanation.strip(), row_id),
            )
            self.conn.commit()

    def update_refined_by_lemma(self, lemma: str, jlpt: str, explanation: str) -> bool:
        """lemma 기준으로 AI 단어 정밀화 결과(JLPT 등급, 문맥 기반 심층 설명)를 저장."""
        if not lemma:
            return False
        norm_jlpt = (jlpt or "").strip().upper() or "기타"
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET jlpt = ?, explanation = ? WHERE lemma = ?",
                (norm_jlpt, explanation.strip(), lemma),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def update_refined_if_unchanged(self, original: sqlite3.Row, jlpt: str, explanation: str) -> bool:
        norm_jlpt = (jlpt or "").strip().upper() or "기타"
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE saved_words SET jlpt = ?, explanation = ?
                WHERE id = ? AND lemma = ? AND first_seen IS ?
                      AND context IS ? AND explanation IS ? AND jlpt IS ?
                      AND COALESCE(manual_edited, 0) = 0
                """,
                (
                    norm_jlpt,
                    explanation.strip(),
                    original["id"],
                    original["lemma"],
                    original["first_seen"],
                    original["context"],
                    original["explanation"],
                    original["jlpt"],
                ),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def get_unrefined_words(self, limit: int = 20) -> list[sqlite3.Row]:
        """미정제(JLPT 누락 또는 비구조화 설명, 단 수동 편집 제외) 단어 목록을 반환."""
        with self._lock:
            sql = (
                "SELECT * FROM saved_words "
                "WHERE COALESCE(manual_edited, 0) = 0 "
                "AND ("
                "  COALESCE(TRIM(jlpt), '') = '' "
                "  OR ("
                "    COALESCE(explanation, '') NOT LIKE '%[핵심]%' "
                "    AND COALESCE(explanation, '') NOT LIKE '%[문맥]%' "
                "    AND COALESCE(explanation, '') NOT LIKE '%[한자]%'"
                "  )"
                ") "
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
        safe_order = order if order in _ALLOWED_ORDERS else "last_seen DESC"
        conditions: list[str] = []
        params: list = []

        if starred_only:
            conditions.append("starred = 1")

        if jlpt_filter and jlpt_filter != "전체":
            if jlpt_filter == "기타":
                conditions.append(
                    "(COALESCE(TRIM(jlpt), '') = '' OR jlpt = '기타' "
                    "OR UPPER(TRIM(jlpt)) NOT IN ('N1', 'N2', 'N3', 'N4', 'N5'))"
                )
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
        like = f"%{q}%"
        conditions: list[str] = [
            "(lemma LIKE ? OR surface LIKE ? OR reading LIKE ? "
            "OR gloss LIKE ? OR explanation LIKE ? OR context LIKE ?)"
        ]
        params: list = [like, like, like, like, like, like]

        if starred_only:
            conditions.append("starred = 1")

        if jlpt_filter and jlpt_filter != "전체":
            if jlpt_filter == "기타":
                conditions.append(
                    "(COALESCE(TRIM(jlpt), '') = '' OR jlpt = '기타' "
                    "OR UPPER(TRIM(jlpt)) NOT IN ('N1', 'N2', 'N3', 'N4', 'N5'))"
                )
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
        with self._lock:
            self.conn.execute("DELETE FROM saved_words WHERE id = ?", (row_id,))
            self.conn.commit()

    def set_star(self, row_id: int, starred: bool) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET starred = ? WHERE id = ?", (int(starred), row_id)
            )
            self.conn.commit()

    def count(self) -> int:
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM saved_words").fetchone()[0]

    # ---------- SRS 복습 ----------
    def due_cards(self, limit: int | None = None, now: str | None = None) -> list[sqlite3.Row]:
        """복습 대상 카드: srs_due 가 NULL(신규) 이거나 now 이하."""
        now = now or date.today().isoformat()
        sql = (
            "SELECT * FROM saved_words WHERE srs_due IS NULL OR srs_due <= ? "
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
        now = now or date.today().isoformat()
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE srs_due IS NULL OR srs_due <= ?",
                (now,),
            ).fetchone()[0]

    def update_srs(
        self, row_id: int, due: str, interval: int, ease: float, reps: int, lapses: int
    ) -> None:
        """채점 후 SRS 스케줄 영속화."""
        with self._lock:
            self.conn.execute(
                "UPDATE saved_words SET srs_due=?, srs_interval=?, srs_ease=?, "
                "srs_reps=?, srs_lapses=? WHERE id=?",
                (due, interval, ease, reps, lapses, row_id),
            )
            self.conn.commit()

    def export_csv(self, path: Path | str) -> int:
        rows = self.all(order="first_seen ASC")
        cols = [
            "lemma", "surface", "reading", "pos", "gloss",
            "explanation", "context", "seen_count", "first_seen", "last_seen", "starred",
            "jlpt",
        ]

        def _write(f) -> None:
            w = csv.writer(f)
            w.writerow(cols)
            for r in rows:
                w.writerow([_sanitize_csv_cell(r[c]) for c in cols])

        _atomic_write_text(path, _write, encoding="utf-8-sig", newline="")  # utf-8-sig: Excel 호환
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

            front = f"{html.escape(surface)} ({html.escape(lemma)})" if lemma and lemma != surface else html.escape(surface)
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

        _atomic_write_text(
            path,
            lambda f: f.write("\n".join(lines) + "\n"),
            encoding="utf-8",
            newline="\n",
        )
        return len(rows)

    def get_by_id(self, row_id: int) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM saved_words WHERE id=?", (row_id,)
            ).fetchone()

    def get_by_lemma(self, lemma: str) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM saved_words WHERE lemma = ?", (lemma,)
            ).fetchone()

    def get_study_stats(self, now: str | None = None) -> dict[str, int]:
        """단어장 학습 현황 요약(총 단어, 오늘 복습 대상, 중요, 취약 Leech, 장기 기억 완료)."""
        now = now or date.today().isoformat()
        with self._lock:
            total = self.conn.execute("SELECT COUNT(*) FROM saved_words").fetchone()[0]
            due = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE srs_due IS NULL OR srs_due <= ?",
                (now,),
            ).fetchone()[0]
            starred = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE starred = 1"
            ).fetchone()[0]
            leeches = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE COALESCE(srs_lapses, 0) >= ?",
                (LEECH_LAPSE_THRESHOLD,),
            ).fetchone()[0]
            mastered = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE COALESCE(srs_interval, 0) >= 21"
            ).fetchone()[0]
        return {
            "total": int(total),
            "due": int(due),
            "starred": int(starred),
            "leeches": int(leeches),
            "mastered": int(mastered),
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
        source_tag = "screen-translater"
        for r in rows:
            lemma = (r["lemma"] or "").strip()
            surface = (r["surface"] or lemma).strip()
            reading = (r["reading"] or "").strip()
            pos = (r["pos"] or "").strip()
            meaning = (r["explanation"] or r["gloss"] or "").strip()
            context = (r["context"] or "").strip()
            jlpt = (r["jlpt"] or "").strip().upper()
            lapses = r["srs_lapses"] or 0

            word_disp = f"{surface} ({lemma})" if lemma and lemma != surface else surface
            front_html = html.escape(word_disp)
            if reading and reading != surface:
                front_html += f"<br><small>{html.escape(reading)}</small>"

            back_parts = []
            if meaning:
                back_parts.append(html.escape(meaning).replace("\n", "<br>"))
            if context:
                back_parts.append(
                    "<hr><small>" + html.escape(context).replace("\n", "<br>") + "</small>"
                )
            back_html = "".join(back_parts) or "-"

            tags = [source_tag]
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
            query_front = fronts[idx].replace('"', '\\"')
            try:
                existing_ids = _ankiconnect_invoke(
                    url,
                    "findNotes",
                    {"query": f'deck:"{deck_name}" "{query_front}"'},
                    timeout_sec=timeout_sec,
                )
                if not existing_ids:
                    failed += 1
                    continue
                existing_notes = _ankiconnect_invoke(
                    url, "notesInfo", {"notes": existing_ids}, timeout_sec=timeout_sec
                )
                fields = notes[idx]["fields"]
                candidate_ids = set(existing_ids)
                matching_ids = [
                    note["noteId"]
                    for note in existing_notes
                    if note.get("noteId") in candidate_ids
                    and note.get("modelName") == model_name
                    and source_tag in note.get("tags", [])
                    and note.get("fields", {}).get("Front", {}).get("value") == fields["Front"]
                ]
                if len(matching_ids) != 1:
                    failed += 1
                    continue
                _ankiconnect_invoke(
                    url,
                    "updateNoteFields",
                    {"note": {"id": matching_ids[0], "fields": fields}},
                    timeout_sec=timeout_sec,
                )
                updated += 1
            except Exception:
                failed += 1

        return {"added": added, "updated": updated, "failed": failed}

    def close(self) -> None:
        with self._lock:
            self.conn.close()
