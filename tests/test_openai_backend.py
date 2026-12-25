"""First-class OpenAI (GPT-6 Luna default) backend contract tests."""

from __future__ import annotations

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
        self.assertEqual(config.LUNA_FALLBACK_MODEL, "gpt-6-luna")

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

        compat_pl = backend.openai_chat_payload(
            "compat-model",
            [],
            temperature=0.2,
            luna_fallback=False,
            max_completion_tokens=2048,
            response_format=backend.SCENE_RESPONSE_FORMAT,
        )
        self.assertNotIn("reasoning_effort", compat_pl)
        self.assertNotIn("max_completion_tokens", compat_pl)
        self.assertNotIn("response_format", compat_pl)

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
                    opener.open.reset_mock(side_effect=True)
                    opener.open.side_effect = [make_reply(), _stream(SCENE_JSON)]
                    first = explainer.analyze_image_stream(self.image, on_partial=Mock())
                    self.assertEqual(first, backend.SceneAnalysis())
                    self.assertEqual(opener.open.call_count, 1)
                    # Verify bad stream was not cached: a new instance or fresh image re-requests.
                    fresh_expl = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
                    second = fresh_expl.analyze_image_stream(self.image, on_partial=Mock())
                    self.assertEqual(second.sentence, "猫がいる")
                    self.assertEqual(opener.open.call_count, 2)

            # Confirm bad stream did not populate the same explainer's cache either.
            opener.open.reset_mock(side_effect=True)
            opener.open.side_effect = [_stream(), _stream(SCENE_JSON)]
            same_expl = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
            self.assertEqual(
                same_expl.analyze_image_stream(self.image, on_partial=Mock()),
                backend.SceneAnalysis(),
            )
            self.assertEqual(
                same_expl.analyze_image_stream(self.image, on_partial=Mock()).sentence,
                "猫がいる",
            )
            self.assertEqual(opener.open.call_count, 2)

            # Cancel inside on_partial returns empty and does not cache.
            cancel_expl = backend.OpenAIExplainer(api_key="sk-test", model="gpt-6-luna")
            cancelled = False

            def _cancel(_s: str, _t: str):
                nonlocal cancelled
                cancelled = True

            opener.open.reset_mock(side_effect=True)
            opener.open.side_effect = [_stream(SCENE_JSON), _stream(SCENE_JSON)]
            res = cancel_expl.analyze_image_stream(
                self.image, on_partial=_cancel, is_cancelled=lambda: cancelled
            )
            self.assertEqual(res, backend.SceneAnalysis())
            self.assertEqual(
                cancel_expl.analyze_image_stream(self.image, on_partial=Mock()).sentence,
                "猫がいる",
            )
            self.assertEqual(opener.open.call_count, 2)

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

    def test_compat_subclass_preserves_legacy_timeout_and_empty_base_url_error(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_BASE_URL": "https://compat.example/v1",
                "OPENAI_TIMEOUT_MS": "12000",
            },
        ):
            compat = backend.OpenAICompatExplainer("k", luna_fallback=False)
            self.assertEqual(compat._base_url, "https://compat.example/v1")
            self.assertEqual(compat._timeout, backend.GEMINI_TIMEOUT_MS / 1000.0)
            with self.assertRaises(ValueError):
                backend.OpenAICompatExplainer("k", base_url="", luna_fallback=False)

            recorded_call: list[tuple[tuple, dict]] = []

            def _fake_post(*args, **kwargs):
                recorded_call.append((args, kwargs))
                return "고양이"

            with patch.object(backend, "post_openai_chat", side_effect=_fake_post):
                self.assertEqual(compat.translate("猫"), "고양이")
            self.assertEqual(len(recorded_call), 1)
            self.assertEqual(len(recorded_call[0][0]), 4)
            self.assertEqual(recorded_call[0][1], {})

            luna = backend.OpenAICompatExplainer("k", luna_fallback=True)
            self.assertEqual(luna._base_url, "https://api.openai.com/v1")
            self.assertEqual(luna._model, "gpt-6-luna")
            self.assertEqual(luna._timeout, 12.0)
            with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
                opener.open.side_effect = urllib.error.HTTPError(
                    "https://api.openai.com/v1/chat/completions",
                    400,
                    "Bad Request",
                    {},
                    None,
                )
                with self.assertRaises(urllib.error.HTTPError):
                    luna.analyze_image_stream(self.image, on_partial=Mock())
                self.assertEqual(opener.open.call_count, 1)
                payload = json.loads(opener.open.call_args.args[0].data)
                self.assertEqual(payload["response_format"], backend.SCENE_RESPONSE_FORMAT)


class TestOpenAIVisionOcrPromotion(unittest.TestCase):
    def test_openai_vision_ocr_uses_promoted_model_timeout_and_tokens(self):
        with patch.dict(
            os.environ,
            {
                "GEMINI_VISION_TIMEOUT_MS": "5000",
                "OPENAI_TIMEOUT_MS": "14000",
                "OPENAI_MODEL": "  ",
            },
        ):
            ocr = vision.OpenAIVisionOcr("k")
            self.assertEqual(ocr._model, "gpt-6-luna")
            self.assertEqual(ocr._timeout, 14.0)
            self.assertEqual(vision.OpenAIVisionOcr("k", timeout_sec=0)._timeout, 14.0)
            self.assertEqual(vision.OpenAIVisionOcr("k", timeout_sec=-2)._timeout, 14.0)

        with patch.dict(os.environ, {"OPENAI_MODEL": "gpt-6-alt"}):
            self.assertEqual(vision.OpenAIVisionOcr("k")._model, "gpt-6-alt")

        with patch.dict(os.environ, {"OPENAI_BASE_URL": "https://compat.example/v1"}):
            compat_ocr = vision.OpenAIVisionOcr("k", luna_fallback=False)
            self.assertEqual(compat_ocr._base_url, "https://compat.example/v1")

        image = Image.new("RGB", (32, 32), "white")
        luna_ocr = vision.OpenAIVisionOcr("k", luna_fallback=True)
        with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
            opener.open.return_value = _completion("猫がいる")
            self.assertEqual(luna_ocr.ocr(image), "猫がいる")
            payload = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertEqual(payload["temperature"], 0.0)
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertEqual(payload["max_completion_tokens"], 2048)
