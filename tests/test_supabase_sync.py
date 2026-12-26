from __future__ import annotations

import json
import sqlite3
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
             "starred": 1, "srs_due": ""}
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
        self.rest.pull_revisions.return_value = ([], 0)
        self.rest.upsert_words.side_effect = self.acknowledge_batch
        self.manager = self.make_manager()

    @staticmethod
    def acknowledge_batch(rows, user_id, *, pull_cutoff, on_batch):
        on_batch(rows, {row["lemma"]: pull_cutoff + i for i, row in enumerate(rows, 1)})
        return len(rows)

    def make_manager(self, config=None, auth=None, rest=None):
        manager = SupabaseSyncManager(
            self.store, config or self.config, auth or self.auth, rest or self.rest,
        )
        self.addCleanup(manager.stop, flush=False)
        return manager

    def test_upsert_normalizes_null_legacy_columns(self):
        legacy_path = self.config.session_path.with_name("legacy.db")
        db = sqlite3.connect(legacy_path)
        try:
            db.executescript("""
                CREATE TABLE saved_words (
                    id INTEGER PRIMARY KEY, lemma TEXT UNIQUE, surface TEXT, reading TEXT,
                    pos TEXT, gloss TEXT, explanation TEXT, context TEXT, seen_count INTEGER,
                    first_seen TEXT, last_seen TEXT, starred INTEGER, srs_interval INTEGER,
                    srs_ease REAL, srs_reps INTEGER, srs_lapses INTEGER, jlpt TEXT
                );
                INSERT INTO saved_words(lemma) VALUES ('鳥');
                PRAGMA user_version = 2;
            """)
        finally:
            db.close()
        legacy = VocabStore(legacy_path)
        self.addCleanup(legacy.close)
        self.store.save(Saved(lemma="水", surface="水"))
        rows = [*legacy.get_dirty_rows(), *self.store.get_dirty_rows()]
        opener = _Opener(None)
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        SupabaseRestClient(self.config, auth, opener).upsert_words(rows, "user-a")
        payload = json.loads(opener.requests[0].data)
        old, current = payload
        for col in ("surface", "reading", "pos", "gloss", "kanji", "context", "context_translation", "jlpt"):
            self.assertEqual(old[col], "")
        for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
            self.assertNotIn(dropped, old)
        for col in ("first_seen", "last_seen"):
            self.assertEqual(old[col], old["updated_at"])
        self.assertEqual(old["seen_count"], 1)
        self.assertEqual(old["srs_ease"], 2.5)
        self.assertEqual(old["srs_interval"], 0)
        self.assertEqual(old["srs_reps"], 0)
        self.assertEqual(old["srs_lapses"], 0)
        self.assertIsNone(old["srs_due"])
        self.assertIsNone(old["deleted_at"])
        self.assertEqual(current["surface"], "水")

    def test_full_pull_merge_push_cycle_and_watermark_safety(self):
        self.store.save(Saved(lemma="水", surface="水"))
        stamp = "2026-12-20T09:00:00.001234+00:00"
        self.rest.pull_revisions.return_value = (
            [{"lemma": "鳥", "server_updated_at": stamp, "server_revision": 17}], 17,
        )
        result = self.manager.sync_now()
        self.assertTrue(result.ok, result.error)
        self.assertEqual((result.pulled, result.pushed), (1, 1))
        self.assertIsNotNone(self.store.get_by_lemma("鳥"))
        self.assertEqual(self.store.get_dirty_rows(), [])
        self.assertEqual(self.store.get_sync_meta("last_pulled_revision"), "17")
        self.assertEqual(self.store.get_sync_meta("last_synced_user_id"), "user-a")
        self.assertEqual(self.rest.method_calls[0][0], "pull_revisions")
        self.assertEqual(self.rest.method_calls[1][0], "upsert_words")

    def test_local_edit_does_not_merge_its_own_previous_push_after_reopen(self):
        self.store.save(Saved(
            lemma="食べる", surface="食べる", reading="たべる", jlpt="N5", context="古い例文",
        ))
        db_path = self.config.session_path.with_name("words.db")
        # Revision 1 belongs to another device and arrives between Pull and Push.
        remote_word = {"lemma": "鳥", "server_revision": 1}
        server = Mock()

        def open_request(request, *, timeout):
            query = parse_qs(urlsplit(request.full_url).query)
            if request.get_method() == "GET":
                after = int(query["server_revision"][0].removeprefix("gt."))
                return BytesIO(json.dumps([row for row in remote if row["server_revision"] > after]).encode())
            uploaded, = json.loads(request.data)
            revision = len(uploads) + 2
            uploads.append(uploaded)
            remote[:] = [remote_word, {**uploaded, "server_revision": revision}]
            return BytesIO(json.dumps([{"lemma": uploaded["lemma"], "server_revision": revision}]).encode())

        remote, uploads = [], []
        server.open.side_effect = open_request
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        rest = SupabaseRestClient(self.config, auth, server)
        manager = self.make_manager(auth=auth, rest=rest)
        self.assertTrue(manager.sync_now().ok)
        self.assertIsNone(self.store.get_sync_meta("last_pulled_revision"))
        manager.stop(flush=False)
        reopened = VocabStore(db_path)
        try:
            row_id = reopened.get_by_lemma("食べる")["id"]
            reopened.update_word(row_id, reading="", jlpt="", context="新しい例文")
            restarted = SupabaseSyncManager(reopened, self.config, auth, rest)
            try:
                result = restarted.sync_now()
                self.assertTrue(result.ok, result.error)
                row = reopened.get_by_lemma("食べる")
                self.assertEqual((row["reading"], row["jlpt"], row["context"]), ("", "", "新しい例文"))
                self.assertIsNotNone(reopened.get_by_lemma("鳥"))
                self.assertEqual(reopened.get_sync_meta("last_pulled_revision"), "2")
                self.assertEqual(uploads[-1]["context"], "新しい例文")
                self.assertEqual(
                    server.open.call_args.args[0].get_header("Prefer"),
                    "resolution=merge-duplicates,return=representation",
                )
                remote[-1].update(server_revision=4, srs_reps=5)
                self.assertTrue(restarted.sync_now().ok)
                self.assertEqual(reopened.get_by_lemma("食べる")["srs_reps"], 5)
                self.assertEqual(len(uploads), 2)
            finally:
                restarted.stop(flush=False)
        finally:
            reopened.close()

    def test_confirmed_first_batch_survives_failed_second_batch(self):
        for i in range(101):
            self.store.save(Saved(lemma=str(i), surface=str(i)))
        dirty = self.store.get_dirty_rows()
        acknowledgments = [
            {"lemma": row["lemma"], "server_revision": i}
            for i, row in enumerate(dirty[:100], 1)
        ]
        server = _Opener([], acknowledgments, HTTPError("", 409, "conflict", None, None))
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        manager = self.make_manager(auth=auth, rest=SupabaseRestClient(self.config, auth, server))

        result = manager.sync_now()
        self.assertFalse(result.ok)
        self.assertEqual(result.pushed, 100)
        self.assertEqual(
            [row["lemma"] for row in self.store.get_dirty_rows()], [dirty[-1]["lemma"]],
        )
        self.assertEqual(self.store.get_by_lemma(dirty[0]["lemma"])["last_pushed_revision"], 1)
        self.assertIsNone(self.store.get_sync_meta("last_pulled_revision"))

    def test_remote_edit_between_pull_and_push_keeps_local_dirty_until_reconciled(self):
        self.store.save(Saved(lemma="水", surface="水", context="로컬 예문"))
        stamp = "2027-01-01T09:00:00+00:00"
        server_row = {
            "id": "1", "lemma": "水", "updated_at": stamp, "server_updated_at": stamp,
            "srs_reps": 0, "server_revision": 1,
        }
        server = Mock()
        first_push = True

        def open_request(request, *, timeout):
            nonlocal first_push
            query = parse_qs(urlsplit(request.full_url).query)
            if request.get_method() == "GET":
                revision = int(query["server_revision"][0].removeprefix("gt."))
                page = [server_row] if server_row["server_revision"] > revision else []
                return BytesIO(json.dumps(page).encode())

            if first_push:
                first_push = False
                newer = "2027-01-01T09:00:01+00:00"
                server_row.update(
                    srs_reps=5, srs_updated_at=newer, updated_at=newer, server_revision=2,
                )
            cutoff = request.get_header("X-screen-translater-pull-cutoff")
            if cutoff is not None and int(cutoff) < server_row["server_revision"]:
                raise HTTPError("", 409, "conflict", None, None)
            server_row.update(json.loads(request.data)[0])
            server_row["server_revision"] += 1
            return BytesIO(json.dumps([{"lemma": "水", "server_revision": server_row["server_revision"]}]).encode())

        server.open.side_effect = open_request
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        manager = self.make_manager(auth=auth, rest=SupabaseRestClient(self.config, auth, server))
        self.assertFalse(manager.sync_now().ok)
        self.assertEqual(server_row["srs_reps"], 5)
        self.assertEqual(len(self.store.get_dirty_rows()), 1)
        self.assertTrue(manager.sync_now().ok)
        self.assertEqual(server_row["srs_reps"], 5)
        self.assertEqual(server_row["context"], "로컬 예문")
        self.assertEqual(self.store.get_dirty_rows(), [])

    def test_revision_cursor_pulls_later_commit_with_older_timestamp(self):
        newer_time = "2027-01-01T09:00:01+00:00"
        older_time = "2027-01-01T09:00:00+00:00"
        committed = [
            {"id": "2", "lemma": "鳥", "server_updated_at": newer_time, "server_revision": 41},
        ]
        self.store.set_sync_meta("last_pulled_at", newer_time)
        server = Mock()

        def open_request(request, *, timeout):
            query = parse_qs(urlsplit(request.full_url).query)
            if "server_revision" in query:
                revision = int(query["server_revision"][0].removeprefix("gt."))
                page = [row for row in committed if row["server_revision"] > revision][:1]
            else:
                stamp = query.get("server_updated_at", ["gte."])[0].removeprefix("gte.")
                page = [row for row in committed if row["server_updated_at"] >= stamp]
                if "or" in query:
                    page = []
            return BytesIO(json.dumps(page).encode())

        server.open.side_effect = open_request
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        manager = self.make_manager(auth=auth, rest=SupabaseRestClient(self.config, auth, server))
        self.assertTrue(manager.sync_now().ok)
        self.assertEqual(self.store.get_saved_lemmas(), {"鳥"})
        committed.append(
            {"id": "1", "lemma": "猫", "server_updated_at": older_time, "server_revision": 42},
        )
        self.assertTrue(manager.sync_now().ok)
        self.assertEqual(self.store.get_saved_lemmas(), {"鳥", "猫"})
        self.assertEqual(self.store.get_sync_meta("last_pulled_revision"), "42")

    def test_explicit_word_edit_survives_another_devices_star_and_review(self):
        server_row = {}

        def open_request(request, *, timeout):
            if request.get_method() == "GET":
                query = parse_qs(urlsplit(request.full_url).query)
                cursor = int(query["server_revision"][0].removeprefix("gt."))
                page = [server_row] if server_row.get("server_revision", 0) > cursor else []
                return BytesIO(json.dumps(page).encode())
            payload, = json.loads(request.data)
            revision = server_row.get("server_revision", 0) + 1
            server_row.update(payload, server_revision=revision)
            return BytesIO(json.dumps([{"lemma": payload["lemma"], "server_revision": revision}]).encode())

        server = Mock()
        server.open.side_effect = open_request
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        rest = SupabaseRestClient(self.config, auth, server)
        device_b = self.make_manager(auth=auth, rest=rest)
        store_a = VocabStore(":memory:")
        device_a = SupabaseSyncManager(store_a, self.config, auth, rest)
        try:
            store_a.save(Saved(lemma="鳥", surface="鳥"))
            id_a = store_a.get_by_lemma("鳥")["id"]
            with patch("review.store._now_utc", return_value="2026-12-20T09:00:01Z"):
                store_a.update_word(
                    id_a,
                    gloss="새(조류)",
                    kanji="鳥  새 조",
                    context="鳥が鳴く。",
                    context_translation="새가 운다.",
                    jlpt="N5",
                )
            self.assertTrue(device_a.sync_now().ok)
            self.assertTrue(device_b.sync_now().ok)
            id_b = self.store.get_by_lemma("鳥")["id"]

            with patch("review.store._now_utc", return_value="2026-12-20T09:00:02Z"):
                self.store.set_star(id_b, True)
                self.store.update_srs(id_b, "2027-01-01", 3, 2.5, 2, 0)
                self.assertFalse(
                    self.store.save(
                        Saved(
                            lemma="鳥",
                            surface="鳥",
                            reading="다른읽기",
                            gloss="덮어쓰기",
                            context="다른 예문",
                            context_translation="다른 번역",
                        )
                    )
                )
            self.assertTrue(device_b.sync_now().ok)
            self.assertTrue(device_a.sync_now().ok)
            for row in (server_row, store_a.get_by_lemma("鳥"), self.store.get_by_lemma("鳥")):
                self.assertEqual(row["gloss"], "새(조류)")
                self.assertEqual(row["kanji"], "鳥  새 조")
                self.assertEqual(row["context"], "鳥が鳴く。")
                self.assertEqual(row["context_translation"], "새가 운다.")
                self.assertEqual(row["jlpt"], "N5")
                self.assertEqual(row["starred"], 1)
                self.assertEqual(row["srs_reps"], 2)
            for removed_col in ("explanation", "manual_edited", "refine_policy_updated_at"):
                self.assertNotIn(removed_col, server_row)
        finally:
            device_a.stop(flush=False)
            store_a.close()

    def test_manager_requires_new_server_schema_before_push(self):
        self.store.save(Saved(lemma="水", surface="水"))
        server = _Opener(HTTPError("", 400, "unknown column kanji", None, None))
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        manager = self.make_manager(auth=auth, rest=SupabaseRestClient(self.config, auth, server))
        result = manager.sync_now()
        self.assertFalse(result.ok)
        self.assertIn("supabase/schema.sql", result.error)
        self.assertEqual([request.get_method() for request in server.requests], ["GET"])
        query = parse_qs(urlsplit(server.requests[0].full_url).query)
        select_cols = query["select"][0].split(",")
        self.assertIn("server_revision", select_cols)
        self.assertIn("kanji", select_cols)
        self.assertIn("context_translation", select_cols)
        for removed_col in ("explanation", "manual_edited", "refine_policy_updated_at"):
            self.assertNotIn(removed_col, select_cols)
        self.assertEqual(len(self.store.get_dirty_rows()), 1)

    def test_same_timestamp_cursor_and_local_utc_roundtrip(self):
        local = "2026-12-20T10:20:31"
        with patch("review.store._now", return_value=local):
            self.store.save(Saved(lemma="水", surface="水"))
        auth = SupabaseAuthClient(self.config, _Opener(_token()))
        stamp = "2026-12-20T09:00:00.001234+00:00"
        self.store.set_sync_meta("last_pulled_at", stamp)
        remote = [
            {"lemma": lemma, "id": str(i), "server_updated_at": stamp, "server_revision": i}
            for i, lemma in enumerate(("鳥", "犬"), start=1)
        ]
        opener = _Opener(remote[:1], remote[1:], [], [{"lemma": "水", "server_revision": 3}])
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

            def edit_during_push(rows, user_id, **kwargs):
                self.store.delete(self.store.get_by_lemma("水")["id"])
                self.store.update_word(
                    self.store.get_by_lemma("鳥")["id"],
                    context="수정 예문",
                    context_translation="수정 번역",
                )
                return self.acknowledge_batch(rows, user_id, **kwargs)

            self.rest.upsert_words.side_effect = edit_during_push
            self.assertTrue(self.manager.sync_now().ok)
        remaining = {row["lemma"]: row for row in self.store.get_dirty_rows()}
        self.assertEqual(set(remaining), {"水", "鳥"})
        self.assertEqual(remaining["水"]["deleted_at"], stamp)
        self.assertEqual(remaining["鳥"]["context"], "수정 예문")
        self.assertEqual(remaining["鳥"]["context_translation"], "수정 번역")
        self.assertIsNotNone(remaining["鳥"]["last_pushed_revision"])

    def test_debounce_coalesces_burst_and_stop_flushes(self):
        self.store.set_change_listener(self.manager.schedule_sync)
        pushed = threading.Event()

        def push(rows, user_id, **kwargs):
            pushed.set()
            return self.acknowledge_batch(rows, user_id, **kwargs)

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

        self.rest.pull_revisions.side_effect = blocked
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

        self.rest.pull_revisions.side_effect = pull
        try:
            self.assertTrue(self.manager.sync_async(finished))
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.manager.is_syncing())
            self.assertTrue(self.manager.sync_async(finished))
            self.assertEqual(self.rest.pull_revisions.call_count, 1)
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
