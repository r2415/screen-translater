"""Luna and Haiku request and stream regression tests."""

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


class TestSelectedModel(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "OPENAI_API_KEY": " luna-key ", "ANTHROPIC_API_KEY": " haiku-key ",
        }, clear=True))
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

    def test_haiku_uses_messages_for_stream_ocr_and_refinement(self):
        with patch.dict(os.environ, {"PAID_LLM_MODEL": "claude-haiku-5-5"}):
            explainer = backend.build_explainer()
            ocr = vision.build_vision_ocr()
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
        with self.assertRaisesRegex(ConnectionError, "message_stop"):
            explainer.analyze_image_stream(self.image, on_partial=Mock())
        partial = Mock()
        self.assertEqual(explainer.analyze_image_stream(
            self.image, on_partial=partial, is_cancelled=lambda: partial.called
        ).sentence, "")
        self.assertTrue(truncated.closed)
        self.assertTrue(cancelled.closed)
        self.assertEqual(explainer.analyze_image_stream(self.image, on_partial=Mock()).sentence, "猫がいる")
        self.assertEqual(self.opener.open.call_count, 3)

    def test_luna_error_surfaces_once_and_vision_cache_blocks_duplicate_charge(self):
        explainer = backend.build_explainer()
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
        explainer = backend.build_explainer()
        truncated = stream(SCENE, finish_reason=None)
        self.opener.open.return_value = truncated
        with self.assertRaisesRegex(ConnectionError, "DONE"):
            explainer.analyze_image_stream(self.image, on_partial=Mock())
        self.opener.open.assert_called_once()
        self.assertTrue(truncated.closed)
        for reply in (stream(), stream(SCENE, finish_reason="length")):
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

    def test_luna_direct_and_factory_requests_use_same_options(self):
        for explainer, ocr in (
            (backend.OpenAICompatExplainer("luna-key"), vision.OpenAIVisionOcr("luna-key")),
            (backend.build_explainer(), vision.build_vision_ocr()),
        ):
            self.opener.open.reset_mock()
            self.opener.open.side_effect = [completion("猫"), completion("고양이"), completion(SCENE, "length")]
            self.assertEqual(ocr.ocr(self.image), "猫")
            self.assertEqual(explainer.translate("猫"), "고양이")
            self.assertEqual(explainer.analyze_image(self.image).sentence, "")
            for index in range(3):
                self.payload(index)
