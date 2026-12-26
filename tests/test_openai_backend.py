"""First-class OpenAI (GPT-6 Luna default) backend contract tests."""

from __future__ import annotations

import http.client
import io
import json
import os
import unittest
import urllib.error
from unittest.mock import Mock, patch

from PIL import Image

import config
from llm import backend
from morph.tokenizer import Morpheme
from ocr import vision

SCENE_JSON = '{"sentence":"猫がいる","translation":"고양이가 있다","words":[]}'


def _completion(content: str, finish_reason: str = "stop", *, refusal: str | None = None):
    msg: dict[str, object] = {"content": content}
    if refusal is not None:
        msg["refusal"] = refusal
    envelope = {"choices": [{"message": msg, "finish_reason": finish_reason}]}
    return io.BytesIO(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))


def _stream(
    *chunks: str,
    finish_reason: str | None = "stop",
    done: bool = True,
    refusal: str | None = None,
):
    choices: list[dict[str, object]] = [{"delta": {"content": part}} for part in chunks]
    if refusal is not None:
        choices.append({"delta": {"refusal": refusal}})
    if finish_reason is not None:
        choices.append({"delta": {}, "finish_reason": finish_reason})
    lines = [
        f"data: {json.dumps({'choices': [choice]}, ensure_ascii=False)}\n\n"
        for choice in choices
    ]
    if done:
        lines.append("data: [DONE]\n\n")
    return io.BytesIO("".join(lines).encode("utf-8"))


class TestOpenAIConfigHelpers(unittest.TestCase):
    def test_config_openai_helpers_and_defaults(self):
        self.assertEqual(config.DEFAULT_OPENAI_MODEL, "gpt-6-luna")
        self.assertEqual(config.DEFAULT_OPENAI_TIMEOUT_MS, 30000)

        self.assertEqual(config.get_openai_api_key({"OPENAI_API_KEY": " sk-x "}), "sk-x")
        self.assertEqual(config.get_openai_api_key({"OPENAI_API_KEY": "   "}), "")
        self.assertEqual(config.get_openai_api_key({}), "")

        self.assertEqual(config.get_openai_model({"OPENAI_MODEL": " gpt-6-mini "}), "gpt-6-mini")
        self.assertEqual(config.get_openai_model({"OPENAI_MODEL": "  "}), "gpt-6-luna")
        self.assertEqual(config.get_openai_model({}), "gpt-6-luna")

        self.assertEqual(config.get_openai_timeout_ms({"OPENAI_TIMEOUT_MS": "12000"}), 12000)
        self.assertEqual(
            config.get_openai_timeout_ms({"GEMINI_VISION_TIMEOUT_MS": "5000"}),
            30000,
        )
        for bad in ("", "  ", "abc", "0", "-500"):
            with self.subTest(raw=bad):
                self.assertEqual(config.get_openai_timeout_ms({"OPENAI_TIMEOUT_MS": bad}), 30000)

        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": " env-key ",
                "OPENAI_MODEL": " env-model ",
                "OPENAI_TIMEOUT_MS": "45000",
            },
        ):
            self.assertEqual(config.get_openai_api_key(), "env-key")
            self.assertEqual(config.get_openai_model(), "env-model")
            self.assertEqual(config.get_openai_timeout_ms(), 45000)

    def test_config_legacy_env_warning(self):
        self.assertEqual(config.get_legacy_env_warning({}), "")
        self.assertEqual(
            config.get_legacy_env_warning(
                {
                    "OPENAI_API_KEY": "sk-live",
                    "GEMINI_API_KEY": "g",
                    "OPENAI_FALLBACK_API_KEY": "f",
                }
            ),
            "",
        )
        self.assertEqual(
            config.get_legacy_env_warning(
                {
                    "OPENAI_API_KEY": "  ",
                    "OPENAI_FALLBACK_API_KEY": "  ",
                    "GEMINI_API_KEY": "",
                }
            ),
            "",
        )

        w_fb = config.get_legacy_env_warning({"OPENAI_FALLBACK_API_KEY": "sk-old"})
        self.assertIn("OPENAI_FALLBACK_API_KEY", w_fb)
        self.assertIn("OPENAI_API_KEY", w_fb)

        w_gem = config.get_legacy_env_warning({"GEMINI_API_KEY": "AIza-old"})
        self.assertIn("GEMINI_API_KEY", w_gem)
        self.assertIn("OPENAI_API_KEY", w_gem)

        w_paid = config.get_legacy_env_warning({"GEMINI_API_KEY_PAID": "AIza-paid"})
        self.assertIn("GEMINI_API_KEY_PAID", w_paid)
        self.assertIn("OPENAI_API_KEY", w_paid)

        w_both = config.get_legacy_env_warning(
            {"OPENAI_FALLBACK_API_KEY": "sk-old", "GEMINI_API_KEY": "AIza-old"}
        )
        self.assertIn("OPENAI_FALLBACK_API_KEY", w_both)
        self.assertIn("GEMINI_API_KEY", w_both)
        self.assertIn("OPENAI_API_KEY", w_both)

        with patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "", "GEMINI_API_KEY": "AIza-env"},
            clear=True,
        ):
            w_env = config.get_legacy_env_warning()
            self.assertIn("GEMINI_API_KEY", w_env)
            self.assertIn("OPENAI_API_KEY", w_env)


class TestLegacyRemovalAndFactories(unittest.TestCase):
    def test_removed_legacy_symbols_absent(self):
        removed_config = (
            "get_llm_backend",
            "LLM_BACKEND",
            "get_luna_fallback_key",
            "DEFAULT_GEMINI_MODEL",
            "GEMINI_MODEL",
            "GEMINI_VISION_MODEL",
            "GEMINI_TIMEOUT_MS",
            "FREE_KEY_COOLDOWN_SEC",
            "LUNA_FALLBACK_MODEL",
            "OPENAI_BASE_URL",
        )
        for name in removed_config:
            with self.subTest(module="config", name=name):
                self.assertFalse(hasattr(config, name))

        removed_backend = (
            "GeminiExplainer",
            "OpenAICompatExplainer",
            "GeminiKeyFallback",
            "GeminiFallbackExplainer",
            "_SharedKeyState",
            "SHARED_GEMINI_KEY_STATE",
            "_is_gemini_truncated",
            "_gemini_luna_fallback_reason",
            "LUNA_SCENE_MAX_COMPLETION_TOKENS",
            "LUNA_TEXT_MAX_COMPLETION_TOKENS",
            "LUNA_REFINE_MAX_COMPLETION_TOKENS",
            "LUNA_SCENE_RESPONSE_FORMAT",
        )
        for name in removed_backend:
            with self.subTest(module="llm.backend", name=name):
                self.assertFalse(hasattr(backend, name))

        removed_vision = (
            "GeminiVisionOcr",
            "GeminiVisionFallbackOcr",
        )
        for name in removed_vision:
            with self.subTest(module="ocr.vision", name=name):
                self.assertFalse(hasattr(vision, name))

        with self.assertRaises(TypeError):
            backend.openai_chat_payload("gpt-6-luna", [], temperature=0.2, luna_fallback=False)
        with self.assertRaises(TypeError):
            vision.OpenAIVisionOcr("k", luna_fallback=False)

    def test_factories_use_openai_api_key_only(self):
        base_env = {
            "OPENAI_API_KEY": " sk-live ",
            "GEMINI_API_KEY": "g-free",
            "GEMINI_API_KEY_PAID": "g-paid",
            "OPENAI_FALLBACK_API_KEY": "sk-old",
            "LLM_BACKEND": "gemini",
            "OPENAI_BASE_URL": "https://evil.example/v1",
            "OPENAI_MODEL": "",
        }
        for build, expected_cls in (
            (backend.build_explainer, backend.OpenAIExplainer),
            (vision.build_vision_ocr, vision.OpenAIVisionOcr),
        ):
            with self.subTest(factory=build.__name__):
                with patch.dict(os.environ, base_env, clear=True):
                    obj = build()
                    self.assertIsInstance(obj, expected_cls)
                    self.assertEqual(obj._api_key, "sk-live")
                    self.assertEqual(obj._base_url, "https://api.openai.com/v1")
                    self.assertEqual(obj._model, "gpt-6-luna")

                with patch.dict(
                    os.environ, {**base_env, "OPENAI_MODEL": "gpt-6-mini"}, clear=True
                ):
                    obj = build()
                    self.assertIsInstance(obj, expected_cls)
                    self.assertEqual(obj._model, "gpt-6-mini")

                for missing_key in ("", "   "):
                    with patch.dict(
                        os.environ, {**base_env, "OPENAI_API_KEY": missing_key}, clear=True
                    ):
                        self.assertIsNone(build())
                no_key_env = {k: v for k, v in base_env.items() if k != "OPENAI_API_KEY"}
                with patch.dict(os.environ, no_key_env, clear=True):
                    self.assertIsNone(build())

    def test_error_classifiers_for_openai_and_stdlib(self):
        def http_err(code: int, msg: str = "err") -> urllib.error.HTTPError:
            return urllib.error.HTTPError(
                "https://api.openai.com/v1/chat/completions", code, msg, {}, None
            )

        for err in (
            http_err(401, "Unauthorized"),
            http_err(403, "Forbidden"),
            RuntimeError("401 API_KEY_INVALID"),
            RuntimeError("invalid_api_key"),
            RuntimeError("Unauthorized"),
        ):
            with self.subTest(classifier="auth_true", err=err):
                self.assertTrue(backend._is_auth_error(err))

        for err in (
            http_err(400),
            http_err(404),
            http_err(429),
            http_err(500),
            TimeoutError(),
            ValueError("bad"),
        ):
            with self.subTest(classifier="auth_false", err=err):
                self.assertFalse(backend._is_auth_error(err))

        for err in (
            http_err(429, "Too Many Requests"),
            RuntimeError("rate_limit_exceeded"),
            RuntimeError("insufficient_quota"),
        ):
            with self.subTest(classifier="quota_true", err=err):
                self.assertTrue(backend._is_quota_error(err))

        for err in (http_err(400), http_err(401), http_err(500), TimeoutError()):
            with self.subTest(classifier="quota_false", err=err):
                self.assertFalse(backend._is_quota_error(err))

        for err in (
            http_err(408),
            http_err(500),
            http_err(502),
            http_err(503),
            http_err(504),
            TimeoutError(),
            ConnectionError(),
            urllib.error.URLError("dns"),
            http.client.IncompleteRead(b""),
        ):
            with self.subTest(classifier="network_true", err=err):
                self.assertTrue(backend._is_timeout_or_network_error(err))

        for err in (
            http_err(400),
            http_err(401),
            http_err(403),
            http_err(404),
            http_err(429),
            ValueError("bad"),
        ):
            with self.subTest(classifier="network_false", err=err):
                self.assertFalse(backend._is_timeout_or_network_error(err))


class TestOpenAIExplainerContract(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (32, 32), "white")

    def test_openai_explainer_endpoint_security_and_timeout_guards(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_BASE_URL": "https://evil.example/v1",
                "GEMINI_VISION_TIMEOUT_MS": "5000",
                "OPENAI_MODEL": "gpt-6-custom",
                "OPENAI_TIMEOUT_MS": "12000",
            },
        ):
            explainer = backend.OpenAIExplainer(api_key=" k ")
            self.assertEqual(explainer._api_key, "k")
            self.assertEqual(explainer._base_url, "https://api.openai.com/v1")
            self.assertEqual(explainer._model, "gpt-6-custom")
            self.assertEqual(explainer._timeout, 12.0)

            with self.assertRaises(ValueError):
                backend.OpenAIExplainer(api_key="k", base_url="")
            with self.assertRaises(ValueError):
                backend.OpenAIExplainer(api_key="k", base_url="http://example.com/v1")

            loopback = backend.OpenAIExplainer(api_key="k", base_url="http://127.0.0.1:11434/v1")
            self.assertEqual(loopback._base_url, "http://127.0.0.1:11434/v1")

            self.assertEqual(backend.OpenAIExplainer(api_key="k", timeout_sec=0)._timeout, 12.0)
            self.assertEqual(backend.OpenAIExplainer(api_key="k", timeout_sec=-1)._timeout, 12.0)

    def test_openai_explainer_payload_contracts_all_paths(self):
        default_pl = backend.openai_chat_payload(
            "gpt-6-luna", [], temperature=0.2, max_completion_tokens=2048
        )
        self.assertEqual(default_pl["reasoning_effort"], "none")
        self.assertEqual(default_pl["max_completion_tokens"], 2048)

        explainer = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        words = [Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞")]

        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            opener.open.side_effect = [
                _completion("고양이"),
                _completion("[핵심] 고양이"),
                _completion('{"猫": "고양이"}'),
                _completion(SCENE_JSON),
                _completion(SCENE_JSON),
                _stream(SCENE_JSON),
                _completion('{"猫": {"jlpt": "N5", "meaning": "고양이"}}'),
            ]
            self.assertEqual(explainer.translate("猫"), "고양이")
            self.assertEqual(explainer.explain_detail("猫", "猫がいる"), "[핵심] 고양이")
            self.assertEqual(explainer.prefetch_explanations("猫がいる", words), {"猫": "고양이"})
            self.assertEqual(explainer.analyze_text("猫がいる").translation, "고양이가 있다")
            self.assertEqual(
                explainer.analyze_image(Image.new("RGB", (32, 32), "white")).translation,
                "고양이가 있다",
            )
            self.assertEqual(
                explainer.analyze_image_stream(
                    Image.new("RGB", (48, 48), "white"), on_partial=Mock()
                ).translation,
                "고양이가 있다",
            )
            self.assertEqual(explainer.refine_words_batch([("猫", "猫がいる")])["猫"].jlpt, "N5")

            payloads = [json.loads(c.args[0].data) for c in opener.open.call_args_list]

        expected = [
            (2048, None),
            (2048, None),
            (4096, {"type": "json_object"}),
            (4096, backend.SCENE_RESPONSE_FORMAT),
            (4096, backend.SCENE_RESPONSE_FORMAT),
            (4096, backend.SCENE_RESPONSE_FORMAT),
            (8192, {"type": "json_object"}),
        ]
        self.assertEqual(len(payloads), len(expected))
        for pl, (max_tok, resp_fmt) in zip(payloads, expected):
            self.assertEqual(pl["temperature"], 0.2)
            self.assertEqual(pl["reasoning_effort"], "none")
            self.assertEqual(pl["max_completion_tokens"], max_tok)
            if resp_fmt is None:
                self.assertNotIn("response_format", pl)
            else:
                self.assertEqual(pl["response_format"], resp_fmt)

        # Verify refusal + stop returns "" (require_complete=True on all non-stream calls)
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            opener.open.return_value = _completion("should drop", refusal="policy")
            self.assertEqual(explainer.translate("犬"), "")

        seen_kwargs: list[dict] = []
        real_post = backend.post_openai_chat

        def _spy_post(*args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return real_post(*args, **kwargs)

        with (
            patch.object(backend, "post_openai_chat", side_effect=_spy_post),
            patch.object(backend, "_OPENAI_URL_OPENER") as opener,
        ):
            opener.open.side_effect = [
                _completion("강아지"),
                _completion("[핵심] 개"),
                _completion('{"犬": "개"}'),
                _completion('{"sentence":"犬がいる","translation":"개가 있다","words":[]}'),
                _completion('{"sentence":"犬がいる","translation":"개가 있다","words":[]}'),
                _completion('{"犬": {"jlpt": "N5", "meaning": "개"}}'),
            ]
            explainer.translate("犬だ")
            explainer.explain_detail("犬", "犬がいる")
            explainer.prefetch_explanations(
                "犬がいる", [Morpheme(surface="犬", lemma="犬", reading="いぬ", pos="名詞")]
            )
            explainer.analyze_text("犬がいる")
            explainer.analyze_image(Image.new("RGB", (40, 40), "black"))
            explainer.refine_words_batch([("犬", "犬がいる")])

        self.assertEqual(len(seen_kwargs), 6)
        self.assertTrue(all(kw.get("require_complete") is True for kw in seen_kwargs))

    def test_openai_explainer_stream_and_error_guards(self):
        explainer = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            for streaming in (False, True):
                for code in (400, 429):
                    with self.subTest(streaming=streaming, code=code):
                        opener.open.reset_mock()
                        opener.open.side_effect = urllib.error.HTTPError(
                            "https://api.openai.com/v1/chat/completions",
                            code,
                            "synthetic",
                            {},
                            None,
                        )
                        with self.assertRaises(urllib.error.HTTPError):
                            if streaming:
                                explainer.analyze_image_stream(self.image, on_partial=Mock())
                            else:
                                explainer.analyze_image(self.image)
                        self.assertEqual(opener.open.call_count, 1)

            bad_streams = [
                lambda: _stream(),
                lambda: _stream(SCENE_JSON, done=False),
                lambda: _stream(SCENE_JSON, finish_reason="length"),
                lambda: _stream(SCENE_JSON, refusal="policy"),
            ]
            for idx, make_reply in enumerate(bad_streams):
                with self.subTest(bad_stream=idx):
                    attempt_expl = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
                    bad_reply = make_reply()
                    opener.open.reset_mock(side_effect=True)
                    opener.open.side_effect = [bad_reply, _stream(SCENE_JSON)]
                    first = attempt_expl.analyze_image_stream(self.image, on_partial=Mock())
                    self.assertEqual(first, backend.SceneAnalysis())
                    self.assertTrue(bad_reply.closed)
                    self.assertEqual(opener.open.call_count, 1)
                    # Verify bad stream was not cached on the same explainer instance.
                    second = attempt_expl.analyze_image_stream(self.image, on_partial=Mock())
                    self.assertEqual(second.sentence, "猫がいる")
                    self.assertEqual(opener.open.call_count, 2)

            # Cancel inside on_partial returns empty, closes stream, and does not cache.
            cancel_expl = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
            cancelled = False

            def _cancel(_s: str, _t: str):
                nonlocal cancelled
                cancelled = True

            cancel_reply = _stream(SCENE_JSON)
            opener.open.reset_mock(side_effect=True)
            opener.open.side_effect = [cancel_reply, _stream(SCENE_JSON)]
            res = cancel_expl.analyze_image_stream(
                self.image, on_partial=_cancel, is_cancelled=lambda: cancelled
            )
            self.assertEqual(res, backend.SceneAnalysis())
            self.assertTrue(cancel_reply.closed)
            self.assertEqual(
                cancel_expl.analyze_image_stream(self.image, on_partial=Mock()).sentence,
                "猫がいる",
            )
            self.assertEqual(opener.open.call_count, 2)

    def test_error_surfaces_once_and_vision_cache_blocks_duplicate_charge(self):
        explainer = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            for streaming in (False, True):
                for code in (400, 429, 307):
                    with self.subTest(code=code, streaming=streaming):
                        opener.open.reset_mock()
                        opener.open.side_effect = urllib.error.HTTPError(
                            "https://api.openai.com/v1/chat/completions",
                            code,
                            "synthetic",
                            {},
                            None,
                        )
                        with self.assertRaises(urllib.error.HTTPError):
                            if streaming:
                                explainer.analyze_image_stream(self.image, on_partial=Mock())
                            else:
                                explainer.analyze_image(self.image)
                        opener.open.assert_called_once()

            opener.open.reset_mock(side_effect=True)
            opener.open.return_value = _completion(SCENE_JSON)
            self.assertEqual(explainer.analyze_image(self.image).translation, "고양이가 있다")
            self.assertEqual(explainer.analyze_image(self.image).translation, "고양이가 있다")
            opener.open.assert_called_once()
            payload = json.loads(opener.open.call_args.args[0].data)
            self.assertEqual(payload["temperature"], 0.2)
            self.assertEqual(payload["reasoning_effort"], "none")
            self.assertEqual(
                payload["max_completion_tokens"], backend.OPENAI_SCENE_MAX_COMPLETION_TOKENS
            )
            self.assertEqual(payload["response_format"], backend.SCENE_RESPONSE_FORMAT)

    def test_non_refine_calls_return_empty_on_length_truncation(self):
        explainer = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        ocr = vision.OpenAIVisionOcr(api_key="sk-test", model="gpt-6-luna")
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            for label, call, expected in (
                ("translate", lambda: explainer.translate("猫"), ""),
                (
                    "analyze_text",
                    lambda: explainer.analyze_text("猫がいる"),
                    backend.SceneAnalysis(sentence="猫がいる"),
                ),
                (
                    "analyze_image",
                    lambda: explainer.analyze_image(self.image),
                    backend.SceneAnalysis(),
                ),
                ("ocr", lambda: ocr.ocr(self.image), ""),
            ):
                with self.subTest(call=label):
                    opener.open.return_value = _completion(SCENE_JSON, finish_reason="length")
                    self.assertEqual(call(), expected)

    def test_pre_cancelled_calls_skip_network(self):
        explainer = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        ocr = vision.OpenAIVisionOcr(api_key="sk-test", model="gpt-6-luna")
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            self.assertEqual(
                explainer.analyze_text("猫がいる", is_cancelled=lambda: True),
                backend.SceneAnalysis(),
            )
            self.assertEqual(
                explainer.analyze_image(self.image, is_cancelled=lambda: True),
                backend.SceneAnalysis(),
            )
            self.assertEqual(
                explainer.analyze_image_stream(
                    self.image, on_partial=Mock(), is_cancelled=lambda: True
                ),
                backend.SceneAnalysis(),
            )
            self.assertEqual(
                explainer.prefetch_explanations("猫がいる", [], is_cancelled=lambda: True),
                {},
            )
            self.assertEqual(ocr.ocr(self.image, is_cancelled=lambda: True), "")
            opener.open.assert_not_called()

    def test_openai_explainer_refinement_truncation_and_refusal(self):
        explainer = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
        items = [("猫", "猫がいる")]
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            opener.open.return_value = _completion('{"猫":{"jlpt":"N5","meaning":"고', "length")
            with self.assertRaises(backend.ResponseTruncatedError):
                explainer.refine_words_batch(items)

            opener.open.return_value = _completion(
                '{"猫":{"jlpt":"N5","meaning":"고양이"}}', refusal="policy"
            )
            self.assertEqual(explainer.refine_words_batch(items), {})

            opener.open.return_value = _completion(
                '{"猫":{"jlpt":"N5","meaning":"고양이"}}', "content_filter"
            )
            self.assertEqual(explainer.refine_words_batch(items), {})

            for err in (
                TimeoutError("timed out"),
                urllib.error.HTTPError(
                    "https://api.openai.com/v1/chat/completions", 401, "Unauthorized", {}, None
                ),
                urllib.error.HTTPError(
                    "https://api.openai.com/v1/chat/completions", 429, "Rate limited", {}, None
                ),
            ):
                with self.subTest(err=err):
                    opener.open.side_effect = err
                    with self.assertRaises(type(err)):
                        explainer.refine_words_batch(items)

    def test_openai_explainer_preserves_instance_mock_hooks(self):
        expl_chat = backend.OpenAIExplainer(api_key="k", model="m")
        expl_chat._chat = Mock(
            side_effect=[
                "고양이 설명",
                SCENE_JSON,
                SCENE_JSON,
                SCENE_JSON,
                '{"猫":{"jlpt":"N5","meaning":"고양이"}}',
            ]
        )
        self.assertEqual(expl_chat.explain("猫", "猫がいる"), "고양이 설명")
        self.assertEqual(expl_chat.analyze_text("猫がいる").translation, "고양이가 있다")
        self.assertEqual(expl_chat.analyze_image(self.image).translation, "고양이가 있다")
        self.assertEqual(
            expl_chat.analyze_image_stream(
                Image.new("RGB", (40, 40), "white"), on_partial=Mock()
            ).translation,
            "고양이가 있다",
        )
        self.assertEqual(expl_chat.refine_words_batch([("猫", "猫がいる")])["猫"].jlpt, "N5")

        expl_llm = backend.OpenAIExplainer(api_key="k", model="m")
        expl_llm._call_text_llm = (
            lambda prompt, json_mode=False: '{"猫":{"jlpt":"N5","meaning":"고양이"}}'
            if "정제된 사전식" in prompt
            else (
                SCENE_JSON
                if "sentence" in prompt
                else '{"猫":"고양이"}'
            )
        )
        words = [Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞")]
        self.assertEqual(expl_llm.prefetch_explanations("猫がいる", words), {"猫": "고양이"})
        self.assertEqual(expl_llm.analyze_text("猫がいる").translation, "고양이가 있다")
        self.assertEqual(expl_llm.refine_words_batch([("猫", "猫がいる")])["猫"].jlpt, "N5")


class TestOpenAIVisionOcrPromotion(unittest.TestCase):
    def test_openai_vision_ocr_uses_promoted_model_timeout_and_tokens(self):
        with patch.dict(
            os.environ,
            {
                "GEMINI_VISION_TIMEOUT_MS": "5000",
                "OPENAI_TIMEOUT_MS": "14000",
                "OPENAI_BASE_URL": "https://compat.example/v1",
                "OPENAI_MODEL": "  ",
            },
        ):
            ocr = vision.OpenAIVisionOcr("k")
            self.assertEqual(ocr._base_url, "https://api.openai.com/v1")
            self.assertEqual(ocr._model, "gpt-6-luna")
            self.assertEqual(ocr._timeout, 14.0)
            self.assertEqual(vision.OpenAIVisionOcr("k", timeout_sec=0)._timeout, 14.0)
            self.assertEqual(vision.OpenAIVisionOcr("k", timeout_sec=-2)._timeout, 14.0)

            with self.assertRaises(ValueError):
                vision.OpenAIVisionOcr("k", base_url="")
            with self.assertRaises(ValueError):
                vision.OpenAIVisionOcr("k", base_url="http://example.com/v1")
            loopback = vision.OpenAIVisionOcr("k", base_url="http://127.0.0.1:11434/v1")
            self.assertEqual(loopback._base_url, "http://127.0.0.1:11434/v1")

        with patch.dict(os.environ, {"OPENAI_MODEL": "gpt-6-alt"}):
            self.assertEqual(vision.OpenAIVisionOcr("k")._model, "gpt-6-alt")

        image = Image.new("RGB", (32, 32), "white")
        ocr = vision.OpenAIVisionOcr("k")
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            opener.open.return_value = _completion("猫がいる")
            self.assertEqual(ocr.ocr(image), "猫がいる")
            req = opener.open.call_args.args[0]
            self.assertEqual(req.full_url, "https://api.openai.com/v1/chat/completions")
            self.assertEqual(req.get_header("Authorization"), "Bearer k")
            payload = json.loads(req.data)

            opener.open.return_value = _completion("猫がいる", refusal="policy")
            self.assertEqual(ocr.ocr(image), "")

            opener.open.return_value = _completion("猫がいる", finish_reason="length")
            self.assertEqual(ocr.ocr(image), "")

        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertEqual(payload["temperature"], 0.0)
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertEqual(payload["max_completion_tokens"], 2048)
        image_content = payload["messages"][-1]["content"][-1]
        self.assertTrue(image_content["image_url"]["url"].startswith("data:image/webp;base64,"))
