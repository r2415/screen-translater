"""GPT-6 Luna fallback regression tests with mocked provider responses."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from llm import backend
from ocr import vision

_REAL_GEMINI_EXPLAINER = backend.GeminiExplainer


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


SCENE = '{"sentence":"猫がいる","translation":"고양이가 있다","words":[]}'


class TestLunaFallback(unittest.TestCase):
    def setUp(self):
        self.env = {
            "LLM_BACKEND": "auto",
            "GEMINI_API_KEY": "free-key",
            "GEMINI_API_KEY_PAID": "gemini-paid-key",
            "OPENAI_FALLBACK_API_KEY": " luna-key ",
            "OPENAI_API_KEY": "compat-key",
            "OPENAI_BASE_URL": "https://compat.example/v1",
            "OPENAI_MODEL": "compat-model",
        }
        self.enterContext(patch.dict(os.environ, self.env))
        self.state = backend._SharedKeyState()
        self.enterContext(patch.object(backend, "SHARED_GEMINI_KEY_STATE", self.state))
        self.enterContext(patch.object(vision, "SHARED_GEMINI_KEY_STATE", self.state))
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

    def payload(self, call=-1, *, expected_temperature=None, expected_max_tokens=None):
        request = self.opener.open.call_args_list[call].args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer luna-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertIn("temperature", payload)
        self.assertIn("max_completion_tokens", payload)
        if expected_temperature is not None:
            self.assertEqual(payload["temperature"], expected_temperature)
        if expected_max_tokens is not None:
            self.assertEqual(payload["max_completion_tokens"], expected_max_tokens)
        return payload

    def test_openai_chat_payload_sets_luna_limits_and_preserves_compat(self):
        luna = backend.openai_chat_payload(
            "gpt-6-luna",
            [],
            temperature=0.2,
            luna_fallback=True,
            max_completion_tokens=backend.LUNA_SCENE_MAX_COMPLETION_TOKENS,
            response_format=backend.LUNA_SCENE_RESPONSE_FORMAT,
        )
        self.assertEqual(luna["temperature"], 0.2)
        self.assertEqual(luna["reasoning_effort"], "none")
        self.assertEqual(luna["max_completion_tokens"], backend.LUNA_SCENE_MAX_COMPLETION_TOKENS)
        self.assertEqual(luna["response_format"], backend.LUNA_SCENE_RESPONSE_FORMAT)

        compat = backend.openai_chat_payload(
            "compat-model",
            [],
            temperature=0.2,
            luna_fallback=False,
            max_completion_tokens=backend.LUNA_SCENE_MAX_COMPLETION_TOKENS,
            response_format=backend.LUNA_SCENE_RESPONSE_FORMAT,
        )
        self.assertEqual(compat["temperature"], 0.2)
        self.assertNotIn("reasoning_effort", compat)
        self.assertNotIn("max_completion_tokens", compat)
        self.assertNotIn("response_format", compat)

    def test_compat_provider_keeps_json_object_for_scene_requests(self):
        compat = backend.OpenAICompatExplainer(
            api_key="compat-key",
            base_url="https://compat.example/v1",
            model="compat-model",
            luna_fallback=False,
        )
        self.opener.open.side_effect = [
            completion(SCENE),
            completion(SCENE),
            stream(SCENE),
        ]

        stream_image = Image.new("RGB", (64, 64), "white")
        self.assertEqual(compat.analyze_text("猫がいる").translation, "고양이가 있다")
        self.assertEqual(compat.analyze_image(self.image).translation, "고양이가 있다")
        self.assertEqual(
            compat.analyze_image_stream(stream_image, on_partial=Mock()).translation,
            "고양이가 있다",
        )
        self.assertEqual(self.opener.open.call_count, 3)
        for call in self.opener.open.call_args_list:
            payload = json.loads(call.args[0].data)
            self.assertEqual(payload["model"], "compat-model")
            self.assertNotIn("reasoning_effort", payload)
            self.assertNotIn("max_completion_tokens", payload)
            self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_factory_selection(self):
        for build, make_gemini, matcher, compat_cls in (
            (
                backend.build_explainer, self.make_explainer,
                backend.GeminiFallbackExplainer, backend.OpenAICompatExplainer,
            ),
            (vision.build_vision_ocr, self.make_ocr, vision.GeminiVisionFallbackOcr, vision.OpenAIVisionOcr),
        ):
            with self.subTest(factory=build.__name__):
                make_gemini.reset_mock()
                luna = build()
                self.assertIsInstance(luna, matcher)
                self.assertIsInstance(luna._fb._paid, compat_cls)
                self.assertIs(luna._fb._state, self.state)
                make_gemini.assert_called_once_with("free-key")

                with patch.dict(os.environ, {"LLM_BACKEND": "openai"}):
                    compat = build()
                    self.assertIsInstance(compat, compat_cls)
                    self.assertEqual(compat._api_key, "compat-key")
                    self.assertEqual(compat._model, "compat-model")
                    self.assertEqual(compat._base_url, "https://compat.example/v1")

                with patch.dict(os.environ, {"LLM_BACKEND": "gemini"}):
                    legacy = build()
                    self.assertIsInstance(legacy, matcher)
                    self.assertNotIsInstance(legacy._fb._paid, compat_cls)

                with patch.dict(os.environ, {"OPENAI_FALLBACK_API_KEY": "  "}):
                    legacy = build()
                    self.assertIsInstance(legacy._fb._free, matcher)
                    self.assertEqual(legacy._fb._paid._api_key, "compat-key")

                with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GEMINI_API_KEY_PAID": ""}):
                    self.assertEqual(build()._api_key, "compat-key")

                def make_without_free(key):
                    if key == "free-key":
                        raise ImportError("synthetic Gemini initialization failure")
                    return self.free

                with patch.object(make_gemini, "side_effect", make_without_free):
                    old_path = build()
                    self.assertIsInstance(old_path, matcher)
                    self.assertEqual(old_path._fb._paid._api_key, "compat-key")
        self.opener.open.assert_not_called()

    def test_blank_backend_uses_luna_in_both_factories(self):
        for value in ("", "  "):
            with self.subTest(value=value), patch.dict(os.environ, {"LLM_BACKEND": value}):
                self.assertTrue(backend.build_explainer()._fb._luna_fallback)
                self.assertTrue(vision.build_vision_ocr()._fb._luna_fallback)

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
        self.assertNotIn(
            "response_format",
            self.payload(
                0,
                expected_temperature=0.2,
                expected_max_tokens=backend.LUNA_TEXT_MAX_COMPLETION_TOKENS,
            ),
        )
        ocr_payload = self.payload(
            1,
            expected_temperature=0.0,
            expected_max_tokens=backend.LUNA_TEXT_MAX_COMPLETION_TOKENS,
        )
        image_content = ocr_payload["messages"][-1]["content"][-1]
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
        self.assertEqual(
            self.payload(
                expected_temperature=0.2,
                expected_max_tokens=backend.LUNA_SCENE_MAX_COMPLETION_TOKENS,
            )["response_format"],
            backend.LUNA_SCENE_RESPONSE_FORMAT,
        )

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
        self.assertEqual(backend.LUNA_REFINE_MAX_COMPLETION_TOKENS, 8192)
        self.assertEqual(
            self.payload(
                expected_temperature=0.2,
                expected_max_tokens=backend.LUNA_REFINE_MAX_COMPLETION_TOKENS,
            )["response_format"],
            {"type": "json_object"},
        )

    def test_compat_provider_refinement_omits_luna_max_completion_tokens(self):
        compat = backend.OpenAICompatExplainer(
            api_key="compat-key",
            base_url="https://compat.example/v1",
            model="compat-model",
            luna_fallback=False,
        )
        self.opener.open.return_value = completion('{"猫":{"jlpt":"N5","meaning":"고양이"}}')
        refined = compat.refine_words_batch([("猫", "猫がいる")])
        self.assertEqual(refined["猫"].jlpt, "N5")
        payload = json.loads(self.opener.open.call_args.args[0].data)
        self.assertEqual(payload["model"], "compat-model")
        self.assertNotIn("reasoning_effort", payload)
        self.assertNotIn("max_completion_tokens", payload)
        self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_refinement_preserves_two_arg_call_text_llm_mock(self):
        explainer = backend.OpenAICompatExplainer(api_key="luna-key", luna_fallback=True)
        explainer._call_text_llm = (
            lambda prompt, json_mode=False: '{"猫":{"jlpt":"N5","meaning":"고양이"}}'
        )
        refined = explainer.refine_words_batch([("猫", "猫がいる")])
        self.assertEqual(refined["猫"].jlpt, "N5")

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
        self.assertEqual(
            self.payload(
                expected_temperature=0.2,
                expected_max_tokens=backend.LUNA_SCENE_MAX_COMPLETION_TOKENS,
            )["response_format"],
            backend.LUNA_SCENE_RESPONSE_FORMAT,
        )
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
        self.assertEqual(
            self.payload(
                expected_temperature=0.2,
                expected_max_tokens=backend.LUNA_SCENE_MAX_COMPLETION_TOKENS,
            )["response_format"],
            backend.LUNA_SCENE_RESPONSE_FORMAT,
        )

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

    def test_refinement_raises_response_truncated_error_on_length_and_distinguishes_refusal(self):
        items = [("猫", "猫がいる")]
        luna = backend.OpenAICompatExplainer(api_key="luna-key", luna_fallback=True)
        self.opener.open.return_value = completion('{"猫":{"jlpt":"N5","meaning":"고', finish_reason="length")
        with self.assertRaises(backend.ResponseTruncatedError):
            luna.refine_words_batch(items)

        refusal_envelope = {
            "choices": [
                {
                    "message": {
                        "content": '{"猫":{"jlpt":"N5","meaning":"고양이"}}',
                        "refusal": "policy",
                    },
                    "finish_reason": "stop",
                }
            ]
        }
        self.opener.open.return_value = io.BytesIO(
            json.dumps(refusal_envelope, ensure_ascii=False).encode("utf-8")
        )
        self.assertEqual(luna.refine_words_batch(items), {})

        self.opener.open.return_value = completion(
            '{"猫":{"jlpt":"N5","meaning":"고양이"}}', finish_reason="content_filter"
        )
        self.assertEqual(luna.refine_words_batch(items), {})

        compat = backend.OpenAICompatExplainer(
            api_key="compat-key",
            base_url="https://compat.example/v1",
            model="compat-model",
            luna_fallback=False,
        )
        self.opener.open.return_value = completion('{"猫":{"jlpt":"N5","meaning":"고', finish_reason="length")
        with self.assertRaises(backend.ResponseTruncatedError):
            compat.refine_words_batch(items)

    def test_non_refine_luna_calls_still_return_empty_on_length_truncation(self):
        explainer = backend.OpenAICompatExplainer(api_key="luna-key", luna_fallback=True)
        ocr = vision.OpenAIVisionOcr(api_key="luna-key", luna_fallback=True)
        for label, call, expected in (
            ("translate", lambda: explainer.translate("猫"), ""),
            (
                "analyze_text",
                lambda: explainer.analyze_text("猫がいる"),
                backend.SceneAnalysis(sentence="猫がいる"),
            ),
            ("analyze_image", lambda: explainer.analyze_image(self.image), backend.SceneAnalysis()),
            ("ocr", lambda: ocr.ocr(self.image), ""),
        ):
            with self.subTest(call=label):
                self.opener.open.return_value = completion(SCENE, finish_reason="length")
                self.assertEqual(call(), expected)

    def test_gemini_refinement_truncation_raises_without_fallback_or_non_json_retry(self):
        mock_google = Mock()
        mock_genai = Mock()
        mock_google.genai = mock_genai
        with patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai}):
            gemini = _REAL_GEMINI_EXPLAINER(api_key="free-key")
            gemini._client.models.generate_content.return_value = SimpleNamespace(
                text='{"猫":{"jlpt":"N5"',
                candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")],
            )
            with self.assertRaises(backend.ResponseTruncatedError):
                gemini.refine_words_batch([("猫", "猫がいる")])
            self.assertEqual(gemini._client.models.generate_content.call_count, 1)

            for luna_fallback in (True, False):
                with self.subTest(luna_fallback=luna_fallback):
                    paid = Mock(spec=backend.Explainer)
                    state = backend._SharedKeyState()
                    fb = backend.GeminiFallbackExplainer(
                        gemini, paid, shared_state=state, luna_fallback=luna_fallback
                    )
                    with self.assertRaises(backend.ResponseTruncatedError):
                        fb.refine_words_batch([("猫", "猫がいる")])
                    paid.refine_words_batch.assert_not_called()
                    self.assertEqual(state.free_blocked_until, 0.0)
                    self.assertFalse(state.free_permanently_dead)
