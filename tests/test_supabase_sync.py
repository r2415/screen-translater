from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from review.supabase_sync import (
    SupabaseAuthClient,
    SupabaseAuthError,
    SupabaseConfig,
    SupabaseRestClient,
    SupabaseSyncError,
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
