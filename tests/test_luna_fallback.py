"""GPT-6 Luna fallback regression tests with mocked provider responses."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from unittest.mock import Mock, patch

from PIL import Image

from llm import backend
from ocr import vision


class TestGeminiModelSelection(unittest.TestCase):
    def test_helium_free_and_paid_routes(self):
        lite = "gemini-3.5-flash-lite"
        helium = "gemini-helium"
        for free, paid in (("", helium), (helium, lite), (helium, helium)):
            env = {
                "GEMINI_API_KEY": "free-key",
                "GEMINI_API_KEY_PAID": "paid-key",
                "FREE_GEMINI_MODEL": free,
                "PAID_LLM_MODEL": paid,
            }
            with self.subTest(free=free, paid=paid), patch.dict(os.environ, env, clear=True):
                with patch("google.genai.Client") as client:
                    explainer = backend.build_explainer()._fb
                    ocr = vision.build_vision_ocr()._fb
                self.assertEqual([c.kwargs["api_key"] for c in client.call_args_list],
                                 ["free-key", "paid-key"] * 2)
                for text, image, expected in (
                    (explainer._free, ocr._free, free or lite),
                    (explainer._paid, ocr._paid, paid),
                ):
                    self.assertEqual((text._model, text._vision_model, image._model), (expected,) * 3)

    def test_helium_requests(self):
        env = {"GEMINI_API_KEY_PAID": "paid-key", "PAID_LLM_MODEL": "gemini-helium"}
        with patch.dict(os.environ, env, clear=True), patch("google.genai.Client") as client:
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()
        models = client.return_value.models
        models.generate_content.side_effect = [Mock(text="번역"), Mock(text="[]"), Mock(text="猫")]
        models.generate_content_stream.return_value = [Mock(text=SCENE)]
        image = Image.new("RGB", (64, 64), "white")
        self.assertEqual(explainer._gen("猫"), "번역")
        explainer.refine_words_batch([("猫", "猫がいる")])
        self.assertEqual(ocr.ocr(image), "猫")
        with patch.object(explainer, "_lookup_cached_scene", return_value=None), patch.object(
            explainer, "_store_cached_scene"
        ):
            self.assertEqual(explainer.analyze_image_stream(image).sentence, "猫がいる")
        self.assertEqual(len(models.method_calls), 4)
        for call in models.method_calls:
            self.assertEqual(call.kwargs["model"], "gemini-helium")
            if "config" in call.kwargs:
                self.assertIsNone(call.kwargs["config"].temperature)

    def test_legacy_gemini_models(self):
        default = "gemini-3.5-flash-lite"
        text = "gemini-3.8-flash"
        vision_name = "gemini-3.7-flash"
        for paid, override, expected in (
            ("", vision_name, (text, vision_name, vision_name)),
            ("", "", (text, text, text)),
            (default, vision_name, (default, default, default)),
        ):
            env = {
                "LLM_BACKEND": "gemini",
                "PAID_LLM_MODEL": paid,
                "GEMINI_API_KEY_PAID": "fake-key",
                "GEMINI_MODEL": text,
                "GEMINI_VISION_MODEL": override,
            }
            with self.subTest(paid=paid, override=override), patch.dict(os.environ, env, clear=True):
                with patch("google.genai.Client"):
                    explainer = backend.build_explainer()
                    ocr = vision.build_vision_ocr()
                self.assertEqual((explainer._model, explainer._vision_model, ocr._model), expected)


class GeminiError(Exception):
    def __init__(self, code, *, details=None):
        super().__init__("synthetic Gemini failure")
        self.code = code
        self.details = details


def completion(content, finish_reason="stop"):
    envelope = {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}
    return io.BytesIO(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))


def stream(*chunks, finish_reason="stop"):
    choices = [{"delta": {"content": part}} for part in chunks]
    if finish_reason is not None:
        choices.append({"delta": {}, "finish_reason": finish_reason})
    lines = [f"data: {json.dumps({'choices': [choice]}, ensure_ascii=False)}\n\n" for choice in choices]
    if finish_reason is not None:
        lines.append("data: [DONE]\n\n")
    return io.BytesIO("".join(lines).encode("utf-8"))


def haiku_message(text):
    envelope = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
    return io.BytesIO(json.dumps(envelope).encode("utf-8"))


def haiku_stream(*chunks, complete=True):
    events = [
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": chunk}}
        for chunk in chunks
    ]
    if complete:
        events.extend([
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ])
    return io.BytesIO("".join(f"data: {json.dumps(event)}\n\n" for event in events).encode("utf-8"))


SCENE = '{"sentence":"猫がいる","translation":"고양이가 있다","words":[]}'


class TestLunaFallback(unittest.TestCase):
    def setUp(self):
        self.env = {
            "PAID_LLM_MODEL": "",
            "LLM_BACKEND": "auto",
            "GEMINI_API_KEY": "free-key",
            "GEMINI_API_KEY_PAID": "gemini-paid-key",
            "ANTHROPIC_API_KEY": " haiku-key ",
            "OPENAI_FALLBACK_API_KEY": " luna-key ",
            "OPENAI_API_KEY": "compat-key",
            "OPENAI_BASE_URL": "https://compat.example/v1",
            "OPENAI_MODEL": "compat-model",
        }
        self.enterContext(patch.dict(os.environ, self.env))
        self.state = backend._SharedKeyState()
        self.enterContext(patch.object(backend, "SHARED_GEMINI_KEY_STATE", self.state))
        self.free = Mock(spec=backend.Explainer)
        self.free_ocr = Mock(spec=vision.OcrEngine)
        self.make_explainer = self.enterContext(
            patch.object(backend, "GeminiExplainer", return_value=self.free)
        )
        self.make_ocr = self.enterContext(
            patch.object(vision, "GeminiVisionOcr", return_value=self.free_ocr)
        )
        self.opener = self.enterContext(patch.object(backend, "_OPENAI_URL_OPENER"))
        self.image = Image.new("RGB", (32, 32), "white")

    def payload(self, call=-1):
        request = self.opener.open.call_args_list[call].args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer luna-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertNotIn("temperature", payload)
        return payload

    def test_auto_prefers_dedicated_luna_key(self):
        with patch.dict(os.environ, {"OPENAI_BASE_URL": "https://api.openai.com/v1"}):
            self.free.analyze_image_stream.side_effect = GeminiError(429)
            self.opener.open.side_effect = [stream(SCENE), completion("cat")]
            backend.build_explainer().analyze_image_stream(self.image, on_partial=Mock())
            self.assertEqual(vision.build_vision_ocr().ocr(self.image), "cat")
            self.payload(0)
            self.payload(1)

    def test_auto_preserves_paid_gemini(self):
        for key in ("", "official-key"):
            with self.subTest(key=key), patch.dict(os.environ, {
                "GEMINI_API_KEY": "", "OPENAI_API_KEY": key,
                "OPENAI_BASE_URL": "https://api.openai.com/v1", "OPENAI_FALLBACK_API_KEY": "",
            }):
                self.make_explainer.reset_mock()
                self.make_ocr.reset_mock()
                self.assertIs(backend.build_explainer(), self.free)
                self.assertIs(vision.build_vision_ocr(), self.free_ocr)
                self.make_explainer.assert_called_once_with("gemini-paid-key")
                self.make_ocr.assert_called_once_with("gemini-paid-key")

    def test_factory_selection(self):
        for build, make_gemini, matcher, luna_cls, haiku_cls in (
            (
                backend.build_explainer, self.make_explainer,
                backend.GeminiFallbackExplainer, backend.OpenAICompatExplainer, backend.HaikuExplainer,
            ),
            (
                vision.build_vision_ocr, self.make_ocr,
                vision.GeminiVisionFallbackOcr, vision.OpenAIVisionOcr, vision.HaikuVisionOcr,
            ),
        ):
            with self.subTest(factory=build.__name__):
                make_gemini.reset_mock()
                luna = build()
                self.assertIsInstance(luna, matcher)
                self.assertIsInstance(luna._fb._paid, luna_cls)
                self.assertIs(luna._fb._state, self.state)
                make_gemini.assert_called_once_with("free-key")

                with patch.dict(os.environ, {"PAID_LLM_MODEL": "gemini-3.5-flash-lite"}):
                    make_gemini.reset_mock()
                    self.assertIsInstance(build(), matcher)
                    self.assertEqual([call.args for call in make_gemini.call_args_list], [
                        ("free-key",), ("gemini-paid-key",),
                    ])

                with patch.dict(os.environ, {"PAID_LLM_MODEL": "claude-haiku-5-5",
                                             "LLM_BACKEND": "openai"}):
                    haiku = build()
                    self.assertIsInstance(haiku._fb._paid, haiku_cls)
                    self.assertEqual(haiku._fb._paid._api_key, "haiku-key")
                    with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
                        self.assertIsInstance(build(), haiku_cls)

                with patch.dict(os.environ, {"OPENAI_FALLBACK_API_KEY": "  "}):
                    make_gemini.reset_mock()
                    self.assertIsInstance(build(), matcher)
                    self.assertEqual([call.args for call in make_gemini.call_args_list], [
                        ("free-key",), ("gemini-paid-key",),
                    ])

                with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENAI_BASE_URL": "",
                                             "GEMINI_API_KEY_PAID": "",
                                             "OPENAI_API_KEY": " official-key "}):
                    direct = build()
                    self.assertIsInstance(direct, luna_cls)
                    self.assertEqual(direct._api_key, "official-key")
                    self.assertEqual(direct._model, "gpt-6-luna")
                    self.assertEqual(direct._base_url, "https://api.openai.com/v1")

                def make_without_free(key):
                    if key == "free-key":
                        raise ImportError("synthetic Gemini initialization failure")
                    return self.free

                with patch.object(make_gemini, "side_effect", make_without_free):
                    self.assertIs(build(), self.free)
                    make_gemini.assert_called_with("gemini-paid-key")
        self.opener.open.assert_not_called()

    def test_blank_model_uses_luna_in_both_factories(self):
        for value in ("", "  "):
            with self.subTest(value=value), patch.dict(os.environ, {"PAID_LLM_MODEL": value}):
                self.assertEqual(backend.build_explainer()._fb._paid_model, "gpt-6-luna")
                self.assertEqual(vision.build_vision_ocr()._fb._paid_model, "gpt-6-luna")

    def test_auto_uses_loopback_without_gemini(self):
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "", "GEMINI_API_KEY_PAID": "", "OPENAI_FALLBACK_API_KEY": "",
            "OPENAI_BASE_URL": "http://localhost:11434/v1/", "OPENAI_MODEL": "local-model",
        }):
            self.opener.open.side_effect = [stream(SCENE), completion("cat")]
            backend.build_explainer().analyze_image_stream(self.image, on_partial=Mock())
            self.assertEqual(vision.build_vision_ocr().ocr(self.image), "cat")
            self.assertEqual(self.opener.open.call_count, 2)
            for call in self.opener.open.call_args_list:
                request = call.args[0]
                self.assertEqual(request.full_url, "http://localhost:11434/v1/chat/completions")
                self.assertEqual(request.get_header("Authorization"), "Bearer compat-key")
                self.assertEqual(json.loads(request.data)["model"], "local-model")

    def test_legacy_openai_selection_keeps_both_capture_requests_on_loopback(self):
        env = {"LLM_BACKEND": " OpenAI ", "PAID_LLM_MODEL": " ",
               "OPENAI_BASE_URL": "http://127.0.0.1:11434/v1/"}
        self.free.analyze_image_stream.return_value = backend.parse_scene_json(SCENE)
        self.free_ocr.ocr.return_value = "猫がいる"
        self.opener.open.side_effect = [stream(SCENE), completion("猫がいる")]

        with patch.dict(os.environ, env):
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()
            scene = explainer.analyze_image_stream(self.image, on_partial=Mock())
            self.assertEqual(scene.sentence, "猫がいる")
            self.assertEqual(ocr.ocr(self.image), "猫がいる")

        self.assertEqual(self.opener.open.call_count, 2)
        for call in self.opener.open.call_args_list:
            request = call.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:11434/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer compat-key")
            payload = json.loads(request.data)
            self.assertEqual(payload["model"], "compat-model")
            self.assertEqual(payload["messages"][-1]["content"][-1]["type"], "image_url")
        self.free.analyze_image_stream.assert_not_called()
        self.free_ocr.ocr.assert_not_called()

    def test_legacy_fallback_key_alone_requires_explicit_luna_for_capture(self):
        env = {
            "PAID_LLM_MODEL": "",
            "GEMINI_API_KEY": "",
            "GEMINI_API_KEY_PAID": "",
            "ANTHROPIC_API_KEY": "",
            "OPENAI_API_KEY": "",
            "OPENAI_BASE_URL": "",
        }
        self.opener.open.side_effect = [stream(SCENE), completion("猫がいる")]

        with patch.dict(os.environ, env):
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()
            if explainer is not None:
                explainer.analyze_image_stream(self.image, on_partial=Mock())
            if ocr is not None:
                ocr.ocr(self.image)

            self.opener.open.assert_not_called()
            self.assertIsNone(explainer)
            self.assertIsNone(ocr)

            with patch.dict(os.environ, {"PAID_LLM_MODEL": "gpt-6-luna"}):
                explainer = backend.build_explainer()
                ocr = vision.build_vision_ocr()
                scene = explainer.analyze_image_stream(self.image, on_partial=Mock())
                self.assertEqual(scene.sentence, "猫がいる")
                self.assertEqual(ocr.ocr(self.image), "猫がいる")

        self.assertEqual(self.opener.open.call_count, 2)
        self.payload(0)
        self.payload(1)

    def test_legacy_gemini_selection_blocks_implicit_luna_after_quota_failure(self):
        env = {"LLM_BACKEND": " Gemini ", "PAID_LLM_MODEL": " ", "GEMINI_API_KEY_PAID": ""}
        self.free.analyze_image_stream.side_effect = GeminiError(429)
        self.free_ocr.ocr.side_effect = GeminiError(429)
        self.opener.open.side_effect = [stream(SCENE), completion("cat")]

        with patch.dict(os.environ, env):
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()

        with self.subTest(operation="one-shot"), self.assertRaises(GeminiError):
            explainer.analyze_image_stream(self.image, on_partial=Mock())
        with self.subTest(operation="OCR"), self.assertRaises(GeminiError):
            ocr.ocr(self.image)
        self.opener.open.assert_not_called()

    def test_explicit_paid_model_takes_precedence_over_legacy_gemini_selection(self):
        with patch.dict(os.environ, {"LLM_BACKEND": "gemini", "PAID_LLM_MODEL": "gpt-6-luna"}):
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()

        self.free.analyze_image_stream.side_effect = GeminiError(429)
        self.opener.open.side_effect = [stream(SCENE), completion("cat")]
        self.assertTrue(explainer.analyze_image_stream(self.image, on_partial=Mock()).sentence)
        self.assertEqual(ocr.ocr(self.image), "cat")
        self.assertEqual(self.opener.open.call_count, 2)
        self.payload(0)
        self.payload(1)

    def test_haiku_fallback_uses_messages_for_stream_ocr_and_refinement(self):
        with patch.dict(os.environ, {"PAID_LLM_MODEL": "claude-haiku-5-5"}):
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()
        self.free.analyze_image_stream.side_effect = GeminiError(429)
        self.opener.open.side_effect = [
            haiku_stream('{"sentence":"猫がいる",', '"translation":"고양이가 있다","words":[]}'),
            haiku_message("猫がいる"),
            haiku_message('{"猫":{"jlpt":"N5","meaning":"고양이"}}'),
        ]
        partial = Mock()
        scene = explainer.analyze_image_stream(self.image, on_partial=partial)
        self.assertEqual(scene.translation, "고양이가 있다")
        partial.assert_any_call("猫がいる", "")
        partial.assert_called_with("猫がいる", "고양이가 있다")
        self.assertEqual(explainer.analyze_image(self.image), scene)
        self.assertEqual(ocr.ocr(self.image), "猫がいる")
        self.free_ocr.ocr.assert_not_called()
        self.assertEqual(explainer.refine_words_batch([("猫", "猫がいる")])["猫"].jlpt, "N5")

        payloads = []
        for call in self.opener.open.call_args_list:
            request = call.args[0]
            self.assertEqual(request.full_url, "https://api.anthropic.com/v1/messages")
            self.assertEqual(request.get_header("X-api-key"), "haiku-key")
            self.assertEqual(request.get_header("Anthropic-version"), "2023-06-01")
            self.assertIsNone(request.get_header("Authorization"))
            payloads.append(json.loads(request.data))
        self.assertEqual([payload["model"] for payload in payloads], ["claude-haiku-5-5"] * 3)
        self.assertTrue(payloads[0]["stream"])
        self.assertEqual(payloads[0]["output_config"]["format"]["type"], "json_schema")
        for payload in payloads[:2]:
            image = payload["messages"][0]["content"][0]
            self.assertEqual(image["type"], "image")
            self.assertEqual(image["source"]["media_type"], "image/webp")
        self.assertNotIn("output_config", payloads[2])

    def test_haiku_overload_stops_batch_refinement(self):
        explainer = backend.HaikuExplainer("haiku-key")
        for code in (503, 529):
            with self.subTest(code=code):
                error = urllib.error.HTTPError("mock", code, "busy", {}, None)
                self.opener.open.side_effect = error
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    explainer.refine_words_batch([("猫", "猫がいる")])
                self.assertEqual(raised.exception.code, code)

    def test_haiku_cancelled_and_truncated_streams_are_not_cached(self):
        explainer = backend.HaikuExplainer("haiku-key")
        truncated = haiku_stream(SCENE, complete=False)
        cancelled = haiku_stream(SCENE)
        self.opener.open.side_effect = [truncated, cancelled, haiku_stream(SCENE)]
        self.assertEqual(explainer.analyze_image_stream(self.image, on_partial=Mock()).sentence, "")
        partial = Mock()
        self.assertEqual(explainer.analyze_image_stream(
            self.image, on_partial=partial, is_cancelled=lambda: partial.called
        ).sentence, "")
        self.assertTrue(truncated.closed)
        self.assertTrue(cancelled.closed)
        self.assertEqual(explainer.analyze_image_stream(self.image, on_partial=Mock()).sentence, "猫がいる")
        self.assertEqual(self.opener.open.call_count, 3)

    def test_free_quota_shares_cooldown_with_ocr_and_expires(self):
        explainer = backend.build_explainer()
        ocr = vision.build_vision_ocr()
        self.free.translate.side_effect = ["무료 번역", GeminiError(429), "무료 복귀"]
        self.free_ocr.ocr.return_value = "無料の結果"
        self.opener.open.side_effect = [completion("유료 번역"), completion("猫がいる")]

        with patch.object(backend.time, "monotonic", return_value=10) as clock:
            self.assertEqual(explainer.translate("無料"), "무료 번역")
            self.opener.open.assert_not_called()
            self.assertEqual(explainer.translate("有料"), "유료 번역")
            self.assertEqual(ocr.ocr(self.image), "猫がいる")
            self.free_ocr.ocr.assert_not_called()
            clock.return_value = 10 + backend.FREE_KEY_COOLDOWN_SEC + 1
            self.assertEqual(explainer.translate("復帰"), "무료 복귀")
            self.assertEqual(ocr.ocr(self.image), "無料の結果")
        self.assertEqual(self.opener.open.call_count, 2)
        self.assertNotIn("response_format", self.payload(0))
        image_content = self.payload(1)["messages"][-1]["content"][-1]
        self.assertTrue(image_content["image_url"]["url"].startswith("data:image/webp;base64,"))

    def test_ocr_auth_failure_switches_explainer_for_process_lifetime(self):
        explainer = backend.build_explainer()
        ocr = vision.build_vision_ocr()
        self.free_ocr.ocr.side_effect = GeminiError(
            400, details={"error": {"details": [{"reason": "API_KEY_INVALID"}]}}
        )
        self.opener.open.side_effect = [completion("猫がいる"), completion(SCENE)]

        self.assertEqual(ocr.ocr(self.image), "猫がいる")
        self.assertTrue(self.state.free_permanently_dead)
        scene = explainer.analyze_text("猫がいる")
        self.assertEqual(scene.translation, "고양이가 있다")
        self.free.analyze_text.assert_not_called()
        self.assertEqual(self.payload()["response_format"], {"type": "json_object"})

    def test_unrelated_errors_and_empty_response_do_not_switch(self):
        explainer = backend.build_explainer()
        for error in (GeminiError(400, details={"error": {"details": "invalid"}}), GeminiError(404),
                      ValueError("429 appeared in local input")):
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.free.translate.side_effect = error
                explainer.translate("猫がいる")
        self.free.analyze_image.return_value = backend.SceneAnalysis()
        self.assertEqual(explainer.analyze_image(self.image).sentence, "")
        self.opener.open.assert_not_called()
        self.assertFalse(self.state.free_permanently_dead)
        self.assertEqual(self.state.free_blocked_until, 0)

    def test_refinement_skips_timeout_but_uses_luna_for_quota(self):
        explainer = backend.build_explainer()
        items = [("猫", "猫がいる")]
        self.free.refine_words_batch.side_effect = [TimeoutError(), GeminiError(429)]
        with self.assertRaises(TimeoutError):
            explainer.refine_words_batch(items)
        self.opener.open.assert_not_called()
        self.opener.open.return_value = completion('{"猫":{"jlpt":"N5","meaning":"고양이"}}')
        refined = explainer.refine_words_batch(items)
        self.assertEqual(refined["猫"].jlpt, "N5")
        self.assertEqual(self.payload()["response_format"], {"type": "json_object"})

    def test_cancelled_capture_never_starts_luna(self):
        explainer = backend.build_explainer()
        ocr = vision.build_vision_ocr()
        cancelled = False

        def fail_after_cancel(*_args, **_kwargs):
            nonlocal cancelled
            cancelled = True
            raise GeminiError(429)

        self.free.analyze_text.side_effect = fail_after_cancel
        with self.assertRaises(GeminiError):
            explainer.analyze_text("猫がいる", is_cancelled=lambda: cancelled)
        self.assertEqual(self.state.free_blocked_until, 0)

        self.state.free_permanently_dead = True
        self.assertEqual(ocr.ocr(self.image, is_cancelled=lambda: cancelled), "")
        self.assertEqual(explainer.prefetch_explanations("猫がいる", [], is_cancelled=lambda: cancelled), {})
        self.opener.open.assert_not_called()

    def test_stream_partial_switch_does_not_mix_providers(self):
        explainer = backend.build_explainer()

        def free_stream(_image, on_partial=None, *, is_cancelled=None):
            on_partial("犬がいる", "개가 있다")
            raise GeminiError(429)

        self.free.analyze_image_stream.side_effect = free_stream
        self.opener.open.return_value = stream('{"sentence":"猫がいる",', '"translation":"고양이가 있다","words":[]}')
        partial = Mock()
        result = explainer.analyze_image_stream(self.image, on_partial=partial)
        self.assertEqual(result.translation, "고양이가 있다")
        self.assertEqual([call.args for call in partial.call_args_list], [
            ("犬がいる", "개가 있다"), ("猫がいる", "고양이가 있다")
        ])
        self.assertTrue(self.payload()["stream"])
        self.assertEqual(self.payload()["response_format"], {"type": "json_object"})
        self.opener.open.assert_called_once()

    def test_luna_error_surfaces_once_and_vision_cache_blocks_duplicate_charge(self):
        explainer = backend.build_explainer()
        self.free.analyze_image.side_effect = GeminiError(503)
        for streaming in (False, True):
            for code in (400, 429, 307):
                with self.subTest(code=code, streaming=streaming):
                    self.opener.open.reset_mock()
                    self.opener.open.side_effect = urllib.error.HTTPError(
                        "https://api.openai.com/v1/chat/completions", code, "synthetic", {}, None
                    )
                    with self.assertRaises(urllib.error.HTTPError):
                        if streaming:
                            explainer.analyze_image_stream(self.image, on_partial=Mock())
                        else:
                            explainer.analyze_image(self.image)
                    self.opener.open.assert_called_once()
                    self.payload()
        self.opener.open.reset_mock(side_effect=True)
        self.opener.open.return_value = completion(SCENE)
        self.assertEqual(explainer.analyze_image(self.image).translation, "고양이가 있다")
        self.assertEqual(explainer.analyze_image(self.image).translation, "고양이가 있다")
        self.opener.open.assert_called_once()
        self.assertEqual(self.payload()["response_format"], {"type": "json_object"})

    def test_empty_incomplete_and_cancelled_streams_are_not_retried_or_cached(self):
        self.state.free_permanently_dead = True
        explainer = backend.build_explainer()
        for reply in (stream(), stream(SCENE, finish_reason=None), stream(SCENE, finish_reason="length")):
            with self.subTest(reply=reply):
                self.opener.open.reset_mock()
                self.opener.open.return_value = reply
                result = explainer.analyze_image_stream(self.image, on_partial=Mock())
                self.assertEqual(result.sentence, "")
                self.opener.open.assert_called_once()
                self.assertTrue(reply.closed)

        cancelled = False

        def cancel(_sent, _trans):
            nonlocal cancelled
            cancelled = True

        self.opener.open.reset_mock()
        reply = stream(SCENE)
        self.opener.open.return_value = reply
        result = explainer.analyze_image_stream(self.image, on_partial=cancel, is_cancelled=lambda: cancelled)
        self.assertTrue(reply.closed)
        self.assertEqual(result.sentence, "")
        self.opener.open.assert_called_once()

        self.opener.open.reset_mock()
        self.opener.open.return_value = stream(SCENE)
        result = explainer.analyze_image_stream(self.image, on_partial=Mock())
        self.assertEqual(result.sentence, "猫がいる")
        self.opener.open.assert_called_once()
