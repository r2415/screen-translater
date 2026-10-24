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
import sqlite3
import threading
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
  jlpt         TEXT DEFAULT ''
);
"""

_SRS_COLUMNS = [
    ("srs_due", "TEXT"),
    ("srs_interval", "INTEGER DEFAULT 0"),
    ("srs_ease", "REAL DEFAULT 2.5"),
    ("srs_reps", "INTEGER DEFAULT 0"),
    ("srs_lapses", "INTEGER DEFAULT 0"),
    ("jlpt", "TEXT DEFAULT ''"),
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
    return datetime.now().isoformat(timespec="seconds")


class VocabStore:
    def __init__(self, path: Path | str = DB_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.executescript(_SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """기존 DB에 SRS 컬럼이 없으면 추가(멱등). 기존 행·데이터 보존."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(saved_words)")}
        for name, decl in _SRS_COLUMNS:
            if name not in have:
                self.conn.execute(f"ALTER TABLE saved_words ADD COLUMN {name} {decl}")
        self.conn.commit()

    def save(self, e: Saved) -> None:
        """있으면 seen_count+1·last_seen 갱신, 없으면 삽입(UPSERT)."""
        now = _now()
        jlpt_val = getattr(e, "jlpt", "") or ""
        with self._lock:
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
                    context     = CASE WHEN COALESCE(saved_words.context, '') = ''
                                       THEN excluded.context ELSE saved_words.context END,
                    jlpt        = CASE WHEN COALESCE(saved_words.jlpt, '') = ''
                                       THEN excluded.jlpt ELSE saved_words.jlpt END
                """,
                (e.lemma, e.surface, e.reading, e.pos, e.gloss, e.explanation, e.context, now, now, jlpt_val),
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

    def get_unrefined_words(self, limit: int = 20) -> list[sqlite3.Row]:
        """미정제(JLPT 정보가 없는) 단어 목록을 반환."""
        with self._lock:
            sql = "SELECT * FROM saved_words WHERE COALESCE(jlpt, '') = '' ORDER BY last_seen DESC"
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
        with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: Excel 호환
            w = csv.writer(f)
            w.writerow(cols)
            for r in rows:
                w.writerow([r[c] for c in cols])
        return len(rows)

    def close(self) -> None:
        with self._lock:
            self.conn.close()
