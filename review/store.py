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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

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
  jlpt               TEXT DEFAULT '',
  manual_edited      INTEGER DEFAULT 0,
  refine_policy_updated_at TEXT,
  explanation_updated_at TEXT,
  explanation_edited INTEGER,
  pending_refinement TEXT,
  pending_refinement_at TEXT,
  updated_at         TEXT,
  srs_updated_at     TEXT,
  starred_updated_at TEXT,
  meta_updated_at    TEXT,
  deleted_at         TEXT,
  reset_at           TEXT,
  last_pushed_revision INTEGER,
  dirty              INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sync_meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);
"""

_SCHEMA_VERSION = 5

_SRS_COLUMNS = [
    ("srs_due", "TEXT"),
    ("srs_interval", "INTEGER DEFAULT 0"),
    ("srs_ease", "REAL DEFAULT 2.5"),
    ("srs_reps", "INTEGER DEFAULT 0"),
    ("srs_lapses", "INTEGER DEFAULT 0"),
    ("jlpt", "TEXT DEFAULT ''"),
    ("manual_edited", "INTEGER DEFAULT 0"),
    ("refine_policy_updated_at", "TEXT"),
    ("explanation_updated_at", "TEXT"),
    ("explanation_edited", "INTEGER"),
    ("pending_refinement", "TEXT"),
    ("pending_refinement_at", "TEXT"),
    ("updated_at", "TEXT"),
    ("srs_updated_at", "TEXT"),
    ("starred_updated_at", "TEXT"),
    ("meta_updated_at", "TEXT"),
    ("deleted_at", "TEXT"),
    ("reset_at", "TEXT"),
    ("last_pushed_revision", "INTEGER"),
    ("dirty", "INTEGER DEFAULT 1"),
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


def _now_utc() -> str:
    return (
        datetime.now(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def local_iso_to_utc(value: str | None) -> str | None:
    """로컬 naive ISO(또는 tz 포함 ISO) 문자열을 UTC ISO-8601(Z)로 변환."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    precision = "microseconds" if dt.microsecond % 1000 else "milliseconds"
    return dt.astimezone(UTC).isoformat(timespec=precision).replace("+00:00", "Z")


def utc_iso_to_local(value: str | None) -> str:
    """UTC ISO-8601 문자열을 시스템 로컬 naive ISO 문자열로 변환."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone().replace(tzinfo=None).isoformat()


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


_SYNC_COLUMNS = (
    "lemma",
    "surface",
    "reading",
    "pos",
    "gloss",
    "explanation",
    "context",
    "seen_count",
    "first_seen",
    "last_seen",
    "starred",
    "srs_due",
    "srs_interval",
    "srs_ease",
    "srs_reps",
    "srs_lapses",
    "jlpt",
    "manual_edited",
    "refine_policy_updated_at",
    "explanation_updated_at",
    "explanation_edited",
    "pending_refinement",
    "pending_refinement_at",
    "updated_at",
    "srs_updated_at",
    "starred_updated_at",
    "meta_updated_at",
    "deleted_at",
    "reset_at",
)

_SYNC_TEXT_COLUMNS = ("surface", "reading", "pos", "gloss", "explanation", "context", "jlpt")
_SYNC_TS_COLUMNS = (
    "updated_at",
    "refine_policy_updated_at",
    "explanation_updated_at",
    "pending_refinement_at",
    "srs_updated_at",
    "starred_updated_at",
    "meta_updated_at",
    "deleted_at",
    "reset_at",
)
_SYNC_META_FILL_COLUMNS = ("surface", "reading", "pos", "gloss", "jlpt")
_SYNC_SRS_COLUMNS = (
    "srs_due",
    "srs_interval",
    "srs_ease",
    "srs_reps",
    "srs_lapses",
    "srs_updated_at",
)


def _parse_utc_ts(value: str | None) -> datetime | None:
    """ISO-8601 타임스탬프를 UTC aware datetime으로 파싱 (빈 값/파싱 실패는 None)."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _clean_opt_ts(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _next_change_stamp(now: str, previous: str | None) -> str:
    last = _parse_utc_ts(previous)
    current = _parse_utc_ts(now)
    if last is not None and current is not None and last >= current:
        return (last + timedelta(milliseconds=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return now


def _normalize_seen_ts(value: Any, *, assume_utc_if_naive: bool) -> str:
    raw = str(value).strip() if value is not None else ""
    if not raw:
        return ""
    if assume_utc_if_naive:
        return utc_iso_to_local(raw)
    utc_val = local_iso_to_utc(raw)
    if utc_val is None:
        return ""
    return utc_iso_to_local(utc_val)


def _normalize_word_row(
    row: Mapping[str, Any], *, remote_seen_utc: bool = False
) -> dict[str, Any]:
    raw = dict(row)
    edited = raw.get("explanation_edited")
    if edited is None:
        # 편집 표시가 없던 초기 v5 행만 기존 시각 규칙으로 판별한다.
        stamp = _parse_utc_ts(raw.get("explanation_updated_at"))
        policy = _parse_utc_ts(raw.get("refine_policy_updated_at"))
        edited = stamp is not None and policy is not None and stamp <= policy
    seen_val = raw.get("seen_count")
    ease_val = raw.get("srs_ease")
    due_val = raw.get("srs_due")
    return {
        "lemma": "" if raw.get("lemma") is None else str(raw.get("lemma")),
        **{
            col: "" if raw.get(col) is None else str(raw.get(col))
            for col in _SYNC_TEXT_COLUMNS
        },
        "seen_count": 1 if seen_val is None else int(seen_val),
        "first_seen": _normalize_seen_ts(
            raw.get("first_seen"), assume_utc_if_naive=remote_seen_utc
        ),
        "last_seen": _normalize_seen_ts(
            raw.get("last_seen"), assume_utc_if_naive=remote_seen_utc
        ),
        "starred": int(bool(raw.get("starred"))),
        "srs_due": None if due_val is None or str(due_val).strip() == "" else str(due_val).strip(),
        "srs_interval": int(raw.get("srs_interval") or 0),
        "srs_ease": 2.5 if ease_val is None else float(ease_val),
        "srs_reps": int(raw.get("srs_reps") or 0),
        "srs_lapses": int(raw.get("srs_lapses") or 0),
        "manual_edited": int(bool(raw.get("manual_edited"))),
        "explanation_edited": int(bool(edited)),
        "pending_refinement": raw.get("pending_refinement") or None,
        **{col: _clean_opt_ts(raw.get(col)) for col in _SYNC_TS_COLUMNS},
    }


def _ts_gt(a: datetime | None, b: datetime | None) -> bool:
    if a is None:
        return False
    if b is None:
        return True
    return a > b


def _max_ts_str(a: str | None, b: str | None) -> str | None:
    a_dt = _parse_utc_ts(a)
    b_dt = _parse_utc_ts(b)
    if a_dt is None and b_dt is None:
        return a or b or None
    if b_dt is None or (a_dt is not None and a_dt >= b_dt):
        return a
    return b


def _pick_seen_ts(a: str, b: str, *, pick_later: bool) -> str:
    a_dt = _parse_utc_ts(local_iso_to_utc(a))
    b_dt = _parse_utc_ts(local_iso_to_utc(b))
    if a_dt is None and b_dt is None:
        return a or b
    if a_dt is None:
        return b
    if b_dt is None:
        return a
    if pick_later:
        return a if a_dt >= b_dt else b
    return a if a_dt <= b_dt else b


def _synced_rows_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ts_cols = set(_SYNC_TS_COLUMNS)
    for col in _SYNC_COLUMNS:
        av, bv = a[col], b[col]
        if col in ts_cols:
            if av == bv:
                continue
            a_dt = _parse_utc_ts(av)
            b_dt = _parse_utc_ts(bv)
            if a_dt is not None and b_dt is not None and a_dt == b_dt:
                continue
            return False
        if av != bv:
            return False
    return True


def _merge_pending_refinement(
    merged: dict[str, Any], loc: dict[str, Any], rem: dict[str, Any]
) -> None:
    # 수동 보호 중에는 더 늦게 완성된 정제 한 건을 따로 보관한다.
    # 다른 기기의 더 최근 허용이 도착하면 그때 설명 시각을 비교한다.
    merged["pending_refinement"] = None
    merged["pending_refinement_at"] = None
    if not (loc["manual_edited"] or rem["manual_edited"]):
        return
    latest = _parse_utc_ts(merged["explanation_updated_at"])
    for row in (loc, rem):
        if row["manual_edited"]:
            text, stamp = row["pending_refinement"], row["pending_refinement_at"]
        elif merged["manual_edited"] and not row["explanation_edited"]:
            text, stamp = row["explanation"], row["explanation_updated_at"]
        else:
            continue
        dt = _parse_utc_ts(stamp)
        if not text or not _is_structured_explanation(text) or not _ts_gt(dt, latest):
            continue
        latest = dt
        if merged["manual_edited"]:
            merged["pending_refinement"] = text
            merged["pending_refinement_at"] = stamp
        else:
            merged["explanation"] = text
            merged["explanation_updated_at"] = stamp
            merged["explanation_edited"] = 0


def merge_word_rows(
    local: Mapping[str, Any], remote: Mapping[str, Any]
) -> dict[str, Any]:
    """로컬(dirty=1) 행과 원격 행을 설계 5.4 규칙(0→1→2)에 따라 결정론적으로 병합."""
    loc = _normalize_word_row(local, remote_seen_utc=False)
    rem = _normalize_word_row(remote, remote_seen_utc=False)

    l_upd = _parse_utc_ts(loc["updated_at"])
    r_upd = _parse_utc_ts(rem["updated_at"])
    l_reset = _parse_utc_ts(loc["reset_at"])
    r_reset = _parse_utc_ts(rem["reset_at"])

    # 규칙 0: 세대 초기화(reset_at) 우선 비교
    if l_reset is not None and _ts_gt(l_reset, r_reset):
        return dict(loc)
    if r_reset is not None and _ts_gt(r_reset, l_reset):
        return dict(rem)

    # 규칙 1: 최신 상태 우선. 동률에서는 삭제 상태를 우선 보존한다.
    local_deleted = loc["deleted_at"] is not None
    remote_deleted = rem["deleted_at"] is not None
    if _ts_gt(l_upd, r_upd) or (l_upd == r_upd and local_deleted and not remote_deleted):
        newer, older = loc, rem
    else:
        newer, older = rem, loc

    if local_deleted or remote_deleted:
        chosen = dict(newer)
        chosen["reset_at"] = _max_ts_str(loc["reset_at"], rem["reset_at"])
        return chosen

    # 규칙 2: 양쪽 모두 활성 상태 — 도메인별 병합
    l_srs_dt = _parse_utc_ts(loc["srs_updated_at"])
    r_srs_dt = _parse_utc_ts(rem["srs_updated_at"])
    if l_srs_dt is not None or r_srs_dt is not None:
        if _ts_gt(l_srs_dt, r_srs_dt):
            srs_winner = loc
        elif _ts_gt(r_srs_dt, l_srs_dt):
            srs_winner = rem
        else:
            srs_winner = newer
    else:
        loc_has_srs = loc["srs_reps"] > 0 or loc["srs_lapses"] > 0 or bool(loc["srs_due"])
        rem_has_srs = rem["srs_reps"] > 0 or rem["srs_lapses"] > 0 or bool(rem["srs_due"])
        if loc_has_srs and not rem_has_srs:
            srs_winner = loc
        elif rem_has_srs and not loc_has_srs:
            srs_winner = rem
        else:
            srs_winner = newer

    l_star_dt = _parse_utc_ts(loc["starred_updated_at"])
    r_star_dt = _parse_utc_ts(rem["starred_updated_at"])
    if l_star_dt is not None or r_star_dt is not None:
        if _ts_gt(l_star_dt, r_star_dt):
            star_winner = loc
        elif _ts_gt(r_star_dt, l_star_dt):
            star_winner = rem
        else:
            star_winner = newer
    else:
        if loc["starred"] == 1 and rem["starred"] == 0:
            star_winner = loc
        elif rem["starred"] == 1 and loc["starred"] == 0:
            star_winner = rem
        else:
            star_winner = newer

    l_meta_dt = _parse_utc_ts(loc["meta_updated_at"])
    r_meta_dt = _parse_utc_ts(rem["meta_updated_at"])
    if l_meta_dt is not None or r_meta_dt is not None:
        if _ts_gt(l_meta_dt, r_meta_dt):
            meta_newer, meta_older = loc, rem
        elif _ts_gt(r_meta_dt, l_meta_dt):
            meta_newer, meta_older = rem, loc
        else:
            meta_newer, meta_older = newer, older
        merged_meta_ts = _max_ts_str(loc["meta_updated_at"], rem["meta_updated_at"])
    else:
        meta_newer, meta_older = newer, older
        merged_meta_ts = None

    l_manual = bool(loc["manual_edited"])
    r_manual = bool(rem["manual_edited"])
    l_policy_dt = _parse_utc_ts(loc["refine_policy_updated_at"])
    r_policy_dt = _parse_utc_ts(rem["refine_policy_updated_at"])
    if not l_manual and not r_manual:
        # 일반 캡처 요약은 저장 시각이 늦어도 정제 결과를 대체하지 않는다.
        # 설명의 편집 여부는 다른 기기에서 바꾼 정제 정책과 독립적으로 유지한다.
        def explanation_rank(row):
            stamp = _parse_utc_ts(row["explanation_updated_at"])
            structured = _is_structured_explanation(row["explanation"])
            edited = bool(row["explanation_edited"])
            return structured or edited, stamp is not None, stamp, structured, structured and bool(row["jlpt"].strip())

        # v4에는 설명 시각이 없다. 기존 등급을 유지한 채 정제를 허용한 편집은
        # 상대의 마지막 메타데이터 변경보다 늦으면 보존한다. 별표·복습 시각은 제외한다.
        if (
            meta_newer["explanation_updated_at"] is None
            and meta_older["explanation_updated_at"] is None
            and meta_newer["jlpt"].strip()
            and meta_newer["jlpt"] == meta_older["jlpt"]
            and meta_older["meta_updated_at"] is not None
            and _ts_gt(
                _parse_utc_ts(meta_newer["refine_policy_updated_at"]),
                _parse_utc_ts(meta_older["meta_updated_at"]),
            )
        ):
            # 같은 등급이라도 상대가 정제를 허용한 뒤 구조화 설명을 저장했다면
            # 새 허용 시각만으로 그 결과를 되돌리지 않는다.
            def refined_after_permission(row):
                policy = _parse_utc_ts(row["refine_policy_updated_at"])
                return (
                    policy is not None
                    and _ts_gt(_parse_utc_ts(row["meta_updated_at"]), policy)
                    and _is_structured_explanation(row["explanation"])
                )

            # v4에서 과거 정제 이력이 있어도 마지막 변경이 별표·복습이면
            # 그 시각을 새 정제의 근거로 삼지 않고 이후 편집을 보호한다.
            last = _parse_utc_ts(meta_older["updated_at"])
            activity_only = _ts_gt(last, _parse_utc_ts(meta_older["meta_updated_at"])) and last in (
                _parse_utc_ts(meta_older["starred_updated_at"]),
                _parse_utc_ts(meta_older["srs_updated_at"]),
            )
            if activity_only:
                exp_winner = meta_newer
            else:
                exp_winner = max((meta_newer, meta_older), key=refined_after_permission)
        else:
            exp_winner = max((meta_newer, meta_older), key=explanation_rank)
    elif _ts_gt(l_policy_dt, r_policy_dt):
        exp_winner = loc
    elif _ts_gt(r_policy_dt, l_policy_dt):
        exp_winner = rem
    elif l_manual != r_manual:
        exp_winner = loc if l_manual else rem
    else:
        exp_winner = meta_newer

    merged: dict[str, Any] = {
        "lemma": loc["lemma"] or rem["lemma"],
        "explanation": exp_winner["explanation"],
        "explanation_updated_at": exp_winner["explanation_updated_at"],
        "explanation_edited": exp_winner["explanation_edited"],
        "context": _merge_contexts(newer["context"], older["context"], limit=_MAX_CONTEXTS),
        "seen_count": max(loc["seen_count"], rem["seen_count"]),
        "first_seen": _pick_seen_ts(loc["first_seen"], rem["first_seen"], pick_later=False),
        "last_seen": _pick_seen_ts(loc["last_seen"], rem["last_seen"], pick_later=True),
        "starred": star_winner["starred"],
        "starred_updated_at": star_winner["starred_updated_at"],
        "manual_edited": exp_winner["manual_edited"],
        "refine_policy_updated_at": _max_ts_str(
            loc["refine_policy_updated_at"], rem["refine_policy_updated_at"]
        ),
        "updated_at": _max_ts_str(loc["updated_at"], rem["updated_at"]),
        "meta_updated_at": merged_meta_ts,
        "deleted_at": None,
        "reset_at": _max_ts_str(loc["reset_at"], rem["reset_at"]),
    }
    _merge_pending_refinement(merged, loc, rem)
    for col in _SYNC_META_FILL_COLUMNS:
        merged[col] = meta_newer[col] if meta_newer[col].strip() else meta_older[col]
    for col in _SYNC_SRS_COLUMNS:
        merged[col] = srs_winner[col]
    return merged


class VocabStore:
    def __init__(self, path: Path | str = DB_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._change_listener: Callable[[], None] | None = None
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.create_function("next_change_stamp", 2, _next_change_stamp)
            try:
                self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error:
                pass
            self.conn.executescript(_SCHEMA)
            self._migrate()

    def set_change_listener(self, cb: Callable[[], None] | None) -> None:
        """로컬 쓰기 커밋 후 self._lock 밖에서 호출할 변경 알림 콜백을 등록."""
        with self._lock:
            self._change_listener = cb

    def _notify_change(self) -> None:
        with self._lock:
            cb = self._change_listener
        if cb is not None:
            cb()

    def _migrate(self) -> None:
        """기존 DB에 SRS/동기화 컬럼이 없으면 추가(멱등). 기존 행·데이터 보존."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(saved_words)")}
        for name, decl in _SRS_COLUMNS:
            if name not in have:
                self.conn.execute(f"ALTER TABLE saved_words ADD COLUMN {name} {decl}")
        user_version = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
        if user_version < 2:
            # v1은 기존 비구조화 설명과 이후 수동 편집을 이미 표시했다.
            # 그 뒤 저장된 비구조화 AI 설명(manual_edited=0)은 JLPT와 무관하게 정제 대상으로 유지한다.
            # 편집 여부를 알 수 없는 구버전 설명은 사용자가 정제를 허용할 때까지 보호한다.
            self.conn.execute(
                """
                UPDATE saved_words
                SET manual_edited = 1
                WHERE COALESCE(manual_edited, 0) = 0
                  AND (
                    ? != 1 OR COALESCE(TRIM(explanation), '') = ''
                    OR explanation LIKE '%[핵심]%'
                    OR explanation LIKE '%[문맥]%'
                    OR explanation LIKE '%[한자]%'
                  )
                """,
                (user_version if "manual_edited" in have else 0,),
            )
            self.conn.execute("PRAGMA user_version = 2")
        if user_version < 3:
            fallback_now = _now_utc()
            rows = self.conn.execute(
                "SELECT id, first_seen, last_seen, starred, srs_due, srs_reps, srs_lapses, "
                "updated_at FROM saved_words"
            ).fetchall()
            for r in rows:
                updated_at = (r["updated_at"] or "").strip()
                if not updated_at:
                    updated_at = (
                        local_iso_to_utc(r["last_seen"])
                        or local_iso_to_utc(r["first_seen"])
                        or fallback_now
                    )
                starred_ts = updated_at if r["starred"] else None
                has_srs = (
                    r["srs_due"] is not None
                    or (r["srs_reps"] or 0) > 0
                    or (r["srs_lapses"] or 0) > 0
                )
                srs_ts = updated_at if has_srs else None
                self.conn.execute(
                    """
                    UPDATE saved_words
                    SET updated_at = ?,
                        meta_updated_at = ?,
                        starred_updated_at = ?,
                        srs_updated_at = ?,
                        deleted_at = NULL,
                        reset_at = NULL,
                        dirty = 1
                    WHERE id = ?
                    """,
                    (updated_at, updated_at, starred_ts, srs_ts, r["id"]),
                )
        if user_version < _SCHEMA_VERSION:
            self.conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        self.conn.commit()

    def save(self, e: Saved, *, overwrite_explanation: bool = False) -> None:
        """있으면 seen_count+1·last_seen 갱신 및 새 예문 누적(최대 3개), 없으면 삽입.

        soft-deleted 행이 존재하면 신규 단어로 부활시키고 reset_at을 기록한다.
        수동 편집(manual_edited=1)되거나 이미 구조화 정제된 설명은 비구조화 요약으로 덮어쓰지 않는다.
        """
        now = _now()
        now_utc = _now_utc()
        jlpt_val = getattr(e, "jlpt", "") or ""
        new_exp = (e.explanation or "").strip()
        changed = False
        with self._lock:
            row = self.conn.execute(
                "SELECT id, surface, reading, pos, gloss, explanation, context, jlpt, "
                "manual_edited, deleted_at FROM saved_words WHERE lemma = ?",
                (e.lemma,),
            ).fetchone()
            if row is not None and row["deleted_at"] is not None:
                cur = self.conn.execute(
                    """
                    UPDATE saved_words SET
                        surface            = ?,
                        reading            = ?,
                        pos                = ?,
                        gloss              = ?,
                        explanation        = ?,
                        context            = ?,
                        seen_count         = 1,
                        first_seen         = ?,
                        last_seen          = ?,
                        starred            = 0,
                        srs_due            = NULL,
                        srs_interval       = 0,
                        srs_ease           = 2.5,
                        srs_reps           = 0,
                        srs_lapses         = 0,
                        jlpt               = ?,
                        manual_edited      = 0,
                        refine_policy_updated_at = NULL,
                        pending_refinement = NULL,
                        pending_refinement_at = NULL,
                        explanation_updated_at = ?,
                        explanation_edited = 0,
                        updated_at         = ?,
                        srs_updated_at     = NULL,
                        starred_updated_at = NULL,
                        meta_updated_at    = ?,
                        deleted_at         = NULL,
                        reset_at           = ?,
                        dirty              = 1
                    WHERE id = ?
                    """,
                    (
                        e.surface,
                        e.reading,
                        e.pos,
                        e.gloss,
                        new_exp,
                        (e.context or "").strip(),
                        now,
                        now,
                        jlpt_val,
                        now_utc if new_exp else None,
                        now_utc,
                        now_utc,
                        now_utc,
                        row["id"],
                    ),
                )
                changed = cur.rowcount > 0
            elif row is not None:
                merged_context = _merge_contexts(row["context"] or "", e.context or "")
                old_exp = (row["explanation"] or "").strip()
                is_manual = bool(row["manual_edited"])
                if overwrite_explanation:
                    final_exp = new_exp or old_exp
                elif is_manual or _is_structured_explanation(old_exp) and not _is_structured_explanation(
                    new_exp
                ):
                    final_exp = old_exp
                else:
                    final_exp = new_exp or old_exp

                old_gloss = row["gloss"] or ""
                new_gloss = e.gloss if old_gloss == "" else old_gloss
                old_reading = row["reading"] or ""
                new_reading = e.reading if old_reading == "" else old_reading
                old_jlpt = row["jlpt"] or ""
                new_jlpt = jlpt_val if old_jlpt == "" else old_jlpt
                final_context = merged_context if merged_context != "" else row["context"]
                if final_exp != "":
                    exp_changed = final_exp != old_exp
                    exp_val = final_exp
                else:
                    exp_changed = False
                    exp_val = row["explanation"]

                meta_changed = (
                    (old_gloss == "" and bool(e.gloss))
                    or (old_reading == "" and bool(e.reading))
                    or (old_jlpt == "" and bool(jlpt_val))
                    or exp_changed
                )
                sql = (
                    "UPDATE saved_words SET "
                    "seen_count = seen_count + 1, "
                    "last_seen = ?, "
                    "gloss = ?, "
                    "explanation = ?, "
                    "reading = ?, "
                    "context = ?, "
                    "jlpt = ?, "
                    "updated_at = ?, "
                    "dirty = 1"
                )
                params: list = [
                    now,
                    new_gloss,
                    exp_val,
                    new_reading,
                    final_context,
                    new_jlpt,
                    now_utc,
                ]
                if meta_changed:
                    sql += ", meta_updated_at = ?"
                    params.append(now_utc)
                if exp_changed:
                    sql += ", explanation_edited = 0, pending_refinement = NULL, pending_refinement_at = NULL"
                    sql += ", explanation_updated_at = next_change_stamp(?, explanation_updated_at)"
                    params.append(now_utc)
                sql += " WHERE id = ? AND deleted_at IS NULL"
                params.append(row["id"])
                cur = self.conn.execute(sql, tuple(params))
                changed = cur.rowcount > 0
            else:
                cur = self.conn.execute(
                    """
                    INSERT INTO saved_words
                        (lemma, surface, reading, pos, gloss, explanation, context,
                         first_seen, last_seen, jlpt, updated_at, meta_updated_at, explanation_updated_at,
                         explanation_edited, dirty)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1)
                    """,
                    (
                        e.lemma,
                        e.surface,
                        e.reading,
                        e.pos,
                        e.gloss,
                        new_exp,
                        (e.context or "").strip(),
                        now,
                        now,
                        jlpt_val,
                        now_utc,
                        now_utc,
                        now_utc if new_exp else None,
                    ),
                )
                changed = cur.rowcount > 0
            self.conn.commit()
        if changed:
            self._notify_change()

    def has_lemma(self, lemma: str) -> bool:
        """해당 기본형(lemma)이 이미 단어장에 저장되어 있는지 확인."""
        if not lemma:
            return False
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM saved_words WHERE lemma = ? AND deleted_at IS NULL LIMIT 1",
                (lemma,),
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
        *,
        allow_ai_refine: bool = False,
    ) -> None:
        """단어장 창에서 사용자가 직접 수정한 읽기·설명·예문·JLPT를 반영."""
        updates: list[str] = []
        params: list = []
        meta_changed = False
        if reading is not None:
            updates.append("reading = ?")
            params.append(reading.strip())
            meta_changed = True
        if explanation is not None:
            updates.append("explanation = ?")
            params.append(explanation.strip())
            updates.append("manual_edited = ?")
            updates.extend(("pending_refinement = NULL", "pending_refinement_at = NULL"))
            params.append(0 if allow_ai_refine else 1)
            meta_changed = True
        if context is not None:
            updates.append("context = ?")
            params.append(context.strip())
        if jlpt is not None:
            updates.append("jlpt = ?")
            params.append(jlpt.strip())
            meta_changed = True
        if not updates:
            return
        now_utc = _now_utc()
        updates.append("updated_at = ?")
        params.append(now_utc)
        if meta_changed:
            updates.append("meta_updated_at = ?")
            params.append(now_utc)
        updates.append("dirty = 1")
        with self._lock:
            if explanation is not None:
                row = self.conn.execute(
                    "SELECT explanation, explanation_updated_at, refine_policy_updated_at "
                    "FROM saved_words WHERE id = ? AND deleted_at IS NULL",
                    (row_id,),
                ).fetchone()
                if row is None:
                    return
                policy_stamp = _next_change_stamp(now_utc, row["refine_policy_updated_at"])
                if explanation.strip() != (row["explanation"] or "").strip():
                    # 같은 편집의 두 시각은 기기 시계가 느려도 함께 전진한다.
                    policy_stamp = _next_change_stamp(policy_stamp, row["explanation_updated_at"])
                    updates.append("explanation_edited = 1")
                    updates.append("explanation_updated_at = ?")
                    params.append(policy_stamp)
                updates.append("refine_policy_updated_at = ?")
                params.append(policy_stamp)
            cur = self.conn.execute(
                f"UPDATE saved_words SET {', '.join(updates)} WHERE id = ? AND deleted_at IS NULL",
                (*params, row_id),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()

    def allow_automatic_refine(self, row_id: int) -> None:
        """사용자가 선택한 단어의 설명을 자동 정제 대상으로 다시 허용한다."""
        stamp = _now_utc()
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT refine_policy_updated_at FROM saved_words "
                "WHERE id = ? AND deleted_at IS NULL AND manual_edited = 1",
                (row_id,),
            ).fetchone()
            if row is None:
                return
            cur = self.conn.execute(
                "UPDATE saved_words SET manual_edited = 0, refine_policy_updated_at = ?, "
                "pending_refinement = NULL, pending_refinement_at = NULL, "
                "updated_at = ?, meta_updated_at = ?, dirty = 1 "
                "WHERE id = ? AND deleted_at IS NULL AND manual_edited = 1",
                (_next_change_stamp(stamp, row["refine_policy_updated_at"]), stamp, stamp, row_id),
            )
        if cur.rowcount:
            self._notify_change()

    def update_refined(self, row_id: int, jlpt: str, explanation: str) -> None:
        """AI 단어 정밀화 결과(JLPT 등급, 문맥 기반 심층 설명)를 저장."""
        norm_jlpt = (jlpt or "").strip().upper() or "기타"
        now_utc = _now_utc()
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET jlpt = ?, explanation = ?, explanation_edited = 0, "
                "explanation_updated_at = next_change_stamp(?, explanation_updated_at), "
                "pending_refinement = NULL, pending_refinement_at = NULL, "
                "updated_at = ?, meta_updated_at = ?, dirty = 1 "
                "WHERE id = ? AND deleted_at IS NULL",
                (norm_jlpt, explanation.strip(), now_utc, now_utc, now_utc, row_id),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()

    def update_refined_by_lemma(self, lemma: str, jlpt: str, explanation: str) -> bool:
        """lemma 기준으로 AI 단어 정밀화 결과(JLPT 등급, 문맥 기반 심층 설명)를 저장."""
        if not lemma:
            return False
        norm_jlpt = (jlpt or "").strip().upper() or "기타"
        now_utc = _now_utc()
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET jlpt = ?, explanation = ?, explanation_edited = 0, "
                "explanation_updated_at = next_change_stamp(?, explanation_updated_at), "
                "pending_refinement = NULL, pending_refinement_at = NULL, "
                "updated_at = ?, meta_updated_at = ?, dirty = 1 "
                "WHERE lemma = ? AND deleted_at IS NULL",
                (norm_jlpt, explanation.strip(), now_utc, now_utc, now_utc, lemma),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()
        return changed

    def update_refined_if_unchanged(self, original: sqlite3.Row, jlpt: str, explanation: str) -> bool:
        norm_jlpt = (jlpt or "").strip().upper() or "기타"
        now_utc = _now_utc()
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE saved_words SET jlpt = ?, explanation = ?,
                       explanation_edited = 0,
                       explanation_updated_at = next_change_stamp(?, explanation_updated_at),
                       pending_refinement = NULL, pending_refinement_at = NULL,
                       updated_at = ?, meta_updated_at = ?, dirty = 1
                WHERE id = ? AND lemma = ? AND first_seen IS ?
                      AND context IS ? AND explanation IS ? AND jlpt IS ?
                      AND refine_policy_updated_at IS ?
                      AND COALESCE(manual_edited, 0) = 0
                      AND deleted_at IS NULL
                """,
                (
                    norm_jlpt,
                    explanation.strip(),
                    now_utc,
                    now_utc,
                    now_utc,
                    original["id"],
                    original["lemma"],
                    original["first_seen"],
                    original["context"],
                    original["explanation"],
                    original["jlpt"],
                    original["refine_policy_updated_at"],
                ),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()
        return changed

    def get_unrefined_words(self, limit: int = 20) -> list[sqlite3.Row]:
        """미정제(JLPT 누락 또는 비구조화 설명, 단 수동 편집 제외) 단어 목록을 반환."""
        with self._lock:
            sql = (
                "SELECT * FROM saved_words "
                "WHERE deleted_at IS NULL "
                "AND COALESCE(manual_edited, 0) = 0 "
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
        conditions: list[str] = ["deleted_at IS NULL"]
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

        where = f"WHERE {' AND '.join(conditions)} "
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
            "deleted_at IS NULL",
            (
                "(lemma LIKE ? OR surface LIKE ? OR reading LIKE ? "
                "OR gloss LIKE ? OR explanation LIKE ? OR context LIKE ?)"
            ),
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
        now_utc = _now_utc()
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET deleted_at = ?, updated_at = ?, dirty = 1, "
                "pending_refinement = NULL, pending_refinement_at = NULL "
                "WHERE id = ? AND deleted_at IS NULL",
                (now_utc, now_utc, row_id),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()

    def set_star(self, row_id: int, starred: bool) -> None:
        now_utc = _now_utc()
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET starred = ?, updated_at = ?, starred_updated_at = ?, "
                "dirty = 1 WHERE id = ? AND deleted_at IS NULL",
                (int(starred), now_utc, now_utc, row_id),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()

    def count(self) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE deleted_at IS NULL"
            ).fetchone()[0]

    # ---------- SRS 복습 ----------
    def due_cards(self, limit: int | None = None, now: str | None = None) -> list[sqlite3.Row]:
        """복습 대상 카드: srs_due 가 NULL(신규) 이거나 now 이하."""
        now = now or date.today().isoformat()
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
        now = now or date.today().isoformat()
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
        now_utc = _now_utc()
        with self._lock:
            cur = self.conn.execute(
                "UPDATE saved_words SET srs_due=?, srs_interval=?, srs_ease=?, "
                "srs_reps=?, srs_lapses=?, updated_at=?, srs_updated_at=?, dirty=1 "
                "WHERE id=? AND deleted_at IS NULL",
                (due, interval, ease, reps, lapses, now_utc, now_utc, row_id),
            )
            self.conn.commit()
            changed = cur.rowcount > 0
        if changed:
            self._notify_change()

    # ---------- 동기화 헬퍼 ----------
    def get_dirty_rows(self, limit: int = 0) -> list[sqlite3.Row]:
        """미전송 로컬 변경 행 반환 (soft-deleted 행 포함)."""
        with self._lock:
            sql = "SELECT * FROM saved_words WHERE dirty = 1 ORDER BY updated_at ASC, id ASC"
            if limit > 0:
                sql += " LIMIT ?"
                return self.conn.execute(sql, (limit,)).fetchall()
            return self.conn.execute(sql).fetchall()

    def mark_rows_synced(
        self,
        snapshots: Sequence[
            sqlite3.Row | tuple[str, str | None, str | None, str | None, str | None, str | None]
        ],
        *,
        pushed_revisions: Mapping[str, int] | None = None,
    ) -> int:
        """업로드한 변경 번호를 기록하고 전송한 스냅샷과 동일한 행만 정리한다."""
        if not snapshots:
            return 0
        updated = 0
        with self._lock, self.conn:
            if pushed_revisions:
                # Keep the revision even if a newer edit prevents clearing dirty below.
                self.conn.executemany(
                    "UPDATE saved_words SET last_pushed_revision = ? WHERE lemma = ?",
                    ((revision, lemma) for lemma, revision in pushed_revisions.items()),
                )
            for snapshot in snapshots:
                if isinstance(snapshot, sqlite3.Row):
                    columns = _SYNC_COLUMNS
                    values = tuple(snapshot[col] for col in columns)
                else:
                    columns = (
                        "lemma", "updated_at", "srs_updated_at", "starred_updated_at",
                        "meta_updated_at", "reset_at",
                    )
                    values = snapshot
                matching = " AND ".join(f"{col} IS ?" for col in columns)
                cur = self.conn.execute(
                    f"UPDATE saved_words SET dirty = 0 WHERE dirty = 1 AND {matching}",
                    values,
                )
                updated += cur.rowcount
        return updated

    def apply_remote_rows(self, remote_rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
        """원격 행 목록을 단일 트랜잭션으로 로컬 DB에 반영(변경 리스너 미호출)."""
        stats = {"inserted": 0, "updated": 0, "merged": 0, "unchanged": 0}
        if not remote_rows:
            return stats

        insert_cols = (*_SYNC_COLUMNS, "dirty")
        insert_sql = (
            f"INSERT INTO saved_words ({', '.join(insert_cols)}) "
            f"VALUES ({', '.join('?' for _ in insert_cols)})"
        )
        update_cols = tuple(c for c in _SYNC_COLUMNS if c != "lemma")
        update_sql = (
            f"UPDATE saved_words SET {', '.join(f'{c} = ?' for c in update_cols)}, "
            "dirty = ? WHERE id = ?"
        )

        with self._lock:
            try:
                for raw_remote in remote_rows:
                    rem = _normalize_word_row(raw_remote, remote_seen_utc=True)
                    lemma = rem["lemma"].strip()
                    if not lemma:
                        continue
                    rem["lemma"] = lemma

                    existing = self.conn.execute(
                        "SELECT * FROM saved_words WHERE lemma = ?", (lemma,)
                    ).fetchone()
                    pushed_revision = existing["last_pushed_revision"] if existing is not None else None
                    if pushed_revision is not None and raw_remote.get("server_revision") == pushed_revision:
                        stats["unchanged"] += 1
                        continue
                    if existing is None:
                        self.conn.execute(
                            insert_sql, tuple(rem[c] for c in _SYNC_COLUMNS) + (0,)
                        )
                        stats["inserted"] += 1
                    elif not existing["dirty"]:
                        loc = _normalize_word_row(existing, remote_seen_utc=False)
                        if _synced_rows_equal(loc, rem):
                            stats["unchanged"] += 1
                        else:
                            self.conn.execute(
                                update_sql,
                                tuple(rem[c] for c in update_cols) + (0, existing["id"]),
                            )
                            stats["updated"] += 1
                    else:
                        merged = merge_word_rows(existing, rem)
                        self.conn.execute(
                            update_sql,
                            tuple(merged[c] for c in update_cols) + (1, existing["id"]),
                        )
                        stats["merged"] += 1
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
        return stats

    def get_sync_meta(self, key: str) -> str | None:
        """sync_meta 테이블에서 동기화 메타 값 조회."""
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM sync_meta WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row is not None else None

    def set_sync_meta(self, key: str, value: str | None) -> None:
        """sync_meta 테이블에 동기화 메타 값 저장(None이면 삭제)."""
        with self._lock:
            if value is None:
                self.conn.execute("DELETE FROM sync_meta WHERE key = ?", (key,))
            else:
                self.conn.execute(
                    "INSERT INTO sync_meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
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
                "SELECT * FROM saved_words WHERE id = ? AND deleted_at IS NULL",
                (row_id,),
            ).fetchone()

    def get_by_lemma(self, lemma: str) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM saved_words WHERE lemma = ? AND deleted_at IS NULL",
                (lemma,),
            ).fetchone()

    def get_study_stats(self, now: str | None = None) -> dict[str, int]:
        """단어장 학습 현황 요약(총 단어, 오늘 복습 대상, 중요, 취약 Leech, 장기 기억 완료)."""
        now = now or date.today().isoformat()
        with self._lock:
            total = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE deleted_at IS NULL"
            ).fetchone()[0]
            due = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words "
                "WHERE deleted_at IS NULL AND (srs_due IS NULL OR srs_due <= ?)",
                (now,),
            ).fetchone()[0]
            starred = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words WHERE deleted_at IS NULL AND starred = 1"
            ).fetchone()[0]
            leeches = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words "
                "WHERE deleted_at IS NULL AND COALESCE(srs_lapses, 0) >= ?",
                (LEECH_LAPSE_THRESHOLD,),
            ).fetchone()[0]
            mastered = self.conn.execute(
                "SELECT COUNT(*) FROM saved_words "
                "WHERE deleted_at IS NULL AND COALESCE(srs_interval, 0) >= 21"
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
            except Exception:  # noqa: BLE001 — a failed Anki note must not stop the remaining notes
                failed += 1

        return {"added": added, "updated": updated, "failed": failed}

    def close(self) -> None:
        with self._lock:
            self.conn.close()
