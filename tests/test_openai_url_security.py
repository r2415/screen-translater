"""OpenAI API URL 검증 및 HTTP 리다이렉트 차단 보안 회귀 테스트."""

from __future__ import annotations

import http.server
import json
import threading
import unittest
import urllib.error
import urllib.request
from typing import Self
from unittest.mock import patch

from PIL import Image

import llm.backend as llm_backend
from llm.backend import (
    OpenAIExplainer,
    post_openai_chat,
    validate_openai_base_url,
)
from ocr.vision import OpenAIVisionOcr


class _LocalTestServer:
    """루프백 HTTP 테스트 서버 컨텍스트 매니저 (환경 프록시 우회)."""

    def __init__(self, handler_cls):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._opener_patch = patch.object(
            llm_backend,
            "_OPENAI_URL_OPENER",
            urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                llm_backend._NoRedirectHandler,
            ),
        )

    def __enter__(self) -> Self:
        self._opener_patch.start()
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5.0)
        self._opener_patch.stop()


class TestOpenAIUrlSecurity(unittest.TestCase):
    def test_validate_allows_https_and_loopback_http(self):
        cases = [
            ("https://api.openai.com/v1", "https://api.openai.com/v1"),
            ("  https://api.groq.com/openai/v1/  ", "https://api.groq.com/openai/v1"),
            ("http://localhost:11434/v1", "http://localhost:11434/v1"),
            ("http://LOCALHOST:11434/v1/", "http://LOCALHOST:11434/v1"),
            ("http://sub.localhost:11434/v1", "http://sub.localhost:11434/v1"),
            ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
            ("http://127.0.1.1:8000/v1", "http://127.0.1.1:8000/v1"),
            ("http://[::1]:11434/v1", "http://[::1]:11434/v1"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(validate_openai_base_url(raw), expected)

    def test_validate_rejects_remote_http_and_invalid_urls(self):
        invalid_urls = [
            "http://api.openai.com/v1",
            "http://example.com/v1",
            "http://192.168.1.10:11434/v1",
            "http://0.0.0.0:11434/v1",
            "file:///etc/passwd",
            "ftp://example.com/v1",
            "",
            "api.openai.com/v1",
            "https://user:pass@api.openai.com/v1",
            "https://api.openai.com/v1?x=1",
            "https://api.openai.com/v1#frag",
            "https://api.openai.com:99999/v1",
        ]
        for raw in invalid_urls:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_openai_base_url(raw)

    def test_constructors_fail_fast_on_remote_http_and_accept_loopback(self):
        with self.assertRaises(ValueError):
            OpenAIExplainer(api_key="k", base_url="")
        with self.assertRaises(ValueError):
            OpenAIVisionOcr(api_key="k", base_url="")
        with self.assertRaises(ValueError):
            OpenAIExplainer(api_key="k", base_url="http://example.com/v1")
        with self.assertRaises(ValueError):
            OpenAIVisionOcr(api_key="k", base_url="http://example.com/v1")

        exp = OpenAIExplainer(api_key="k", base_url="http://127.0.0.1:11434/v1")
        ocr = OpenAIVisionOcr(api_key="k", base_url="http://127.0.0.1:11434/v1")
        self.assertEqual(exp._base_url, "http://127.0.0.1:11434/v1")
        self.assertEqual(ocr._base_url, "http://127.0.0.1:11434/v1")

    def test_call_time_defense_in_depth(self):
        with self.assertRaises(ValueError):
            post_openai_chat("http://example.com/v1", "k", {"model": "m"}, 1.0)

        explainer = OpenAIExplainer(api_key="k", base_url="http://127.0.0.1:11434/v1")
        explainer._base_url = "http://example.com/v1"
        img = Image.new("RGB", (32, 32), "white")
        with (
            patch.object(
                explainer,
                "analyze_image",
                side_effect=AssertionError("must not fallback"),
            ),
            self.assertRaises(ValueError),
        ):
            explainer.analyze_image_stream(img, on_partial=lambda s, t: None)

    def test_redirects_are_blocked_for_post_and_stream(self):
        for status_code in (302, 307):
            with self.subTest(status_code=status_code):
                seen_paths: list[str] = []

                def _make_handler(code: int, paths: list[str]):
                    class RedirectHandler(http.server.BaseHTTPRequestHandler):
                        def do_POST(self):
                            content_len = int(self.headers.get("Content-Length", "0"))
                            if content_len:
                                self.rfile.read(content_len)
                            paths.append(self.path)
                            if self.path == "/v1/chat/completions":
                                self.send_response(code)
                                self.send_header("Location", "/leaked")
                                self.send_header("Content-Length", "0")
                                self.end_headers()
                                return
                            self.send_response(200)
                            self.end_headers()

                        def log_message(self, format, *args):
                            return

                    return RedirectHandler

                with _LocalTestServer(_make_handler(status_code, seen_paths)) as srv:
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        post_openai_chat(srv.base_url, "secret-key", {"model": "m"}, 3.0)
                    self.assertEqual(ctx.exception.code, status_code)
                    ctx.exception.close()
                    self.assertEqual(seen_paths, ["/v1/chat/completions"])

                    seen_paths.clear()
                    explainer = OpenAIExplainer(api_key="secret-key", base_url=srv.base_url)
                    img = Image.new("RGB", (32, 32), "white")
                    with (
                        patch.object(
                            explainer,
                            "analyze_image",
                            side_effect=AssertionError(
                                "stream redirect must not retry analyze_image"
                            ),
                        ),
                        self.assertRaises(urllib.error.HTTPError) as s_ctx,
                    ):
                        explainer.analyze_image_stream(img, on_partial=lambda s, t: None)
                    self.assertEqual(s_ctx.exception.code, status_code)
                    s_ctx.exception.close()
                    self.assertEqual(seen_paths, ["/v1/chat/completions"])

    def test_loopback_http_200_json_and_sse_succeed(self):
        class OkHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                content_len = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(content_len).decode("utf-8"))
                if body.get("stream"):
                    scene = json.dumps(
                        {"sentence": "猫がいる", "translation": "고양이가 있다", "words": []},
                        ensure_ascii=False,
                    )
                    chunk = json.dumps(
                        {"choices": [{"delta": {"content": scene}, "finish_reason": "stop"}]},
                        ensure_ascii=False,
                    )
                    payload = f"data: {chunk}\n\ndata: [DONE]\n\n".encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                resp = json.dumps(
                    {
                        "choices": [
                            {"message": {"content": "안녕하세요"}, "finish_reason": "stop"}
                        ]
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, format, *args):
                return

        with _LocalTestServer(OkHandler) as srv:
            reply = post_openai_chat(srv.base_url, "local-key", {"model": "m"}, 3.0)
            self.assertEqual(reply, "안녕하세요")

            partials: list[tuple[str, str]] = []
            explainer = OpenAIExplainer(api_key="local-key", base_url=srv.base_url)
            img = Image.new("RGB", (32, 32), "white")
            scene = explainer.analyze_image_stream(
                img, on_partial=lambda s, t: partials.append((s, t))
            )
            self.assertEqual(scene.sentence, "猫がいる")
            self.assertEqual(scene.translation, "고양이가 있다")
            self.assertTrue(partials)
