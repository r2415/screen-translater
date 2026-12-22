"""Capture failures must not trigger further paid requests."""
import ssl
import urllib.error
from http.client import BadStatusLine, IncompleteRead
from io import BytesIO
from unittest.mock import MagicMock, Mock, patch

import pytest
from PIL import Image

from llm import backend
from ocr.fallback import CaptureState, OcrWithFallback
from ocr.vision import HaikuVisionOcr, OpenAIVisionOcr
from tests.test_luna_fallback import (
    SCENE,
    completion,
    haiku_message,
    haiku_stream,
    stream,
)


@pytest.mark.parametrize("code", [401, 403, 429, 500, 503, 529, None])
@pytest.mark.parametrize("one_shot", [True, False])
@pytest.mark.parametrize("client,vision", [
    (backend.OpenAICompatExplainer, OpenAIVisionOcr),
    (backend.HaikuExplainer, HaikuVisionOcr),
])
def test_remote_error_stops_capture(code, one_shot, client, vision):
    from main import _analyze_capture

    local = Mock()
    local.ocr.return_value = "猫"
    wrapped = OcrWithFallback(vision("key"), lambda: local, retry_sec=0)
    error = urllib.error.HTTPError("mock", code, "failure", {}, None) if code else TimeoutError()
    with patch.object(backend, "_open_json_request", side_effect=error) as send:
        for attempt in (1, 2):
            state = CaptureState()
            result = _analyze_capture(Image.new("RGB", (20, 20)), wrapped, client("key"),
                                      one_shot, on_partial=Mock(), state=state)
            assert result[0] == "猫"
            assert result[2] == ""
            assert state.remote_failed
            assert send.call_count == attempt


@pytest.mark.parametrize("client,vision,partial,message", [
    (backend.OpenAICompatExplainer, OpenAIVisionOcr, stream(SCENE, finish_reason=None), completion),
    (backend.HaikuExplainer, HaikuVisionOcr, haiku_stream(SCENE, complete=False), haiku_message),
    (backend.HaikuExplainer, HaikuVisionOcr, BytesIO(b'data: {"type":"content_block_del'), haiku_message),
    (backend.HaikuExplainer, HaikuVisionOcr, BytesIO(b'data: {"text":"\xe7\x8c'), haiku_message),
])
def test_stream_eof_stops_remote_capture(client, vision, partial, message):
    from main import _analyze_capture

    local = Mock()
    local.ocr.return_value = "猫"
    wrapped = OcrWithFallback(vision("test"), lambda: local, retry_sec=0)
    state = CaptureState()
    replies = [partial, message("猫"), message(SCENE)]
    with patch.object(backend, "_open_json_request", side_effect=replies) as send:
        result = _analyze_capture(Image.new("RGB", (20, 20)), wrapped, client("test"),
                                  True, on_partial=Mock(), state=state)
    assert send.call_count == 1
    assert state.remote_failed
    local.ocr.assert_called_once()
    assert result[0] == "猫"
    assert result[2] == ""


@pytest.mark.parametrize("failure_stage", ["stream", "ocr", "text"])
@pytest.mark.parametrize("client,vision,events,message", [
    (backend.OpenAICompatExplainer, OpenAIVisionOcr, stream, completion),
    (backend.HaikuExplainer, HaikuVisionOcr, haiku_stream, haiku_message),
])
@pytest.mark.parametrize("error", [TimeoutError, IncompleteRead, BadStatusLine, ssl.SSLEOFError])
def test_worker_never_prefetches_after_failure(failure_stage, client, vision, events, message, error):
    from main import CaptureCoordinator, _analyze_capture

    worker = Mock(req_id=1, _one_shot=True)
    worker.explainer = client("test")
    local = Mock()
    local.ocr.return_value = "猫"
    worker.ocr = OcrWithFallback(vision("test"), lambda: local, retry_sec=0)
    image = Image.new("RGB", (20, 20))

    replies = []
    if failure_stage != "stream":
        replies.append(events("bad json"))
    if failure_stage == "text":
        replies.append(message("猫"))
    broken = MagicMock()
    broken.__enter__.return_value = broken
    read = broken.__iter__ if failure_stage == "stream" else broken.read
    read.side_effect = IncompleteRead(b"partial", 100) if error is IncompleteRead else error("broken")
    replies.append(broken)
    with (
        patch.object(backend, "_open_json_request", side_effect=replies) as send,
        patch("main.needs_prefetch", return_value=True),
        patch("main.threading.Thread") as spawn,
    ):
        CaptureCoordinator._ocr_worker(worker, 1, image, None)
        worker.bridge.result.emit.assert_called_once()
        assert worker.bridge.result.emit.call_args.args[1] == "猫"
        assert send.call_count == len(replies)
        spawn.assert_not_called()
        assert local.ocr.call_count == (0 if failure_stage == "text" else 1)

        send.side_effect = [events(SCENE)]
        result = _analyze_capture(image, worker.ocr, worker.explainer, True, on_partial=Mock())
        assert result[0] == "猫がいる"
        assert send.call_count == len(replies) + 1
