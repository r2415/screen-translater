"""비전 OCR — 캡처 이미지를 멀티모달 모델에 보내 모든 문장 전사.

원샷 모드(ONE_SHOT_MODE=true)에서는 llm.backend.Explainer.analyze_image() 가
OCR + 번역 + 단어 분해를 단 1회 호출로 수행하며,
단독 OCR(ocr.ocr(image))이 호출될 때는 이 모듈이 최적화된 WebP 이미지를 전송해
원문 텍스트만 빠르게 전사한다.
"""

from __future__ import annotations

import base64

from config import (
    LLM_TIMEOUT_MS,
    LUNA_MODEL,
    OPENAI_API_BASE_URL,
    ModelSelection,
    select_model,
)
from llm.backend import (
    encode_image_for_vision,
    openai_chat_payload,
    post_openai_chat,
    request_haiku,
    validate_openai_base_url,
)

from .base import OcrEngine

OCR_PROMPT = (
    "이미지에 보이는 일본어 텍스트를 한 글자도 빠짐없이 그대로 전사(transcribe)해줘.\n"
    "규칙:\n"
    "- 읽는 순서대로. 가로쓰기는 위→아래, 세로쓰기는 오른쪽 열→왼쪽 열.\n"
    "- 한 문장이 화면에서 여러 줄로 접혀 있으면 그 줄들은 띄지 말고 한 줄로 이어라.\n"
    "- 서로 다른 문장·말풍선만 줄바꿈(\\n) 하나로 구분하라. 한 말풍선=한 줄.\n"
    "- 후리가나(한자 위/옆의 작은 읽기 가나)는 빼고 본문만.\n"
    "- 번역·설명·로마자·따옴표·머리표 등 원문에 없는 건 절대 추가하지 마.\n"
    "- 일본어 원문 글자만 출력. 일본어 텍스트가 전혀 없으면 빈 출력."
)


class OpenAIVisionOcr(OcrEngine):
    """OpenAI Chat Completions를 이용한 비전 OCR."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        timeout_sec: float | None = None,
    ):
        self._api_key = api_key.strip()
        self._base_url = validate_openai_base_url(OPENAI_API_BASE_URL if base_url is None else base_url)
        self._model = model or LUNA_MODEL
        self._is_luna = self._model == LUNA_MODEL
        self._timeout = timeout_sec or (LLM_TIMEOUT_MS / 1000.0)

    def ocr(self, image, *, is_cancelled=None) -> str:
        if is_cancelled is not None and is_cancelled():
            return ""
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes or (is_cancelled is not None and is_cancelled()):
            return ""
        b64 = base64.b64encode(img_bytes).decode("ascii")
        payload = openai_chat_payload(
            self._model,
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": OCR_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                        },
                    ],
                }
            ],
            temperature=0.0,
        )
        if self._is_luna:
            if is_cancelled is not None and is_cancelled():
                return ""
            raw = post_openai_chat(
                self._base_url, self._api_key, payload, self._timeout, require_complete=True
            )
        else:
            raw = post_openai_chat(self._base_url, self._api_key, payload, self._timeout)
        if is_cancelled is not None and is_cancelled():
            return ""
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        return "\n".join(lines)


class HaikuVisionOcr(OcrEngine):
    def __init__(self, api_key: str):
        self._api_key = api_key

    def ocr(self, image, *, is_cancelled=None) -> str:
        if is_cancelled is not None and is_cancelled():
            return ""
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes:
            return ""
        raw = request_haiku(
            self._api_key, OCR_PROMPT, image=(img_bytes, mime_type), is_cancelled=is_cancelled
        )
        return "\n".join(line.strip() for line in raw.splitlines() if line.strip())


def build_vision_ocr(selection: ModelSelection | None = None) -> OcrEngine | None:
    selected = selection or select_model()
    if not selected.key:
        return None
    if selected.model == LUNA_MODEL:
        return OpenAIVisionOcr(selected.key)
    return HaikuVisionOcr(selected.key)
