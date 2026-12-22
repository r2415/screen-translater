"""Supabase Auth and PostgREST clients for vocabulary synchronization."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from config import APP_DIR, is_supabase_configured
from review.store import (
    _SYNC_COLUMNS,
    VocabStore,
    _atomic_write_text,
    _normalize_word_row,
    _now_utc,
    _parse_utc_ts,
    local_iso_to_utc,
)


class SupabaseSyncError(RuntimeError):
    pass


class SupabaseAuthError(SupabaseSyncError):
    pass


class SupabaseUserMismatchError(SupabaseSyncError):
    def __init__(self):
        super().__init__("이 단어장은 다른 Supabase 계정에 연결되어 있습니다.")


def validate_supabase_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    error = "SUPABASE_URL에 유효한 HTTPS 주소 또는 루프백 HTTP 주소를 입력하세요."
    if re.search(r"[\s\x00-\x1f\x7f\\?#]", cleaned):
        raise ValueError(error)
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?", parsed.netloc)
        or port == 0
        or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError(error)
    return parsed._replace(scheme=parsed.scheme.lower(), netloc=parsed.netloc.lower()).geturl()


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "Supabase redirects are disabled", headers, fp)


def _make_opener(url):
    # A loopback HTTP URL must connect directly to the local development server.
    if url.startswith("http://"):
        return build_opener(ProxyHandler({}), _NoRedirectHandler)
    return build_opener(_NoRedirectHandler)


def _env_seconds(source, key, default, *, allow_zero=False):
    try:
        value = float(source.get(key, ""))
    except (ValueError, TypeError):
        return default
    return value if math.isfinite(value) and (value > 0 or (allow_zero and value == 0)) else default


@dataclass(frozen=True)
class SupabaseConfig:
    url: str
    anon_key: str = field(repr=False)
    email: str = field(repr=False)
    password: str = field(repr=False)
    debounce_sec: float = 2.0
    timeout_sec: float = 15.0
    session_path: Path = APP_DIR / "supabase_session.json"

    def __post_init__(self):
        object.__setattr__(self, "url", validate_supabase_url(self.url))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SupabaseConfig | None:
        source = os.environ if env is None else env
        if not is_supabase_configured(source):
            return None
        return cls(
            source["SUPABASE_URL"].strip(),
            source["SUPABASE_ANON_KEY"].strip(),
            source["SUPABASE_EMAIL"].strip(),
            source["SUPABASE_PASSWORD"].strip(),
            debounce_sec=_env_seconds(source, "SUPABASE_SYNC_DEBOUNCE_SEC", 2.0, allow_zero=True),
            timeout_sec=_env_seconds(source, "SUPABASE_TIMEOUT_SEC", 15.0),
        )


class _HTTPStatus(SupabaseSyncError):
    def __init__(self, code: int):
        self.code = code
        super().__init__(f"Supabase 요청 실패 (HTTP {code}).")


def _request_json(config, opener, path, *, payload=None, headers=None):
    request_headers = {"apikey": config.anon_key, "Accept": "application/json", **(headers or {})}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    try:
        request = Request(config.url + path, data=data, headers=request_headers)
        with opener.open(request, timeout=config.timeout_sec) as response:
            body = response.read()
    except HTTPError as exc:
        exc.close()
        raise _HTTPStatus(exc.code) from None
    except (OSError, ValueError):
        raise SupabaseSyncError("Supabase 서버에 연결할 수 없습니다.") from None
    try:
        return json.loads(body) if body else None
    except (ValueError, UnicodeError):
        raise SupabaseSyncError("Supabase 응답 형식이 올바르지 않습니다.") from None


def _valid_session(session):
    return (
        isinstance(session, dict)
        and all(isinstance(session.get(key), str) and session[key].strip()
                for key in ("user_id", "access_token", "refresh_token"))
        and isinstance(session.get("expires_at"), (int, float))
        and math.isfinite(session["expires_at"])
    )


class SupabaseAuthClient:
    def __init__(self, config: SupabaseConfig, opener=None, clock=time.time):
        self._config = config
        self._opener = opener if opener is not None else _make_opener(config.url)
        self._clock = clock
        self._lock = threading.Lock()
        self._session = self._load_session()

    def _load_session(self):
        try:
            session = json.loads(self._config.session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            _valid_session(session)
            and session.get("supabase_url") == self._config.url
            and session.get("email") == self._config.email
        ):
            return session
        return None

    def _grant(self, grant_type, payload):
        try:
            response = _request_json(
                self._config, self._opener, f"/auth/v1/token?grant_type={grant_type}",
                payload=payload,
            )
        except _HTTPStatus as exc:
            if exc.code in {400, 401, 403}:
                raise SupabaseAuthError("Supabase 인증에 실패했습니다.") from None
            raise
        if not isinstance(response, dict) or not isinstance(response.get("user"), dict):
            raise SupabaseAuthError("Supabase 인증 응답이 올바르지 않습니다.")
        expires_at = response.get("expires_at")
        if expires_at is None and isinstance(response.get("expires_in"), (int, float)):
            expires_at = self._clock() + response["expires_in"]
        session = {
            "supabase_url": self._config.url,
            "email": self._config.email,
            "user_id": response["user"].get("id"),
            "access_token": response.get("access_token"),
            "refresh_token": response.get("refresh_token"),
            "expires_at": expires_at,
        }
        if not _valid_session(session) or expires_at <= self._clock():
            raise SupabaseAuthError("Supabase 인증 응답이 올바르지 않습니다.")
        return session

    def ensure_session(self, force_refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            session = self._session
            if session and not force_refresh and session["expires_at"] >= self._clock() + 60:
                return session.copy()
            if session:
                try:
                    session = self._grant("refresh_token", {"refresh_token": session["refresh_token"]})
                except SupabaseAuthError:
                    session = None
            if session is None:
                session = self._grant(
                    "password", {"email": self._config.email, "password": self._config.password},
                )
            try:
                _atomic_write_text(
                    self._config.session_path, lambda f: json.dump(session, f),
                    encoding="utf-8", newline="",
                )
            except OSError:
                # The in-memory token is usable even when the cache cannot be written.
                pass
            self._session = session
            return session.copy()

    def invalidate(self) -> None:
        with self._lock:
            self._session = None
            try:
                self._config.session_path.unlink(missing_ok=True)
            except OSError:
                raise SupabaseAuthError("Supabase 세션 캐시를 삭제할 수 없습니다.") from None


def _page_key(row):
    try:
        stamp, row_id = row["server_updated_at"], row["id"]
        timestamp = datetime.fromisoformat(stamp)
        if timestamp.tzinfo is not None and re.fullmatch(r"[a-zA-Z0-9-]+", row_id):
            return timestamp, row_id
    except (KeyError, TypeError, ValueError):
        pass
    raise SupabaseSyncError("Supabase 페이지 응답이 올바르지 않습니다.")


def _word_payload(row, user_id):
    source = dict(row)
    word = _normalize_word_row(source)
    first_seen = local_iso_to_utc(source.get("first_seen"))
    last_seen = local_iso_to_utc(source.get("last_seen"))
    if _parse_utc_ts(word["updated_at"]) is None:
        word["updated_at"] = last_seen or first_seen or _now_utc()
    word["first_seen"] = first_seen or last_seen or word["updated_at"]
    word["last_seen"] = last_seen or first_seen or word["updated_at"]
    word["starred"] = bool(word["starred"])
    word["manual_edited"] = bool(word["manual_edited"])
    word["explanation_edited"] = bool(word["explanation_edited"])
    return {**{col: value for col, value in word.items() if col in source}, "user_id": user_id}


class SupabaseRestClient:
    def __init__(self, config: SupabaseConfig, auth: SupabaseAuthClient, opener=None):
        self._config = config
        self._auth = auth
        self._opener = opener if opener is not None else _make_opener(config.url)

    def _request(self, params, session, user_id, **kwargs):
        path = "/rest/v1/saved_words?" + urlencode(params)
        extra_headers = kwargs.pop("headers", {})
        for attempt in range(2):
            if session["user_id"] != user_id:
                raise SupabaseUserMismatchError()
            try:
                data = _request_json(
                    self._config, self._opener, path,
                    headers={**extra_headers, "Authorization": f"Bearer {session['access_token']}"},
                    **kwargs,
                )
            except _HTTPStatus as exc:
                if exc.code != 401:
                    raise
                if attempt:
                    raise SupabaseAuthError("Supabase 인증에 실패했습니다 (HTTP 401).") from None
                session = self._auth.ensure_session(force_refresh=True)
            else:
                return data, session

    def pull_since(
        self, cursor: str | None, page_size: int = 500, *, user_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        if page_size < 1:
            raise ValueError("page_size must be positive")
        session = self._auth.ensure_session()
        user_id = user_id if user_id is not None else session["user_id"]
        params = {"order": "server_updated_at.asc,id.asc", "limit": str(page_size)}
        if cursor is not None:
            params["server_updated_at"] = f"gte.{cursor}"
        rows = []
        previous_key = None
        while True:
            page, session = self._request(params, session, user_id)
            if not isinstance(page, list):
                raise SupabaseSyncError("Supabase 페이지 응답이 올바르지 않습니다.")
            if not page:
                return rows, rows[-1]["server_updated_at"] if rows else cursor
            for row in page:
                key = _page_key(row)
                if previous_key is not None and key <= previous_key:
                    raise SupabaseSyncError("Supabase 페이지 정렬 순서가 올바르지 않습니다.")
                previous_key = key
                rows.append(row)
            stamp, row_id = page[-1]["server_updated_at"], page[-1]["id"]
            params["or"] = f"(server_updated_at.gt.{stamp},and(server_updated_at.eq.{stamp},id.gt.{row_id}))"

    def pull_revisions(
        self, cursor: int, page_size: int = 500, *, user_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        if page_size < 1 or cursor < 0:
            raise ValueError("page_size must be positive and cursor must be nonnegative")
        session = self._auth.ensure_session()
        user_id = user_id if user_id is not None else session["user_id"]
        params = {
            "select": ",".join((*_SYNC_COLUMNS, "server_revision")),
            "order": "server_revision.asc",
            "limit": str(page_size),
        }
        rows = []
        while True:
            params["server_revision"] = f"gt.{cursor}"
            try:
                page, session = self._request(params, session, user_id)
            except _HTTPStatus as exc:
                if exc.code == 400:
                    raise SupabaseSyncError(
                        "Supabase 서버 스키마를 확인하세요. SQL Editor에서 최신 supabase/schema.sql을 실행하세요."
                    ) from None
                raise
            if not isinstance(page, list):
                raise SupabaseSyncError("Supabase 페이지 응답이 올바르지 않습니다.")
            if not page:
                return rows, cursor
            for row in page:
                revision = row.get("server_revision") if isinstance(row, dict) else None
                if type(revision) is not int or revision <= cursor:
                    raise SupabaseSyncError("Supabase 변경 번호가 올바르지 않습니다.")
                cursor = revision
                rows.append(row)

    def upsert_words(
        self, rows: Sequence[Mapping[str, Any]], user_id: str, batch_size: int = 100,
        *, pull_cutoff: int | None = None,
        on_batch: Callable[[Sequence[Mapping[str, Any]], dict[str, int]], None] | None = None,
    ) -> int:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if not rows:
            return 0
        session = self._auth.ensure_session()
        headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
        params = {"on_conflict": "user_id,lemma"}
        if on_batch is not None:
            headers["Prefer"] = "resolution=merge-duplicates,return=representation"
            params["select"] = "lemma,server_revision"
        if pull_cutoff is not None:
            headers["X-Screen-Translater-Pull-Cutoff"] = str(pull_cutoff)
        for start in range(0, len(rows), batch_size):
            batch = rows[start:start + batch_size]
            payload = [_word_payload(row, user_id) for row in batch]
            try:
                response, session = self._request(params, session, user_id, payload=payload, headers=headers)
            except _HTTPStatus as exc:
                if exc.code == 409 and pull_cutoff is not None:
                    raise SupabaseSyncError(
                        "다른 기기에서 단어를 변경했습니다. 다시 동기화하면 변경 사항을 병합합니다."
                    ) from None
                raise
            if on_batch is not None:
                expected = {row["lemma"] for row in payload}
                revisions = {}
                error = "Supabase 업로드 변경 번호를 확인할 수 없습니다."
                if not isinstance(response, list) or len(response) != len(expected):
                    raise SupabaseSyncError(error)
                for row in response:
                    item = row if isinstance(row, dict) else {}
                    lemma, revision = item.get("lemma"), item.get("server_revision")
                    if (
                        not isinstance(lemma, str) or lemma not in expected or lemma in revisions
                        or type(revision) is not int or revision <= (pull_cutoff or 0)
                    ):
                        raise SupabaseSyncError(error)
                    revisions[lemma] = revision
                on_batch(batch, revisions)
        return len(rows)


@dataclass(frozen=True)
class SyncResult:
    ok: bool
    pulled: int = 0
    pushed: int = 0
    error: str = ""


class SupabaseSyncManager:
    def __init__(
        self,
        vocab: VocabStore,
        config: SupabaseConfig,
        auth_client: SupabaseAuthClient | None = None,
        rest_client: SupabaseRestClient | None = None,
    ):
        self._vocab = vocab
        self._config = config
        self._auth = auth_client if auth_client is not None else SupabaseAuthClient(config)
        self._rest = rest_client if rest_client is not None else SupabaseRestClient(config, self._auth)
        self._sync_lock = threading.Lock()
        self._state = threading.Lock()
        self._timer: threading.Timer | None = None
        self._flush_worker: threading.Thread | None = None
        self._running = 0
        self._stopping = False
        self._closed = False

    def _check_open(self):
        if self._closed:
            raise SupabaseSyncError("Supabase 동기화가 종료되었습니다.")

    def _run(self, *, flush_only=False) -> SyncResult:
        pulled = pushed = 0
        with self._state:
            if self._closed or (self._stopping and not flush_only):
                return SyncResult(False, error="Supabase 동기화가 종료되었습니다.")
            self._running += 1
        try:
            with self._sync_lock:
                with self._state:
                    self._check_open()
                    if self._stopping and not flush_only:
                        return SyncResult(False, error="Supabase 동기화가 종료되었습니다.")
                    if flush_only and not self._vocab.get_dirty_rows(limit=1):
                        return SyncResult(True)
                user_id = self._auth.ensure_session()["user_id"]
                with self._state:
                    self._check_open()
                    linked_user = self._vocab.get_sync_meta("last_synced_user_id")
                    linked_url = self._vocab.get_sync_meta("last_synced_url")
                    if (linked_user and linked_user != user_id) or (
                        linked_url and linked_url != self._config.url
                    ):
                        raise SupabaseUserMismatchError()
                    cursor = int(self._vocab.get_sync_meta("last_pulled_revision") or "0")

                remote_rows, next_cursor = self._rest.pull_revisions(cursor, user_id=user_id)
                with self._state:
                    self._check_open()
                    # Persist the binding before applying or uploading rows so a failed push
                    # cannot leave a vocabulary imported from one project unbound.
                    if not linked_user:
                        self._vocab.set_sync_meta("last_synced_user_id", user_id)
                    if not linked_url:
                        self._vocab.set_sync_meta("last_synced_url", self._config.url)
                    stats = self._vocab.apply_remote_rows(remote_rows)
                    pulled = stats["inserted"] + stats["updated"] + stats["merged"]
                    if next_cursor != cursor:
                        self._vocab.set_sync_meta("last_pulled_revision", str(next_cursor))
                    dirty = self._vocab.get_dirty_rows()

                if dirty:
                    def acknowledge(batch, revisions):
                        nonlocal pushed
                        with self._state:
                            self._check_open()
                            self._vocab.mark_rows_synced(batch, pushed_revisions=revisions)
                            pushed += len(batch)

                    self._rest.upsert_words(dirty, user_id, pull_cutoff=next_cursor, on_batch=acknowledge)
                    if pushed != len(dirty):
                        raise SupabaseSyncError("일부 단어를 Supabase에 전송하지 못했습니다.")
                return SyncResult(True, pulled, pushed)
        except SupabaseSyncError as exc:
            return SyncResult(False, pulled, pushed, str(exc))
        except OSError:
            return SyncResult(False, pulled, pushed, "Supabase 서버에 연결할 수 없습니다.")
        except Exception:  # noqa: BLE001
            return SyncResult(False, pulled, pushed, "Supabase 동기화 중 오류가 발생했습니다.")
        finally:
            with self._state:
                self._running -= 1

    def sync_now(self) -> SyncResult:
        return self._run()

    def sync_async(self, on_done: Callable[[SyncResult], None] | None = None) -> bool:
        def work():
            result = self.sync_now()
            if on_done is not None:
                on_done(result)

        with self._state:
            if self._stopping or self._closed:
                return False
            try:
                threading.Thread(target=work, name="supabase-sync", daemon=True).start()
            except RuntimeError:
                return False
            return True

    def schedule_sync(self) -> None:
        def work():
            with self._state:
                if self._timer is not timer:
                    return
                self._timer = None
            self.sync_now()

        with self._state:
            if self._stopping or self._closed:
                return
            if self._timer is not None:
                self._timer.cancel()
            timer = threading.Timer(self._config.debounce_sec, work)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def stop(self, flush: bool = True, timeout_sec: float = 3.0) -> None:
        deadline = time.monotonic() + max(0, timeout_sec)
        with self._state:
            if self._closed:
                return
            if not self._stopping:
                self._stopping = True
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                if flush and timeout_sec > 0:
                    worker = threading.Thread(
                        target=self._run, kwargs={"flush_only": True},
                        name="supabase-flush", daemon=True,
                    )
                    worker.start()
                    self._flush_worker = worker
            worker = self._flush_worker
        if worker is not None:
            worker.join(max(0, deadline - time.monotonic()))
        with self._state:
            # An in-flight HTTP call can finish later. No worker can access the
            # SQLite connection after this point, so the caller can close it.
            self._closed = True

    def is_syncing(self) -> bool:
        with self._state:
            return self._running > 0
