"""Supabase(PostgreSQL) Local-First 비동기 증분 동기화 매니저.

설계 원칙:
- 로컬 SQLite(0ms)에 항상 먼저 커밋하고, 백그라운드 워커가 변경분만 배치 upsert/pull 수행.
- 동기화 대상: `saved_words`, `review_logs`, `dialogue_log`, `entity_states`.
- 동기화 제외: `llm_cache.db` (로컬 전용 캐시 — 클라우드 용량·트래픽 낭비 방지).
- 충돌 해결:
  - `saved_words`, `entity_states`: `updated_at` UTC 타임스탬프 기준 Last-Write-Wins(LWW) + 소프트 삭제(`deleted_at`).
  - `review_logs`, `dialogue_log`: 불변 append-only 로그 (`sync_id` 기준 중복 무시 upsert).
- 키 미설정/오프라인/네트워크 오류 시 앱을 블로킹하거나 크래시하지 않고 로컬 전용으로 안전 폴백.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

from config import (
    SUPABASE_KEY,
    SUPABASE_SYNC_ENABLED,
    SUPABASE_SYNC_INTERVAL_SEC,
    SUPABASE_URL,
    SUPABASE_USER_ID,
)

SYNCED_TABLES: tuple[str, ...] = (
    "saved_words",
    "review_logs",
    "dialogue_log",
    "entity_states",
)
APPEND_ONLY_TABLES: frozenset[str] = frozenset({"review_logs", "dialogue_log"})
EXCLUDED_DBS: tuple[str, ...] = ("llm_cache.db",)

_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "saved_words": (
        "sync_id", "lemma", "surface", "reading", "pos", "gloss", "explanation",
        "context", "seen_count", "first_seen", "last_seen", "starred", "srs_due",
        "srs_interval", "srs_ease", "srs_reps", "srs_lapses", "jlpt", "refined",
        "updated_at", "deleted_at",
    ),
    "review_logs": (
        "sync_id", "card_id", "card_sync_id", "reviewed_at_ms", "rating", "elapsed_days",
        "scheduled_days", "answer_time_ms", "grade_time_ms",
        "daily_review_count", "daily_new_count", "sibling_group_id",
        "updated_at", "deleted_at",
    ),
    "dialogue_log": (
        "sync_id", "session_id", "game_title", "turn_idx", "speaker_id",
        "source_text", "translated_text", "created_at", "updated_at", "deleted_at",
    ),
    "entity_states": (
        "sync_id", "game_title", "entity_name", "target_entity", "attribute",
        "value", "valid_from_turn", "valid_to_turn", "created_at", "updated_at", "deleted_at",
    ),
}

_SYNC_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_state (
    table_name     TEXT PRIMARY KEY,
    last_pushed_at TEXT NOT NULL DEFAULT '',
    last_pulled_at TEXT NOT NULL DEFAULT ''
);
"""


_SAVED_WORDS_NOT_NULL_DEFAULTS: dict[str, object] = {
    "surface": "",
    "reading": "",
    "pos": "",
    "gloss": "",
    "explanation": "",
    "context": "",
    "jlpt": "",
    "seen_count": 0,
    "starred": 0,
    "srs_interval": 0,
    "srs_ease": 2.5,
    "srs_reps": 0,
    "srs_lapses": 0,
    "refined": 0,
}


def _canonical_iso_ts(ts: str | None) -> str:
    """UTC 타임스탬프를 YYYY-MM-DDTHH:MM:SS.fffZ 형식으로 정규화."""
    if not ts:
        return ""
    s = str(ts).strip()
    if not s:
        return ""
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except ValueError:
        return s


def _parse_ts(ts: str | None) -> float:
    if not ts:
        return 0.0
    s = str(ts).strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _max_ts(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    return a if _parse_ts(a) >= _parse_ts(b) else b


class SupabaseRestClient:
    """표준 라이브러리 urllib 기반 경량 Supabase PostgREST 클라이언트."""

    def __init__(
        self,
        url: str,
        key: str,
        timeout_sec: float = 15.0,
        *,
        access_token: str = "",
    ):
        self._url = (url or "").strip().rstrip("/")
        self._key = (key or "").strip()
        self._access_token = (access_token or "").strip()
        self._timeout = max(1.0, float(timeout_sec))

    def is_configured(self) -> bool:
        return bool(self._url and self._key)

    def _headers(self, prefer: str = "") -> dict[str, str]:
        bearer = self._access_token or self._key
        h = {
            "apikey": self._key,
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if prefer:
            h["Prefer"] = prefer
        return h

    def upsert(
        self,
        table: str,
        rows: list[dict],
        *,
        ignore_duplicates: bool = False,
    ) -> list[dict]:
        if not rows:
            return []
        on_conflict = "user_id,lemma" if table == "saved_words" else "sync_id"
        endpoint = f"{self._url}/rest/v1/{table}?on_conflict={on_conflict}"
        resolution = "ignore-duplicates" if ignore_duplicates else "merge-duplicates"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(rows, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(prefer=f"resolution={resolution},return=minimal"),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(body) if body else []

    def pull(
        self,
        table: str,
        *,
        user_id: str,
        since_updated_at: str = "",
        limit: int = 500,
    ) -> list[dict]:
        params = [
            ("user_id", f"eq.{user_id}"),
            ("order", "updated_at.asc"),
            ("limit", str(int(limit))),
        ]
        if since_updated_at:
            params.append(("updated_at", f"gt.{since_updated_at}"))
        qs = urllib.parse.urlencode(params)
        endpoint = f"{self._url}/rest/v1/{table}?{qs}"
        req = urllib.request.Request(
            endpoint,
            headers=self._headers(),
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
            data = json.loads(body) if body else []
            return data if isinstance(data, list) else []


@dataclass
class SyncReport:
    ok: bool = True
    skipped: bool = False
    reason: str = ""
    pushed: dict[str, int] = field(default_factory=dict)
    pulled: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


class SupabaseSyncManager:
    """로컬 SQLite(VocabStore, NarrativeMemory) ↔ Supabase 비동기 증분 동기화."""

    def __init__(
        self,
        vocab_store=None,
        narrative_memory=None,
        *,
        client=None,
        url: str = SUPABASE_URL,
        key: str = SUPABASE_KEY,
        user_id: str = SUPABASE_USER_ID,
        enabled: bool = SUPABASE_SYNC_ENABLED,
        interval_sec: int = SUPABASE_SYNC_INTERVAL_SEC,
        batch_size: int = 200,
    ):
        self._vocab = vocab_store
        self._narrative = narrative_memory
        self._user_id = (user_id or "").strip()
        self._enabled = bool(enabled)
        self._interval_sec = max(10, int(interval_sec))
        self._batch_size = max(1, int(batch_size))
        self._client = (
            client
            if client is not None
            else (SupabaseRestClient(url, key) if (url and key) else None)
        )
        self._sync_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._bg_thread: threading.Thread | None = None
        self._ensure_sync_state_tables()

    def is_ready(self) -> bool:
        if not self._enabled or self._client is None or not self._user_id:
            return False
        is_cfg = getattr(self._client, "is_configured", None)
        if callable(is_cfg) and not is_cfg():
            return False
        return True

    def _store_for_table(self, table: str):
        if table in ("saved_words", "review_logs"):
            return self._vocab
        if table in ("dialogue_log", "entity_states"):
            return self._narrative
        return None

    def _ensure_sync_state_tables(self) -> None:
        seen: set[int] = set()
        for store in (self._vocab, self._narrative):
            if store is None or id(store) in seen:
                continue
            seen.add(id(store))
            lock = getattr(store, "_lock", threading.RLock())
            with lock:
                store.conn.executescript(_SYNC_STATE_SCHEMA)
                store.conn.commit()

    def get_sync_state(self, table: str) -> tuple[str, str]:
        store = self._store_for_table(table)
        if store is None:
            return "", ""
        lock = getattr(store, "_lock", threading.RLock())
        with lock:
            row = store.conn.execute(
                "SELECT last_pushed_at, last_pulled_at FROM sync_state WHERE table_name = ?",
                (table,),
            ).fetchone()
            if row is None:
                return "", ""
            return str(row["last_pushed_at"] or ""), str(row["last_pulled_at"] or "")

    def _set_sync_state(
        self,
        table: str,
        *,
        last_pushed_at: str | None = None,
        last_pulled_at: str | None = None,
    ) -> None:
        store = self._store_for_table(table)
        if store is None:
            return
        cur_push, cur_pull = self.get_sync_state(table)
        new_push = cur_push if last_pushed_at is None else last_pushed_at
        new_pull = cur_pull if last_pulled_at is None else last_pulled_at
        lock = getattr(store, "_lock", threading.RLock())
        with lock:
            store.conn.execute(
                """
                INSERT INTO sync_state(table_name, last_pushed_at, last_pulled_at)
                VALUES (?, ?, ?)
                ON CONFLICT(table_name) DO UPDATE SET
                    last_pushed_at = excluded.last_pushed_at,
                    last_pulled_at = excluded.last_pulled_at
                """,
                (table, new_push, new_pull),
            )
            store.conn.commit()

    def _fetch_local_changes(
        self, table: str, since_ts: str, *, after_sync_id: str = ""
    ) -> list[dict]:
        store = self._store_for_table(table)
        if store is None:
            return []
        cols = _TABLE_COLUMNS[table]
        col_sql = ", ".join(cols)
        lock = getattr(store, "_lock", threading.RLock())
        with lock:
            if since_ts and after_sync_id:
                rows = store.conn.execute(
                    f"SELECT {col_sql} FROM {table} "
                    "WHERE updated_at > ? OR (updated_at = ? AND sync_id > ?) "
                    "ORDER BY updated_at ASC, sync_id ASC LIMIT ?",
                    (since_ts, since_ts, after_sync_id, self._batch_size),
                ).fetchall()
            elif since_ts:
                rows = store.conn.execute(
                    f"SELECT {col_sql} FROM {table} "
                    "WHERE updated_at > ? ORDER BY updated_at ASC, sync_id ASC LIMIT ?",
                    (since_ts, self._batch_size),
                ).fetchall()
            else:
                rows = store.conn.execute(
                    f"SELECT {col_sql} FROM {table} ORDER BY updated_at ASC, sync_id ASC LIMIT ?",
                    (self._batch_size,),
                ).fetchall()
        out: list[dict] = []
        for r in rows:
            d = dict(r)
            if not d.get("sync_id"):
                continue
            if table == "saved_words":
                for col, default in _SAVED_WORDS_NOT_NULL_DEFAULTS.items():
                    if d.get(col) is None:
                        d[col] = default
            elif table == "review_logs" and d.get("card_sync_id") is None:
                d["card_sync_id"] = ""
            d["updated_at"] = _canonical_iso_ts(d.get("updated_at")) or str(d.get("updated_at") or "")
            if d.get("deleted_at") is not None:
                d["deleted_at"] = _canonical_iso_ts(d.get("deleted_at"))
            d["user_id"] = self._user_id
            out.append(d)
        return out

    def _apply_remote_row(self, table: str, row: dict) -> bool:
        """원격 행을 로컬 SQLite에 반영 (LWW / append-only 중복 무시)."""
        store = self._store_for_table(table)
        if store is None:
            return False
        sync_id = str(row.get("sync_id") or "").strip()
        if not sync_id:
            return False
        cols = _TABLE_COLUMNS[table]
        normalized = dict(row)
        remote_ts = _canonical_iso_ts(normalized.get("updated_at"))
        normalized["updated_at"] = remote_ts
        if normalized.get("deleted_at") is not None:
            normalized["deleted_at"] = _canonical_iso_ts(normalized.get("deleted_at")) or None
        lock = getattr(store, "_lock", threading.RLock())
        with lock:
            if table in APPEND_ONLY_TABLES:
                existing = store.conn.execute(
                    f"SELECT 1 FROM {table} WHERE sync_id = ? LIMIT 1", (sync_id,)
                ).fetchone()
                if existing is not None:
                    return False
                if table == "review_logs":
                    card_sync_id = str(normalized.get("card_sync_id") or "").strip()
                    normalized["card_sync_id"] = card_sync_id
                    if card_sync_id:
                        sw_row = store.conn.execute(
                            "SELECT id FROM saved_words WHERE sync_id = ? LIMIT 1",
                            (card_sync_id,),
                        ).fetchone()
                        if sw_row is not None:
                            normalized["card_id"] = int(sw_row["id"])
                values = [normalized.get(c) for c in cols]
                placeholders = ", ".join("?" for _ in cols)
                store.conn.execute(
                    f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                    tuple(values),
                )
                store.conn.commit()
                return True

            # Mutable table (saved_words / entity_states): updated_at 기준 LWW
            existing = None
            if table == "saved_words":
                existing = store.conn.execute(
                    "SELECT id, sync_id, updated_at FROM saved_words WHERE sync_id = ? OR lemma = ? LIMIT 1",
                    (sync_id, str(normalized.get("lemma") or "")),
                ).fetchone()
            else:
                existing = store.conn.execute(
                    f"SELECT id, sync_id, updated_at FROM {table} WHERE sync_id = ? LIMIT 1",
                    (sync_id,),
                ).fetchone()

            if existing is not None:
                local_ts = str(existing["updated_at"] or "")
                if _parse_ts(remote_ts) <= _parse_ts(local_ts):
                    return False
                old_sync_id = str(existing["sync_id"] or "")
                set_cols = [c for c in cols if c != "sync_id"]
                set_sql = ", ".join(f"{c} = ?" for c in set_cols)
                params = [normalized.get(c) for c in set_cols] + [existing["id"]]
                store.conn.execute(
                    f"UPDATE {table} SET sync_id = ?, {set_sql} WHERE id = ?",
                    (sync_id, *params),
                )
                if table == "saved_words" and old_sync_id != sync_id:
                    store.conn.execute(
                        "UPDATE review_logs SET card_sync_id = ? WHERE card_id = ? OR card_sync_id = ?",
                        (sync_id, existing["id"], old_sync_id),
                    )
                store.conn.commit()
                return True

            values = [normalized.get(c) for c in cols]
            placeholders = ", ".join("?" for _ in cols)
            store.conn.execute(
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                tuple(values),
            )
            store.conn.commit()
            return True

    def sync_once(self) -> SyncReport:
        """모든 동기화 대상 테이블에 대해 1회 증분 pull -> push 수행 (오류 시 안전 폴백)."""
        if not self.is_ready():
            return SyncReport(ok=True, skipped=True, reason="disabled_or_unconfigured")
        if not self._sync_lock.acquire(blocking=False):
            return SyncReport(ok=True, skipped=True, reason="sync_in_progress")
        report = SyncReport(ok=True)
        try:
            for table in SYNCED_TABLES:
                if self._store_for_table(table) is None:
                    continue
                try:
                    last_pushed, last_pulled = self.get_sync_state(table)

                    # 1) Pull remote changes first (reconcile lemma/sync_id & preserve LWW)
                    remote_rows = self._client.pull(
                        table,
                        user_id=self._user_id,
                        since_updated_at=last_pulled,
                        limit=self._batch_size,
                    )
                    applied = 0
                    max_pull_ts = last_pulled
                    just_pulled: set[tuple[str, str]] = set()
                    for r in remote_rows or []:
                        if isinstance(r, dict):
                            r_ts = _canonical_iso_ts(r.get("updated_at"))
                            r_sid = str(r.get("sync_id") or "").strip()
                            if self._apply_remote_row(table, r):
                                applied += 1
                                if r_sid:
                                    just_pulled.add((r_sid, r_ts))
                            max_pull_ts = _max_ts(max_pull_ts, r_ts)
                    if remote_rows:
                        self._set_sync_state(table, last_pulled_at=max_pull_ts)
                    report.pulled[table] = applied

                    # 2) Push local changes (paginated across timestamp ties, skip just-pulled echoes)
                    pushed_total = 0
                    cur_ts = last_pushed
                    cur_sid = ""
                    while True:
                        local_batch = self._fetch_local_changes(
                            table, cur_ts, after_sync_id=cur_sid
                        )
                        if not local_batch:
                            break
                        to_push = [
                            r
                            for r in local_batch
                            if (str(r.get("sync_id") or "").strip(), str(r.get("updated_at") or ""))
                            not in just_pulled
                        ]
                        if to_push:
                            self._client.upsert(
                                table,
                                to_push,
                                ignore_duplicates=(table in APPEND_ONLY_TABLES),
                            )
                            pushed_total += len(to_push)
                        last_row = local_batch[-1]
                        next_ts = str(last_row.get("updated_at") or "")
                        next_sid = str(last_row.get("sync_id") or "")
                        if next_ts == cur_ts and next_sid == cur_sid:
                            break
                        cur_ts = _max_ts(cur_ts, next_ts)
                        cur_sid = next_sid
                        self._set_sync_state(table, last_pushed_at=cur_ts)
                        if len(local_batch) < self._batch_size:
                            break
                    report.pushed[table] = pushed_total
                except Exception as e:  # noqa: BLE001
                    report.ok = False
                    report.errors[table] = f"{type(e).__name__}: {e}"
        finally:
            self._sync_lock.release()
        return report

    def start_background(self) -> bool:
        """주기적 백그라운드 동기화 데몬 스레드 시작 (미설정/비활성 시 False)."""
        if not self.is_ready():
            return False
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return True
        self._stop_event.clear()

        def _loop() -> None:
            # 시작 직후 1회 비동기 동기화
            self.sync_once()
            while not self._stop_event.wait(self._interval_sec):
                self.sync_once()

        self._bg_thread = threading.Thread(target=_loop, daemon=True)
        self._bg_thread.start()
        return True

    def stop_background(self, *, flush: bool = False, timeout_sec: float = 2.0) -> None:
        self._stop_event.set()
        if self._bg_thread is not None and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=timeout_sec)
        if flush and self.is_ready():
            self.sync_once()
