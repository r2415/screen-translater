"""Session 3, 4 & 5 regression tests: GPT-only capture pipeline, local OCR removal, logs, UI hints, refinement, packaging, and docs."""

from __future__ import annotations

import ast
import http.client
import io
import json
import os
import re
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

try:
    import pynput  # noqa: F401
except ImportError:
    sys.modules.setdefault("pynput", MagicMock())
    sys.modules.setdefault("pynput.keyboard", MagicMock())

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

import main
import ocr as ocr_pkg
from llm import backend
from llm.backend import OpenAIExplainer, SceneAnalysis
from morph.tokenizer import Morpheme
from ocr.vision import OpenAIVisionOcr
from review.store import Saved, VocabStore
from review.view import ReviewWindow
from ui.overlay import Overlay

OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"


def _http_error(code: int, msg: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(OPENAI_CHAT_URL, code, msg, {}, None)


def _completion(content: str, finish_reason: str = "stop") -> io.BytesIO:
    envelope = {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}
    return io.BytesIO(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))


class _PartialThenIncompleteStream:
    """SSE 응답 중 부분 JSON 1청크를 보낸 뒤 IncompleteRead를 발생시키는 테스트 응답."""

    def __init__(self, first_line: bytes):
        self._first_line = first_line
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.closed = True
        return False

    def __iter__(self):
        yield self._first_line
        raise http.client.IncompleteRead(b"")


class TestAnalyzeCaptureShortCircuit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = getattr(QApplication, "instance", lambda: None)() or QApplication([])

    def setUp(self) -> None:
        self.image = Image.new("RGB", (32, 32), "white")

    def test_oneshot_infra_errors_abort_without_calling_ocr_or_analyze_text(self) -> None:
        errors = (
            _http_error(401, "Unauthorized"),
            _http_error(403, "Forbidden"),
            _http_error(429, "Too Many Requests"),
            TimeoutError("timed out"),
            urllib.error.URLError("dns failed"),
            ConnectionError("connection reset"),
            _http_error(500, "Internal Server Error"),
            _http_error(502, "Bad Gateway"),
            _http_error(503, "Service Unavailable"),
            _http_error(504, "Gateway Timeout"),
            http.client.IncompleteRead(b"partial"),
        )
        for streaming in (True, False):
            for err in errors:
                with self.subTest(streaming=streaming, err=repr(err)):
                    explainer = OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
                    vision_ocr = OpenAIVisionOcr(api_key="sk-test", model="gpt-6-luna")
                    on_partial = MagicMock() if streaming else None
                    with (
                        patch.object(backend, "_OPENAI_URL_OPENER") as opener,
                        patch.object(
                            vision_ocr, "ocr", wraps=vision_ocr.ocr
                        ) as ocr_spy,
                        patch.object(
                            explainer, "analyze_text", wraps=explainer.analyze_text
                        ) as text_spy,
                    ):
                        opener.open.side_effect = err
                        res = main._analyze_capture(
                            self.image,
                            vision_ocr,
                            explainer,
                            one_shot=True,
                            on_partial=on_partial,
                        )
                        self.assertEqual(res, ("", [], ""))
                        self.assertEqual(opener.open.call_count, 1)
                        self.assertEqual(ocr_spy.call_count, 0)
                        self.assertEqual(text_spy.call_count, 0)

    def test_cancelled_oneshot_error_returns_empty_silently_without_ocr(self) -> None:
        for err in (TimeoutError("timed out"), ValueError("bad schema")):
            with self.subTest(err=repr(err)):
                cancelled = {"v": False}
                ocr = MagicMock()
                explainer = MagicMock(spec=OpenAIExplainer)

                def _fail(*_args, err=err, cancelled=cancelled, **_kwargs):
                    cancelled["v"] = True
                    raise err

                explainer.analyze_image_stream.side_effect = _fail
                stderr_buf = io.StringIO()
                with patch("sys.stderr", stderr_buf):
                    res = main._analyze_capture(
                        self.image,
                        ocr,
                        explainer,
                        one_shot=True,
                        on_partial=MagicMock(),
                        is_cancelled=lambda cancelled=cancelled: cancelled["v"],
                    )
                self.assertEqual(res, ("", [], ""))
                ocr.ocr.assert_not_called()
                self.assertEqual(stderr_buf.getvalue(), "")

    def test_legitimate_fallback_paths_still_call_ocr(self) -> None:
        # (a) one_shot=False
        ocr_a = MagicMock()
        ocr_a.ocr.return_value = "猫がいる"
        expl_a = MagicMock(spec=OpenAIExplainer)
        with patch("main.tokenize", return_value=["tok"]) as tok_mock:
            res_a = main._analyze_capture(
                self.image, ocr_a, expl_a, one_shot=False, on_partial=MagicMock()
            )
        self.assertEqual(res_a, ("猫がいる", ["tok"], ""))
        expl_a.analyze_image_stream.assert_not_called()
        expl_a.analyze_text.assert_not_called()
        ocr_a.ocr.assert_called_once_with(self.image)
        tok_mock.assert_called_once_with("猫がいる")

        # (b) one_shot=True, empty SceneAnalysis
        ocr_b = MagicMock()
        ocr_b.ocr.return_value = "犬がいる"
        expl_b = MagicMock(spec=OpenAIExplainer)
        expl_b.analyze_image_stream.return_value = SceneAnalysis()
        expl_b.analyze_text.return_value = SceneAnalysis(
            sentence="犬がいる", translation="개가 있다", morphs=["m1"]
        )
        res_b = main._analyze_capture(
            self.image, ocr_b, expl_b, one_shot=True, on_partial=MagicMock()
        )
        self.assertEqual(res_b, ("犬がいる", ["m1"], "개가 있다"))
        ocr_b.ocr.assert_called_once_with(self.image)
        expl_b.analyze_text.assert_called_once_with("犬がいる")

        # (c) one_shot=True, non-infra ValueError
        ocr_c = MagicMock()
        ocr_c.ocr.return_value = "鳥がいる"
        expl_c = MagicMock(spec=OpenAIExplainer)
        expl_c.analyze_image_stream.side_effect = ValueError("bad schema")
        expl_c.analyze_text.return_value = None
        with (
            patch("main.tokenize", return_value=["tok_c"]) as tok_c,
            patch("sys.stderr", io.StringIO()),
        ):
            res_c = main._analyze_capture(
                self.image, ocr_c, expl_c, one_shot=True, on_partial=MagicMock()
            )
        self.assertEqual(res_c, ("鳥がいる", ["tok_c"], ""))
        ocr_c.ocr.assert_called_once_with(self.image)
        expl_c.analyze_text.assert_called_once_with("鳥がいる")
        tok_c.assert_called_once_with("鳥がいる")

        # (d) explainer=None
        ocr_d = MagicMock()
        ocr_d.ocr.return_value = "魚がいる"
        with patch("main.tokenize", return_value=["tok_d"]) as tok_d:
            res_d = main._analyze_capture(
                self.image, ocr_d, explainer=None, one_shot=True, on_partial=MagicMock()
            )
        self.assertEqual(res_d, ("魚がいる", ["tok_d"], ""))
        ocr_d.ocr.assert_called_once_with(self.image)
        tok_d.assert_called_once_with("魚がいる")

    def test_coordinator_ocr_worker_clears_busy_and_hides_overlay_on_oneshot_infra_error(
        self,
    ) -> None:
        cases = (
            ("401", _http_error(401, "Unauthorized"), False),
            ("429", _http_error(429, "Too Many Requests"), False),
            ("timeout", TimeoutError("timed out"), False),
            ("partial_incomplete", None, True),
        )
        rect = QRect(0, 0, 100, 50)
        for label, err, expect_partial in cases:
            with self.subTest(case=label):
                explainer = OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
                ocr = OpenAIVisionOcr(api_key="sk-test", model="gpt-6-luna")
                overlay = MagicMock()
                coord = main.CaptureCoordinator(
                    overlay=overlay,
                    ocr=ocr,
                    explainer=explainer,
                    bridge=main.Bridge(),
                    select_fn=lambda: None,
                    capture_rect_fn=lambda r: None,
                    one_shot=True,
                )
                coord.req_id = 1
                coord.busy = True
                events: list[str] = []
                overlay.show_partial_translation.side_effect = (
                    lambda *_a, events=events: events.append("partial")
                )
                overlay.hide.side_effect = (
                    lambda *_a, events=events: events.append("hide")
                )

                with (
                    patch.object(backend, "_OPENAI_URL_OPENER") as opener,
                    patch("sys.stderr", io.StringIO()),
                ):
                    if expect_partial:
                        sse_chunk = (
                            b'data: {"choices":[{"delta":{"content":'
                            b'"{\\"sentence\\":\\"\\u732b\\",\\"translation\\":\\"\\uace0\\uc591\\uc774"'
                            b"}}]}\n\n"
                        )
                        opener.open.return_value = _PartialThenIncompleteStream(sse_chunk)
                    else:
                        opener.open.side_effect = err
                    coord._ocr_worker(1, self.image, rect)
                    self._app.processEvents()

                    self.assertEqual(opener.open.call_count, 1)
                    self.assertFalse(coord.busy)
                    overlay.hide.assert_called_once()
                    overlay.show_result.assert_not_called()
                    if expect_partial:
                        self.assertGreaterEqual(
                            overlay.show_partial_translation.call_count, 1
                        )
                        self.assertEqual(events[0], "partial")
                        self.assertEqual(events[-1], "hide")


class TestStartupLogsAndOcrFactory(unittest.TestCase):
    def test_emit_legacy_env_warning_prints_once_to_stderr_when_legacy_key_set(self) -> None:
        for key, value in (
            ("GEMINI_API_KEY", "AIza-old"),
            ("OPENAI_FALLBACK_API_KEY", "sk-old"),
            ("GEMINI_API_KEY_PAID", "AIza-paid"),
        ):
            with self.subTest(key=key):
                stderr_buf = io.StringIO()
                with (
                    patch.dict(os.environ, {key: value}, clear=True),
                    patch("sys.stderr", stderr_buf),
                ):
                    self.assertTrue(main._emit_legacy_env_warning())
                out = stderr_buf.getvalue()
                self.assertIn(key, out)
                self.assertIn("OPENAI_API_KEY", out)

        for env in (
            {"OPENAI_API_KEY": "sk-live", "GEMINI_API_KEY": "AIza-old"},
            {},
        ):
            with self.subTest(env=env):
                stderr_buf = io.StringIO()
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch("sys.stderr", stderr_buf),
                ):
                    self.assertFalse(main._emit_legacy_env_warning())
                self.assertEqual(stderr_buf.getvalue(), "")

    def test_format_llm_status_shows_model_or_openai_key_hint(self) -> None:
        self.assertEqual(
            main._format_llm_status(OpenAIExplainer("sk-test", model="gpt-6-luna")),
            "O(gpt-6-luna)",
        )
        self.assertEqual(
            main._format_llm_status(OpenAIExplainer("sk-test", model="gpt-6-mini")),
            "O(gpt-6-mini)",
        )
        with patch.dict(os.environ, {"OPENAI_MODEL": ""}, clear=True):
            self.assertEqual(main._format_llm_status(MagicMock()), "O(gpt-6-luna)")
        self.assertEqual(main._format_llm_status(None), "X(.env OPENAI_API_KEY 설정)")

    def test_main_startup_emits_legacy_warning_once_and_logs_gpt_status(self) -> None:
        cases = (
            (
                "legacy_missing_openai",
                {"GEMINI_API_KEY": "AIza-old"},
                None,
                None,
                True,
                "LLM:X(.env OPENAI_API_KEY 설정)",
                "모드:단어장/사전 전용",
            ),
            (
                "openai_configured",
                {"OPENAI_API_KEY": "sk-live"},
                MagicMock(),
                OpenAIExplainer("sk-live", model="gpt-6-luna"),
                False,
                "LLM:O(gpt-6-luna)",
                "모드:원샷(1회호출)",
            ),
        )
        for label, env, ocr_engine, explainer, expect_warning, expected_llm, expected_mode in cases:
            with self.subTest(case=label):
                stdout_buf = io.StringIO()
                stderr_buf = io.StringIO()
                mock_guard = MagicMock()
                mock_guard.return_value.acquire.return_value = True
                mock_app = MagicMock()
                mock_app.exec.return_value = 0
                mock_dict = MagicMock()
                mock_dict.return_value.available.return_value = True
                mock_vocab = MagicMock()
                mock_vocab.return_value.count.return_value = 0
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(sys, "argv", ["main.py"]),
                    patch("main.SingleInstanceGuard", mock_guard),
                    patch("main.QApplication", return_value=mock_app),
                    patch("main.QFont"),
                    patch("main.build_ocr", return_value=ocr_engine),
                    patch("main.Dictionary", mock_dict),
                    patch("main.build_explainer", return_value=explainer),
                    patch("main.VocabStore", mock_vocab),
                    patch("main.SupabaseConfig.from_env", return_value=None),
                    patch("main.Overlay"),
                    patch("main._setup_tray", return_value=None),
                    patch("main.keyboard.GlobalHotKeys"),
                    patch("sys.stdout", stdout_buf),
                    patch("sys.stderr", stderr_buf),
                ):
                    rc = main.main()
                self.assertEqual(rc, 0)
                out = stdout_buf.getvalue()
                err = stderr_buf.getvalue()
                self.assertIn(expected_llm, out)
                self.assertIn(expected_mode, out)
                self.assertNotIn("gemini", out.lower())
                if expect_warning:
                    self.assertIn("GEMINI_API_KEY", err)
                    self.assertIn("OPENAI_API_KEY", err)
                    self.assertEqual(err.count("레거시 환경변수"), 1)
                else:
                    self.assertNotIn("레거시 환경변수", err)

    def test_build_ocr_prints_gpt_vision_message_without_gemini(self) -> None:
        out_with_key = io.StringIO()
        with (
            patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "sk-live", "OPENAI_MODEL": ""},
                clear=True,
            ),
            patch("sys.stdout", out_with_key),
        ):
            engine = ocr_pkg.build_ocr(verbose=True)
        self.assertIsInstance(engine, OpenAIVisionOcr)
        self.assertEqual(out_with_key.getvalue().strip(), "OCR: OpenAI GPT 비전(gpt-6-luna)")
        self.assertNotIn("gemini", out_with_key.getvalue().lower())
        self.assertNotIn("폴백", out_with_key.getvalue())

        out_custom_model = io.StringIO()
        with (
            patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "sk-live", "OPENAI_MODEL": "gpt-6-mini"},
                clear=True,
            ),
            patch("sys.stdout", out_custom_model),
        ):
            custom_engine = ocr_pkg.build_ocr(verbose=True)
        self.assertIsInstance(custom_engine, OpenAIVisionOcr)
        self.assertEqual(out_custom_model.getvalue().strip(), "OCR: OpenAI GPT 비전(gpt-6-mini)")

        out_no_key = io.StringIO()
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=True),
            patch("sys.stdout", out_no_key),
        ):
            no_key_engine = ocr_pkg.build_ocr(verbose=True)
        self.assertIsNone(no_key_engine)
        self.assertEqual(
            out_no_key.getvalue().strip(),
            "OCR: OPENAI_API_KEY 미설정 (화면 캡처 번역 비활성 — 단어장/사전만 사용 가능)",
        )
        self.assertNotIn("gemini", out_no_key.getvalue().lower())

        for env, expected_cls in (
            ({"OPENAI_API_KEY": "sk-live"}, OpenAIVisionOcr),
            ({"OPENAI_API_KEY": ""}, type(None)),
        ):
            with self.subTest(verbose=False, env=env):
                quiet = io.StringIO()
                with patch.dict(os.environ, env, clear=True), patch("sys.stdout", quiet):
                    result = ocr_pkg.build_ocr(verbose=False)
                self.assertIsInstance(result, expected_cls)
                self.assertEqual(quiet.getvalue(), "")


class TestOverlayAndReviewGptOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = getattr(QApplication, "instance", lambda: None)() or QApplication([])

    def _finish_refine(self, win: ReviewWindow) -> None:
        if win._refine_thread is not None:
            win._refine_thread.join(timeout=2.0)
            self.assertFalse(win._refine_thread.is_alive())
        self._app.processEvents()
        self.assertFalse(win.is_refining())

    def test_overlay_missing_explainer_hints_reference_openai_api_key_only(self) -> None:
        overlay = Overlay(dictionary=None, explainer=None, vocab=None)
        try:
            morph = Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞")
            overlay.show_result("猫がいる。", [morph], QRect(0, 0, 200, 50), translation="")
            overlay._on_chip_clicked(morph)
            self.assertEqual(
                overlay._d_llm.text(),
                "한국어 설명: .env 에 OPENAI_API_KEY 를 넣으면 표시됨",
            )
            self.assertNotIn("GEMINI", overlay._d_llm.text())

            overlay._on_translate_clicked()
            self.assertEqual(
                overlay._trans_label.text(),
                "문장 번역: .env 에 OPENAI_API_KEY 를 넣으면 표시됨",
            )
        finally:
            overlay.close()
            self._app.processEvents()

    def test_review_window_missing_explainer_hint_references_openai_api_key(self) -> None:
        store = VocabStore(":memory:")
        win = ReviewWindow(store, explainer=None)
        try:
            store.save(Saved(lemma="本", surface="本", reading="ほん", explanation="책"))
            win._on_btn_refine_clicked()
            self.assertIn("OPENAI_API_KEY", win._refine_status.text())
            self.assertNotIn("GEMINI", win._refine_status.text())
        finally:
            win.close()
            self._app.processEvents()
            store.close()

    def test_review_window_openai_explainer_auth_401_and_403_blocks_reopen_until_manual_retry(
        self,
    ) -> None:
        for code, reason in ((401, "Unauthorized"), (403, "Forbidden")):
            with self.subTest(code=code):
                store = VocabStore(":memory:")
                explainer = OpenAIExplainer(api_key="sk-bad", model="gpt-6-luna")
                win = ReviewWindow(store, explainer=explainer)
                try:
                    for i in range(25):
                        store.save(
                            Saved(lemma=f"単語{i}", surface=f"単語{i}", explanation="뜻")
                        )
                    win.reload()

                    def _ok_completion(req, timeout=None):
                        payload = json.loads(req.data)
                        prompt_text = payload["messages"][-1]["content"]
                        words = re.findall(r"^- ([^\s(]+)", prompt_text, flags=re.MULTILINE)
                        body = {
                            w: {"jlpt": "N5", "meaning": "정제된 뜻"} for w in words
                        }
                        return _completion(json.dumps(body, ensure_ascii=False))

                    with (
                        patch.object(backend, "_OPENAI_URL_OPENER") as opener,
                        patch("sys.stdout", io.StringIO()),
                    ):
                        opener.open.side_effect = _http_error(code, reason)
                        win.show()
                        self._finish_refine(win)
                        self.assertEqual(opener.open.call_count, 1)
                        self.assertIn(str(code), win._refine_status.text())
                        self.assertTrue(win._auto_refine_blocked_by_auth)

                        win.close()
                        self._app.processEvents()
                        win.show()
                        self._finish_refine(win)
                        self.assertEqual(opener.open.call_count, 1)

                        opener.open.side_effect = _ok_completion
                        win._btn_refine.click()
                        self._finish_refine(win)
                        self.assertEqual(opener.open.call_count, 4)
                        self.assertFalse(win._auto_refine_blocked_by_auth)
                        self.assertFalse(win.has_unrefined_words())

                        store.save(Saved(lemma="新語", surface="新語", explanation="뜻"))
                        win.close()
                        win.reload()
                        win.show()
                        self._finish_refine(win)
                        self.assertEqual(opener.open.call_count, 5)
                        self.assertFalse(win.has_unrefined_words())
                finally:
                    win.close()
                    self._finish_refine(win)
                    store.close()

    def test_review_window_openai_explainer_timeout_network_and_quota_stop_remaining_chunks(
        self,
    ) -> None:
        cases = (
            (TimeoutError("request timed out"), "request timed out"),
            (urllib.error.URLError("getaddrinfo failed"), "getaddrinfo failed"),
            (_http_error(429, "Too Many Requests"), "429"),
        )
        for err, expected_substr in cases:
            with self.subTest(err=type(err).__name__):
                store = VocabStore(":memory:")
                explainer = OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
                win = ReviewWindow(store, explainer=explainer)
                try:
                    for i in range(25):
                        store.save(Saved(lemma=f"単語{i}", explanation="뜻"))
                    with (
                        patch.object(backend, "_OPENAI_URL_OPENER") as opener,
                        patch("sys.stdout", io.StringIO()),
                    ):
                        opener.open.side_effect = err
                        win.show()
                        self._finish_refine(win)
                        self.assertEqual(opener.open.call_count, 1)
                    self.assertIn(expected_substr, win._refine_status.text())
                    self.assertEqual(len(store.get_unrefined_words(limit=0)), 25)
                finally:
                    win.close()
                    self._finish_refine(win)
                    store.close()

    def test_review_window_openai_explainer_truncation_splits_batch_half_and_completes(
        self,
    ) -> None:
        store = VocabStore(":memory:")
        explainer = OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        win = ReviewWindow(store, explainer=explainer)
        try:
            for i in range(10):
                store.save(
                    Saved(
                        lemma=f"単語{i}",
                        surface=f"単語{i}",
                        reading=f"たんご{i}",
                        explanation=f"원래설명{i}",
                    )
                )
            call_sizes: list[int] = []

            def _fake_open(req, timeout=None):
                payload = json.loads(req.data)
                prompt_text = payload["messages"][-1]["content"]
                words = re.findall(r"^- (単語\d+)", prompt_text, flags=re.MULTILINE)
                call_sizes.append(len(words))
                if len(words) > 5:
                    return _completion('{"単語0":{"jlpt":"N3","meaning":"잘린', "length")
                body = {w: {"jlpt": "N3", "meaning": f"{w} 정제뜻"} for w in words}
                return _completion(json.dumps(body, ensure_ascii=False), "stop")

            with (
                patch.object(backend, "_OPENAI_URL_OPENER") as opener,
                patch("sys.stdout", io.StringIO()),
            ):
                opener.open.side_effect = _fake_open
                win.start_auto_refine()
                self._finish_refine(win)

            self.assertEqual(call_sizes, [10, 5, 5])
            rows = store.all()
            self.assertEqual(len(rows), 10)
            for row in rows:
                self.assertEqual(row["jlpt"], "N3")
                self.assertIn("[핵심]", row["explanation"])
            self.assertFalse(win.has_unrefined_words())
            self.assertEqual(win._last_refine_error, "")
        finally:
            win.close()
            self._finish_refine(win)
            store.close()


class TestLocalOcrRemovalAndSelftest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = getattr(QApplication, "instance", lambda: None)() or QApplication([])

    def test_analyze_capture_guards_ocr_none_without_calling_call_ocr(self) -> None:
        image = Image.new("RGB", (32, 32), "white")

        # 1) explainer=None, one_shot=True
        stderr_1 = io.StringIO()
        with patch("main.call_ocr") as call_ocr_mock, patch("sys.stderr", stderr_1):
            res = main._analyze_capture(image, ocr=None, explainer=None, one_shot=True)
        self.assertEqual(res, ("", [], ""))
        call_ocr_mock.assert_not_called()
        self.assertIn("OPENAI_API_KEY", stderr_1.getvalue())

        # 2) explainer present, one_shot=False
        expl_2 = MagicMock(spec=OpenAIExplainer)
        stderr_2 = io.StringIO()
        with patch("main.call_ocr") as call_ocr_mock, patch("sys.stderr", stderr_2):
            res = main._analyze_capture(image, ocr=None, explainer=expl_2, one_shot=False)
        self.assertEqual(res, ("", [], ""))
        call_ocr_mock.assert_not_called()
        expl_2.analyze_image_stream.assert_not_called()
        self.assertIn("OPENAI_API_KEY", stderr_2.getvalue())

        # 3) one_shot=True, empty SceneAnalysis
        expl_3 = MagicMock(spec=OpenAIExplainer)
        expl_3.analyze_image_stream.return_value = SceneAnalysis()
        stderr_3 = io.StringIO()
        with patch("main.call_ocr") as call_ocr_mock, patch("sys.stderr", stderr_3):
            res = main._analyze_capture(
                image, ocr=None, explainer=expl_3, one_shot=True, on_partial=MagicMock()
            )
        self.assertEqual(res, ("", [], ""))
        call_ocr_mock.assert_not_called()
        self.assertIn("OPENAI_API_KEY", stderr_3.getvalue())

        # 4) one_shot=True, non-infra ValueError
        expl_4 = MagicMock(spec=OpenAIExplainer)
        expl_4.analyze_image_stream.side_effect = ValueError("bad schema")
        stderr_4 = io.StringIO()
        with patch("main.call_ocr") as call_ocr_mock, patch("sys.stderr", stderr_4):
            res = main._analyze_capture(
                image, ocr=None, explainer=expl_4, one_shot=True, on_partial=MagicMock()
            )
        self.assertEqual(res, ("", [], ""))
        call_ocr_mock.assert_not_called()
        err_4 = stderr_4.getvalue()
        self.assertIn("OCR 엔진 없음", err_4)
        self.assertIn("bad schema", err_4)
        self.assertEqual(len(err_4.strip().splitlines()), 1)

        # 5) one_shot=True succeeds without OCR
        morph = Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞")
        expl_5 = MagicMock(spec=OpenAIExplainer)
        expl_5.analyze_image_stream.return_value = SceneAnalysis(
            sentence="猫", translation="고양이", morphs=[morph]
        )
        with patch("main.call_ocr") as call_ocr_mock:
            res = main._analyze_capture(
                image, ocr=None, explainer=expl_5, one_shot=True, on_partial=MagicMock()
            )
        self.assertEqual(res, ("猫", [morph], "고양이"))
        call_ocr_mock.assert_not_called()

        # 6) already cancelled
        stderr_6 = io.StringIO()
        with patch("main.call_ocr") as call_ocr_mock, patch("sys.stderr", stderr_6):
            res = main._analyze_capture(
                image, ocr=None, explainer=None, one_shot=True, is_cancelled=lambda: True
            )
        self.assertEqual(res, ("", [], ""))
        call_ocr_mock.assert_not_called()
        self.assertEqual(stderr_6.getvalue(), "")

    def test_call_ocr_returns_empty_when_engine_is_none(self) -> None:
        self.assertEqual(main.call_ocr(None, Image.new("RGB", (8, 8), "white")), "")

    def test_coordinator_ocr_worker_handles_ocr_none_without_traceback(self) -> None:
        image = Image.new("RGB", (32, 32), "white")
        overlay = MagicMock()
        coord = main.CaptureCoordinator(
            overlay=overlay,
            ocr=None,
            explainer=None,
            bridge=main.Bridge(),
            select_fn=lambda: None,
            capture_rect_fn=lambda r: None,
            one_shot=True,
        )
        coord.req_id = 1
        coord.busy = True
        stderr_buf = io.StringIO()
        with patch("sys.stderr", stderr_buf):
            coord._ocr_worker(1, image, QRect(0, 0, 100, 50))
            self._app.processEvents()
        self.assertFalse(coord.busy)
        overlay.hide.assert_called_once()
        overlay.show_result.assert_not_called()
        self.assertNotIn("Traceback", stderr_buf.getvalue())
        self.assertIn("OPENAI_API_KEY", stderr_buf.getvalue())

    def test_selftest_reports_runtime_without_legacy_ml_imports(self) -> None:
        tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8"))
        selftest_fn = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_selftest"
        )
        imported_modules: set[str] = set()
        for node in ast.walk(selftest_fn):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
        self.assertTrue(imported_modules.issubset({"os", "ocr.vision"}), imported_modules)

        tok = Morpheme(surface="食べました", lemma="食べる", reading="たべました", pos="動詞")
        cases = (
            (
                "configured",
                object(),
                object(),
                False,
                "SELFTEST OK | tokens ['食べました'] | dict True | vocab 3 | llm O | vision cfg | supabase X",
            ),
            (
                "unconfigured_supabase_cfg",
                None,
                None,
                True,
                "SELFTEST OK | tokens ['食べました'] | dict True | vocab 3 | llm X | vision X | supabase cfg",
            ),
        )
        for label, explainer_obj, vision_obj, supabase_cfg, expected_out in cases:
            with self.subTest(case=label):
                dict_mock = MagicMock()
                dict_mock.return_value.available.return_value = True
                vocab_mock = MagicMock()
                vocab_mock.return_value.count.return_value = 3
                overlay_mock = MagicMock()
                stdout_buf = io.StringIO()
                with (
                    patch("main.tokenize", return_value=[tok]),
                    patch("main.Dictionary", dict_mock),
                    patch("main.VocabStore", vocab_mock),
                    patch("main.Overlay", return_value=overlay_mock),
                    patch("main.build_explainer", return_value=explainer_obj),
                    patch("ocr.vision.build_vision_ocr", return_value=vision_obj),
                    patch("main.is_supabase_configured", return_value=supabase_cfg),
                    patch("sys.stdout", stdout_buf),
                ):
                    rc = main._selftest()
                self.assertEqual(rc, 0)
                self.assertEqual(stdout_buf.getvalue().strip(), expected_out)
                vocab_mock.return_value.close.assert_called_once()
                overlay_mock.close.assert_called_once()

    def test_ocr_package_only_contains_vision_modules_and_phase0_files_removed(self) -> None:
        ocr_dir = Path(ocr_pkg.__file__).parent
        self.assertEqual(
            sorted(p.name for p in ocr_dir.glob("*.py")),
            ["__init__.py", "base.py", "vision.py"],
        )
        repo_root = Path(main.__file__).resolve().parent
        self.assertEqual(
            sorted(p.name for p in repo_root.glob("*.py")),
            ["config.py", "main.py"],
        )
        self.assertEqual(
            sorted(p.name for p in repo_root.glob("requirements*.txt")),
            ["requirements-dev.txt", "requirements.txt"],
        )


class TestSession5PackagingAndDocs(unittest.TestCase):
    @staticmethod
    def _repo_root() -> Path:
        return Path(main.__file__).resolve().parent

    def test_requirements_txt_contains_only_lightweight_runtime_deps(self) -> None:
        raw = (self._repo_root() / "requirements.txt").read_text(encoding="utf-8")
        pkgs = {
            re.split(r"[<>=!~;]", line.strip(), maxsplit=1)[0].strip().lower()
            for line in raw.splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        self.assertEqual(
            pkgs,
            {
                "fugashi[unidic-lite]",
                "pyside6",
                "pynput",
                "pillow",
                "python-dotenv",
                "jamdict",
            },
        )
        lowered = raw.lower()
        for forbidden in (
            "google-genai",
            "manga-ocr",
            "torch",
            "numpy",
            "transformers",
            "tokenizers",
        ):
            self.assertNotIn(forbidden, lowered)

    def test_build_spec_removes_legacy_ml_and_gemini_hooks_and_parses_cleanly(self) -> None:
        raw = (self._repo_root() / "build.spec").read_text(encoding="utf-8")
        tree = ast.parse(raw, filename="build.spec")
        str_constants = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        lowered = raw.lower()
        for forbidden in (
            "google.genai",
            "google-genai",
            "torch",
            "pytorch",
            "manga_ocr",
            "manga-ocr",
            "transformers",
            "tokenizers",
            "huggingface",
        ):
            self.assertNotIn(forbidden, lowered)
        for required in (
            "dictionary/hanja_kr.json",
            "fugashi",
            "unidic_lite",
            "jamdict",
            "chirptext",
            "puchikarui",
            "jaconv",
            "pynput.keyboard._win32",
            "pynput.mouse._win32",
        ):
            self.assertIn(required, str_constants)

    def test_env_example_is_gpt_only_with_gpt6_luna_default(self) -> None:
        env_path = self._repo_root() / ".env.example"
        raw = env_path.read_text(encoding="utf-8")
        active_lines = [
            line.strip()
            for line in raw.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(active_lines, ["OPENAI_API_KEY="])
        for entry in (
            "OPENAI_API_KEY=",
            "# OPENAI_MODEL=gpt-6-luna",
            "# OPENAI_TIMEOUT_MS=30000",
            "# ONE_SHOT_MODE=true",
            "# CAPTURE_HOTKEY=<alt>+c",
            "# RECAPTURE_HOTKEY=<alt>+r",
            "# REVIEW_HOTKEY=<alt>+v",
            "# QUIT_HOTKEY=<alt>+x",
            "# SUPABASE_URL=",
            "# SUPABASE_ANON_KEY=",
            "# SUPABASE_EMAIL=",
            "# SUPABASE_PASSWORD=",
            "# SUPABASE_SYNC_ENABLED=true",
        ):
            self.assertIn(entry, raw)
        forbidden_re = re.compile(
            r"gemini|google[-.]genai|llm_backend|free_key_cooldown|"
            r"openai_fallback_api_key|openai_base_url|groq|deepseek|ollama|"
            r"openrouter|manga[-_]ocr|gpt-5\.4|qwen3|google ai studio",
            re.IGNORECASE,
        )
        self.assertIsNone(forbidden_re.search(raw))

        import config

        fake_env: dict[str, str] = {}
        with patch.dict(os.environ, fake_env, clear=True):
            config._fallback_load_dotenv(env_path)
            self.assertEqual(dict(os.environ), {"OPENAI_API_KEY": ""})

    def test_readme_and_agents_have_no_non_gpt_or_local_ml_remnants(self) -> None:
        forbidden_re = re.compile(
            r"gemini|google[-.]genai|manga[-_]ocr|pytorch|\btorch\b|transformers|"
            r"tokenizers|\bnumpy\b|llm_backend|openai_base_url|"
            r"openai_fallback_api_key|free_key_cooldown|groq|deepseek|ollama|"
            r"gpt-5\.4|qwen3|huggingface|유료\s*폴백",
            re.IGNORECASE,
        )
        root = self._repo_root()
        readme = (root / "README.md").read_text(encoding="utf-8")
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")

        for name, text in (("README.md", readme), ("AGENTS.md", agents)):
            self.assertIn("gpt-6-luna", text, name)
            self.assertIn("OPENAI_API_KEY", text, name)
            match = forbidden_re.search(text)
            self.assertIsNone(match, f"{name} matched {match.group(0) if match else ''}")

        self.assertIn("OPENAI_TIMEOUT_MS", readme)
        self.assertIn("OPENAI_MODEL", readme)
        self.assertNotIn("### GPT-6 Luna 유료 폴백", readme)

        self.assertIn("OpenAIExplainer", agents)
        self.assertIn("OpenAIVisionOcr", agents)
        self.assertIn("get_legacy_env_warning", agents)
        self.assertNotIn("gemini-api", agents)

    def test_production_code_has_no_legacy_ml_or_gemini_references(self) -> None:
        root = self._repo_root()
        files = [root / "config.py", root / "main.py"]
        for dirname in ("capture", "dictionary", "llm", "morph", "ocr", "review", "ui"):
            files.extend(sorted((root / dirname).rglob("*.py")))

        forbidden_imports = {
            "google",
            "torch",
            "manga_ocr",
            "transformers",
            "tokenizers",
            "numpy",
            "httpx",
        }
        forbidden_re = re.compile(
            r"gemini|google[-.]genai|manga[-_]ocr|pytorch|\btorch\b|transformers|"
            r"tokenizers|\bnumpy\b|llm_backend|openai_fallback_api_key|"
            r"free_key_cooldown|luna_fallback|groq|deepseek|ollama|gpt-5\.4|"
            r"qwen3|\bhttpx\b",
            re.IGNORECASE,
        )
        allowed_config_lines = {
            '"OPENAI_FALLBACK_API_KEY",',
            '"GEMINI_API_KEY",',
            '"GEMINI_API_KEY_PAID",',
        }
        for path in files:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, forbidden_imports, f"{path}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, forbidden_imports, f"{path}: from {node.module}")
            self.assertNotIn("OPENAI_BASE_URL", text, str(path))
            for lineno, line in enumerate(text.splitlines(), start=1):
                if path.name == "config.py" and line.strip() in allowed_config_lines:
                    continue
                match = forbidden_re.search(line)
                self.assertIsNone(
                    match,
                    f"{path}:{lineno} matched {match.group(0) if match else ''}",
                )

    def test_todo_st054_line_references_point_to_actual_symbols(self) -> None:
        root = self._repo_root()
        todo_text = (root / "docs" / "TODO.md").read_text(encoding="utf-8")
        st054_line = next(
            line for line in todo_text.splitlines() if "**ST-054" in line
        )
        links = re.findall(
            r"\[([^:\]]+):(\d+)\]\(\.\./([^#)]+)#L(\d+)\)",
            st054_line,
        )
        self.assertEqual(len(links), 4, links)
        resolved: list[tuple[str, int, str]] = []
        for label_path, label_line, target_path, target_line in links:
            self.assertEqual(label_path, target_path)
            self.assertEqual(label_line, target_line)
            lineno = int(target_line)
            file_lines = (root / target_path).read_text(encoding="utf-8").splitlines()
            self.assertTrue(1 <= lineno <= len(file_lines), f"{target_path}:{lineno}")
            resolved.append((target_path, lineno, file_lines[lineno - 1]))

        self.assertEqual(resolved[0][0], "llm/backend.py")
        self.assertTrue(
            resolved[0][2].lstrip().startswith("def _extract_json_string_field("),
            resolved[0],
        )
        self.assertEqual(resolved[1][0], "llm/backend.py")
        self.assertTrue(
            resolved[1][2].lstrip().startswith("def parse_scene_json("),
            resolved[1],
        )
        self.assertEqual(resolved[2][0], "llm/backend.py")
        self.assertIn(
            "parse_scene_json(raw, fallback_sentence=sentence)",
            resolved[2][2],
        )
        self.assertEqual(resolved[3][0], "main.py")
        self.assertIn("if one_shot and explainer is not None:", resolved[3][2])

        main_tree = ast.parse((root / "main.py").read_text(encoding="utf-8"))
        analyze_fn = next(
            node
            for node in main_tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_analyze_capture"
        )
        self.assertTrue(
            analyze_fn.lineno <= resolved[3][1] <= (analyze_fn.end_lineno or 0),
            (analyze_fn.lineno, resolved[3][1], analyze_fn.end_lineno),
        )


if __name__ == "__main__":
    unittest.main()
