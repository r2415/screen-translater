from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from review.store import Saved, VocabStore
from review.supabase_sync import (
    SupabaseAuthClient,
    SupabaseAuthError,
    SupabaseConfig,
    SupabaseRestClient,
    SupabaseSyncError,
    SupabaseSyncManager,
    validate_supabase_url,
)


def _token(number=1, user_id="user-a"):
    return {
        "access_token": f"access-{number}",
        "refresh_token": f"refresh-{number}",
        "expires_in": 120,
        "user": {"id": user_id},
    }


class _Opener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append(request)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return BytesIO(json.dumps(response).encode() if response is not None else b"")


class TestSupabaseSecurityAuthAndRest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = SupabaseConfig(
            "https://demo.supabase.co", "demo-key", "me@example.com", "demo-password",
            session_path=Path(temp.name) / "session.json",
        )

    def test_validate_supabase_url_and_redirect_blocking(self):
        for url in (
            "https://example.com", "http://localhost:1234", "http://127.0.0.1",
            "http://[::1]:54321",
        ):
            self.assertEqual(validate_supabase_url(f" {url}/ "), url)
        for url in (
            "http://example.com", "file:///path", "https://u:p@example.com",
            "https://example.com?q=1", "https://example.com#frag",
            "https://example.com:99999", "https://example.com:port",
            "http://localhost./", "https://example.com?", "https://example.com#",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_supabase_url(url)

        paths = []
        for status in (302, 307):
            class Handler(BaseHTTPRequestHandler):
                redirect_status = status

                def do_POST(self):
                    self.do_GET()

                def do_GET(self):
                    paths.append(self.path)
                    self.send_response(200 if self.path == "/leaked" else self.redirect_status)
                    self.send_header("Location", "/leaked")
                    self.end_headers()

                def log_message(self, *args):
                    pass

            with HTTPServer(("127.0.0.1", 0), Handler) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    config = SupabaseConfig(
                        f"http://127.0.0.1:{server.server_port}", "key", "email", "password",
                        session_path=self.config.session_path,
                    )
                    with self.assertRaises(SupabaseSyncError):
                        SupabaseAuthClient(config).ensure_session()
                finally:
                    server.shutdown()
                    worker.join()
        self.assertEqual(paths, ["/auth/v1/token?grant_type=password"] * 2)

    def test_auth_password_login_caches_session_and_reuses_until_expiry_margin(self):
        opener = _Opener(_token(), _token(2))
        now = [1000]
        auth = SupabaseAuthClient(self.config, opener, clock=lambda: now[0])
        self.assertEqual(auth.ensure_session()["access_token"], "access-1")
        now[0] = 1060
        restarted = SupabaseAuthClient(self.config, opener, clock=lambda: now[0])
        self.assertEqual(restarted.ensure_session()["access_token"], "access-1")
        self.assertEqual(len(opener.requests), 1)
        now[0] = 1061
        self.assertEqual(restarted.ensure_session()["access_token"], "access-2")
        self.assertEqual(urlsplit(opener.requests[0].full_url).query, "grant_type=password")
        refresh = opener.requests[1]
        self.assertEqual(urlsplit(refresh.full_url).query, "grant_type=refresh_token")
        self.assertEqual(json.loads(refresh.data), {"refresh_token": "refresh-1"})
        saved = json.loads(self.config.session_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["refresh_token"], "refresh-2")
        self.assertNotIn("password", saved)
        self.assertEqual(list(self.config.session_path.parent.iterdir()), [self.config.session_path])

    def test_corrupted_or_mismatched_session_cache_falls_back_to_password_login(self):
        valid = {
            "supabase_url": self.config.url, "email": self.config.email, "user_id": "user-a",
            "access_token": "access", "refresh_token": "refresh", "expires_at": 10000,
        }
        for raw in ("{", json.dumps({**valid, "email": "other@example.com"}),
                    json.dumps({**valid, "supabase_url": "https://other.supabase.co"})):
            with self.subTest(raw=raw):
                self.config.session_path.write_text(raw, encoding="utf-8")
                opener = _Opener(_token())
                auth = SupabaseAuthClient(self.config, opener, clock=lambda: 100)
                self.assertEqual(auth.ensure_session()["user_id"], "user-a")
                self.assertEqual(urlsplit(opener.requests[0].full_url).query, "grant_type=password")

    def test_rest_retries_once_on_401_then_raises_auth_error(self):
        for retry in ([], HTTPError("", 401, "expired", None, None)):
            with self.subTest(retry=retry):
                self.config.session_path.unlink(missing_ok=True)
                auth_opener = _Opener(_token(), _token(2))
                rest_opener = _Opener(HTTPError("", 401, "expired", None, None), retry)
                auth = SupabaseAuthClient(self.config, auth_opener)
                rest = SupabaseRestClient(self.config, auth, rest_opener)
                if isinstance(retry, HTTPError):
                    with self.assertRaises(SupabaseAuthError):
                        rest.pull_since(None)
                else:
                    self.assertEqual(rest.pull_since(None), ([], None))
                self.assertEqual(
                    [req.get_header("Authorization") for req in rest_opener.requests],
                    ["Bearer access-1", "Bearer access-2"],
                )

    def test_rest_pull_since_paginates_and_upsert_batches_with_utc_conversion(self):
        stamp = "2026-12-20T09:00:00.123456+00:00"
        remote = [{"server_updated_at": stamp, "id": str(i)} for i in range(3)]
        opener = _Opener(remote[:1], remote[1:], [], None, None)
        rest = SupabaseRestClient(self.config, SupabaseAuthClient(self.config, _Opener(_token())), opener)
        self.assertEqual(rest.pull_since(stamp, page_size=2), (remote, stamp))
        queries = [parse_qs(urlsplit(req.full_url).query) for req in opener.requests]
        self.assertEqual(queries[0]["server_updated_at"], [f"gte.{stamp}"])
        self.assertEqual(queries[0]["order"], ["server_updated_at.asc,id.asc"])
        self.assertIn(f"id.gt.{remote[0]['id']}", queries[1]["or"][0])

        rows = [
            {"lemma": str(i), "first_seen": "2026-12-20T09:00:00+09:00",
             "last_seen": "2026-12-20T10:00:00+09:00", "dirty": 1, "id": i,
             "starred": 1, "manual_edited": 0, "srs_due": ""}
            for i in range(3)
        ]
        self.assertEqual(rest.upsert_words(rows, "user-a", batch_size=2), 3)
        batches = []
        for req in opener.requests[3:]:
            self.assertEqual(parse_qs(urlsplit(req.full_url).query)["on_conflict"], ["user_id,lemma"])
            self.assertEqual(req.get_header("Prefer"), "resolution=merge-duplicates,return=minimal")
            batches.append(json.loads(req.data))
        self.assertEqual([len(batch) for batch in batches], [2, 1])
        for row in batches[0] + batches[1]:
            self.assertEqual(row["user_id"], "user-a")
            self.assertIs(row["starred"], True)
            self.assertIs(row["manual_edited"], False)
            self.assertEqual(row["first_seen"], "2026-12-20T00:00:00.000Z")
            self.assertEqual(row["last_seen"], "2026-12-20T01:00:00.000Z")
            self.assertIsNone(row["srs_due"])
            self.assertNotIn("dirty", row)
            self.assertNotIn("id", row)


class TestSupabaseSyncManager(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = VocabStore(Path(temp.name) / "words.db")
        self.addCleanup(self.store.close)
        self.config = SupabaseConfig(
            "https://demo.supabase.co", "demo-key", "me@example.com", "demo-password",
            debounce_sec=0.04, session_path=Path(temp.name) / "session.json",
        )
        self.auth = Mock()
        self.auth.ensure_session.return_value = {"user_id": "user-a"}
        self.rest = Mock()
        self.rest.pull_since.return_value = ([], None)
        self.rest.upsert_words.side_effect = lambda rows, user_id: len(rows)
        self.manager = self.make_manager()

    def make_manager(self, config=None, auth=None, rest=None):
        manager = SupabaseSyncManager(
            self.store, config or self.config, auth or self.auth, rest or self.rest,
        )
        self.addCleanup(manager.stop, flush=False)
        return manager

    def test_full_pull_merge_push_cycle_and_watermark_safety(self):
        self.store.save(Saved(lemma="水", surface="水"))
        stamp = "2026-12-20T09:00:00.001234+00:00"
        self.rest.pull_since.return_value = ([{"lemma": "鳥", "server_updated_at": stamp}], stamp)
        result = self.manager.sync_now()
        self.assertTrue(result.ok, result.error)
        self.assertEqual((result.pulled, result.pushed), (1, 1))
        self.assertIsNotNone(self.store.get_by_lemma("鳥"))
        self.assertEqual(self.store.get_dirty_rows(), [])
        self.assertEqual(self.store.get_sync_meta("last_pulled_at"), stamp)
        self.assertEqual(self.store.get_sync_meta("last_synced_user_id"), "user-a")
        self.assertEqual(self.rest.method_calls[0][0], "pull_since")
        self.assertEqual(self.rest.method_calls[1][0], "upsert_words")

    def test_same_timestamp_cursor_and_local_utc_roundtrip(self):
        local = "2026-12-20T10:20:31"
        with patch("review.store._now", return_value=local):
            self.store.save(Saved(lemma="水", surface="水"))
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        stamp = "2026-12-20T09:00:00.001234+00:00"
        self.store.set_sync_meta("last_pulled_at", stamp)
        remote = [
            {"lemma": lemma, "id": str(i), "server_updated_at": stamp}
            for i, lemma in enumerate(("鳥", "犬"))
        ]
        opener = _Opener(remote[:1], remote[1:], [], None)
        manager = self.make_manager(auth=auth, rest=SupabaseRestClient(self.config, auth, opener))
        self.assertTrue(manager.sync_now().ok)
        self.assertEqual(self.store.count(), 3)
        sent = json.loads(opener.requests[-1].data)[0]
        self.store.apply_remote_rows([{**sent, "lemma": "川"}])
        row = self.store.get_by_lemma("川")
        self.assertEqual((row["first_seen"], row["last_seen"]), (local, local))

    def test_user_id_mismatch_blocks_sync_without_touching_remote(self):
        self.store.set_sync_meta("last_synced_user_id", "user-b")
        result = self.manager.sync_now()
        self.assertFalse(result.ok)
        self.assertIn("계정", result.error)
        self.assertEqual(self.rest.mock_calls, [])

    def test_push_preserves_dirty_when_row_edited_mid_flight(self):
        stamp = "2026-12-20T09:00:00.123Z"
        with patch("review.store._now_utc", return_value=stamp):
            for lemma in ("水", "鳥", "犬"):
                self.store.save(Saved(lemma=lemma, surface=lemma))

            def edit_during_push(rows, user_id):
                self.store.delete(self.store.get_by_lemma("水")["id"])
                self.store.save(Saved(lemma="鳥", surface="鳥", context="추가 예문"))
                return len(rows)

            self.rest.upsert_words.side_effect = edit_during_push
            self.assertTrue(self.manager.sync_now().ok)
        remaining = {row["lemma"]: row for row in self.store.get_dirty_rows()}
        self.assertEqual(set(remaining), {"水", "鳥"})
        self.assertEqual(remaining["水"]["deleted_at"], stamp)
        self.assertEqual(remaining["鳥"]["context"], "추가 예문")

    def test_debounce_coalesces_burst_and_stop_flushes(self):
        self.store.set_change_listener(self.manager.schedule_sync)
        pushed = threading.Event()

        def push(rows, user_id):
            pushed.set()
            return len(rows)

        self.rest.upsert_words.side_effect = push
        for i in range(5):
            self.store.save(Saved(lemma=str(i), surface=str(i)))
        self.assertTrue(pushed.wait(2))
        self.assertEqual(self.rest.upsert_words.call_count, 1)
        self.assertEqual(len(self.rest.upsert_words.call_args.args[0]), 5)
        self.store.save(Saved(lemma="next", surface="next"))
        self.manager.stop(flush=True)
        self.assertEqual(self.rest.upsert_words.call_count, 2)
        self.assertEqual(self.store.get_dirty_rows(), [])

    def test_network_failure_preserves_dirty_and_stop_respects_timeout(self):
        self.store.save(Saved(lemma="水", surface="水"))
        self.rest.upsert_words.side_effect = URLError("private credentials")
        result = self.manager.sync_now()
        self.assertFalse(result.ok)
        self.assertNotIn("private", result.error)
        self.assertEqual(len(self.store.get_dirty_rows()), 1)

        release = threading.Event()
        started = threading.Event()

        def blocked(cursor, **kwargs):
            started.set()
            release.wait(3)
            return [{"lemma": "鳥"}], None

        self.rest.pull_since.side_effect = blocked
        self.assertTrue(self.manager.sync_async())
        try:
            self.assertTrue(started.wait(1))
            before = time.monotonic()
            self.manager.stop(flush=True, timeout_sec=0.2)
            self.assertLess(time.monotonic() - before, 1)
        finally:
            release.set()
        self.assertEqual(self.store.count(), 1)
        self.assertEqual(len(self.store.get_dirty_rows()), 1)

    def test_sync_async_calls_both_callbacks_while_requests_are_serialized(self):
        entered, release, done = (threading.Event() for _ in range(3))
        results = []

        def pull(cursor, **kwargs):
            entered.set()
            release.wait(3)
            return [], cursor

        def finished(result):
            results.append(result)
            if len(results) == 2:
                done.set()

        self.rest.pull_since.side_effect = pull
        try:
            self.assertTrue(self.manager.sync_async(finished))
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.manager.is_syncing())
            self.assertTrue(self.manager.sync_async(finished))
            self.assertEqual(self.rest.pull_since.call_count, 1)
        finally:
            release.set()
        self.assertTrue(done.wait(2))
        self.assertTrue(all(result.ok for result in results))

    def test_existing_project_binding_blocks_push_to_a_different_project(self):
        self.assertTrue(self.manager.sync_now().ok)
        self.rest.reset_mock()
        other = self.make_manager(config=replace(self.config, url="https://other.supabase.co"))
        self.assertFalse(other.sync_now().ok)
        self.assertEqual(self.rest.mock_calls, [])
