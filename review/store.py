"""단어장(저장 후 복습) 저장소.

모르는 단어/구절을 클릭하면 개인 단어장(userdata.db)에 자동 저장한다.
같은 lemma 는 중복 삽입하지 않고 seen_count 를 올리며(UPSERT), 비어 있던
뜻/설명은 나중 값으로 보충한다. 사용자 데이터라 레포에 넣지 않음(*.db gitignore).
"""

from __future__ import annotations

import csv
import sqlite3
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
  srs_lapses   INTEGER DEFAULT 0
);
"""

# 기존 DB 멱등 마이그레이션용 — 없는 컬럼만 ADD COLUMN. (이름, 선언) 순.
_SRS_COLUMNS = [
    ("srs_due", "TEXT"),
    ("srs_interval", "INTEGER DEFAULT 0"),
    ("srs_ease", "REAL DEFAULT 2.5"),
    ("srs_reps", "INTEGER DEFAULT 0"),
    ("srs_lapses", "INTEGER DEFAULT 0"),
]


@dataclass
class Saved:
    lemma: str
    surface: str = ""
    reading: str = ""
    pos: str = ""
    gloss: str = ""
    explanation: str = ""
    context: str = ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class VocabStore:
    def __init__(self, path: Path | str = DB_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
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
        self.conn.execute(
            """
            INSERT INTO saved_words
                (lemma, surface, reading, pos, gloss, explanation, context, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(lemma) DO UPDATE SET
                seen_count  = seen_count + 1,
                last_seen   = excluded.last_seen,
                -- 비어 있던 필드만 새 값으로 보충 (기존 값 보존)
                gloss       = CASE WHEN COALESCE(saved_words.gloss, '') = ''
                                   THEN excluded.gloss ELSE saved_words.gloss END,
                explanation = CASE WHEN excluded.explanation != ''
                                   THEN excluded.explanation ELSE saved_words.explanation END,
                reading     = CASE WHEN COALESCE(saved_words.reading, '') = ''
                                   THEN excluded.reading ELSE saved_words.reading END
            """,
            (e.lemma, e.surface, e.reading, e.pos, e.gloss, e.explanation, e.context, now, now),
        )
        self.conn.commit()

    def all(self, order: str = "last_seen DESC") -> list[sqlite3.Row]:
        return self.conn.execute(f"SELECT * FROM saved_words ORDER BY {order}").fetchall()

    def search(self, q: str) -> list[sqlite3.Row]:
        like = f"%{q}%"
        return self.conn.execute(
            "SELECT * FROM saved_words WHERE lemma LIKE ? OR surface LIKE ? "
            "OR gloss LIKE ? OR explanation LIKE ? ORDER BY last_seen DESC",
            (like, like, like, like),
        ).fetchall()

    def delete(self, row_id: int) -> None:
        self.conn.execute("DELETE FROM saved_words WHERE id = ?", (row_id,))
        self.conn.commit()

    def set_star(self, row_id: int, starred: bool) -> None:
        self.conn.execute(
            "UPDATE saved_words SET starred = ? WHERE id = ?", (int(starred), row_id)
        )
        self.conn.commit()

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM saved_words").fetchone()[0]

    # ---------- SRS 복습 ----------
    def due_cards(self, limit: int | None = None, now: str | None = None) -> list[sqlite3.Row]:
        """복습 대상 카드: srs_due 가 NULL(신규) 이거나 now 이하.
        신규(due NULL) 먼저, 그다음 due 오름차순. limit 있으면 상한."""
        now = now or date.today().isoformat()
        sql = (
            "SELECT * FROM saved_words WHERE srs_due IS NULL OR srs_due <= ? "
            "ORDER BY (srs_due IS NULL) DESC, srs_due ASC, last_seen DESC"
        )
        params: tuple = (now,)
        if limit is not None:
            sql += " LIMIT ?"
            params = (now, limit)
        return self.conn.execute(sql, params).fetchall()

    def due_count(self, now: str | None = None) -> int:
        """오늘 복습할 카드 수 (버튼 라벨용)."""
        now = now or date.today().isoformat()
        return self.conn.execute(
            "SELECT COUNT(*) FROM saved_words WHERE srs_due IS NULL OR srs_due <= ?", (now,)
        ).fetchone()[0]

    def update_srs(
        self, row_id: int, due: str, interval: int, ease: float, reps: int, lapses: int
    ) -> None:
        """채점 후 SRS 스케줄 영속화."""
        self.conn.execute(
            "UPDATE saved_words SET srs_due=?, srs_interval=?, srs_ease=?, "
            "srs_reps=?, srs_lapses=? WHERE id=?",
            (due, interval, ease, reps, lapses, row_id),
        )
        self.conn.commit()

    def export_csv(self, path: Path | str) -> int:
        rows = self.all(order="first_seen ASC")
        cols = [
            "lemma", "surface", "reading", "pos",
            "explanation", "context", "seen_count", "first_seen", "last_seen", "starred",
        ]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: Excel 호환
            w = csv.writer(f)
            w.writerow(cols)
            for r in rows:
                w.writerow([r[c] for c in cols])
        return len(rows)

    def close(self) -> None:
        self.conn.close()
