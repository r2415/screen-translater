"""비전 OCR — 캡처 이미지를 멀티모달 모델(Gemini 3.5 Flash-Lite / OpenAI 호환)에 보내 모든 문장 전사.

원샷 모드(ONE_SHOT_MODE=true)에서는 llm.backend.Explainer.analyze_image() 가
OCR + 번역 + 단어 분해를 단 1회 호출로 수행하며,
단독 OCR(ocr.ocr(image))이 호출될 때는 이 모듈이 최적화된 WebP 이미지를 전송해
원문 텍스트만 빠르게 전사한다.
"""

from __future__ import annotations

import base64
import os
import sys

from config import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_TIMEOUT_MS,
    LUNA_FALLBACK_MODEL,
    OPENAI_API_BASE_URL,
    _env_int,
    get_llm_backend,
    get_luna_fallback_key,
    get_openai_model,
    get_openai_timeout_ms,
)
from llm.backend import (
    OPENAI_TEXT_MAX_COMPLETION_TOKENS,
    SHARED_GEMINI_KEY_STATE,
    GeminiKeyFallback,
    encode_image_for_vision,
    openai_chat_payload,
    post_openai_chat,
    validate_openai_base_url,
)

from .base import OcrEngine, call_ocr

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


class GeminiVisionOcr(OcrEngine):
    """단일 Gemini 키로 이미지 → 텍스트. 키 폴백은 GeminiVisionFallbackOcr 가 감싼다."""

    def __init__(self, api_key: str, model: str | None = None):
        from google import genai
        from google.genai import types

        timeout_ms = _env_int("GEMINI_VISION_TIMEOUT_MS", GEMINI_TIMEOUT_MS)
        self._client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=timeout_ms)
        )
        self._model = (
            model
            or os.environ.get("GEMINI_VISION_MODEL", "").strip()
            or os.environ.get("GEMINI_MODEL", "").strip()
            or DEFAULT_GEMINI_MODEL
        )

    def ocr(self, image, *, is_cancelled=None) -> str:
        from google.genai import types

        if is_cancelled is not None and is_cancelled():
            return ""
        img_bytes, mime_type = encode_image_for_vision(image)
        if not img_bytes or (is_cancelled is not None and is_cancelled()):
            return ""
        part = types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
        r = self._client.models.generate_content(
            model=self._model, contents=[part, OCR_PROMPT]
        )
        lines = [ln.strip() for ln in (r.text or "").splitlines() if ln.strip()]
        return "\n".join(lines)


class OpenAIVisionOcr(OcrEngine):
    """OpenAI 호환 멀티모달 API(gpt-5.4-nano, Groq qwen/qwen3.8-27b 등)를 이용한 비전 OCR."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        timeout_sec: float | None = None,
        *,
        luna_fallback: bool = False,
    ):
        self._api_key = api_key.strip()
        self._luna_fallback = luna_fallback
        if luna_fallback:
            self._base_url = OPENAI_API_BASE_URL
            self._model = LUNA_FALLBACK_MODEL
        else:
            self._base_url = validate_openai_base_url(
                base_url or os.environ.get("OPENAI_BASE_URL", OPENAI_API_BASE_URL)
            )
            self._model = (model or "").strip() or get_openai_model()
        self._timeout = (
            float(timeout_sec)
            if (timeout_sec is not None and timeout_sec > 0)
            else (get_openai_timeout_ms() / 1000.0)
        )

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
            luna_fallback=self._luna_fallback,
            max_completion_tokens=OPENAI_TEXT_MAX_COMPLETION_TOKENS,
        )
        if self._luna_fallback:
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


class GeminiVisionFallbackOcr(OcrEngine):
    """무료키로 시도, 실패 시 쿨다운 동안 유료/보조 키로 전환 (GeminiKeyFallback 공유)."""

    def __init__(
        self, free: OcrEngine, paid: OcrEngine, shared_state=None, *, luna_fallback: bool = False
    ):
        self._fb = GeminiKeyFallback(
            free, paid, shared_state=shared_state, luna_fallback=luna_fallback
        )

    def ocr(self, image, *, is_cancelled=None) -> str:
        if is_cancelled is not None and is_cancelled():
            return ""
        res = self._fb.run(
            lambda b: call_ocr(b, image, is_cancelled=is_cancelled),
            is_cancelled=is_cancelled,
        )
        return res or ""


def build_vision_ocr() -> OcrEngine | None:
    """환경변수의 Gemini 또는 OpenAI 호환 키로 비전 OCR 구성. 키가 하나도 없으면 None."""

    def _make_gemini(key: str | None) -> GeminiVisionOcr | None:
        if not key or not key.strip():
            return None
        try:
            return GeminiVisionOcr(key.strip())
        except Exception as e:  # noqa: BLE001
            print(f"Gemini 비전 OCR 초기화 실패: {e}", file=sys.stderr)
            return None

    def _make_openai(key: str | None) -> OpenAIVisionOcr | None:
        if not key or not key.strip():
            return None
        try:
            return OpenAIVisionOcr(key.strip())
        except Exception as e:  # noqa: BLE001
            print(f"OpenAI 호환 비전 OCR 초기화 실패: {e}", file=sys.stderr)
            return None

    backend_pref = get_llm_backend()
    free = _make_gemini(os.environ.get("GEMINI_API_KEY"))
    if free is not None and (luna_key := get_luna_fallback_key(backend_pref)):
        return GeminiVisionFallbackOcr(
            free,
            OpenAIVisionOcr(luna_key, luna_fallback=True),
            shared_state=SHARED_GEMINI_KEY_STATE,
            luna_fallback=True,
        )
    paid = _make_gemini(os.environ.get("GEMINI_API_KEY_PAID"))
    gemini_ocr: OcrEngine | None = (
        GeminiVisionFallbackOcr(free, paid, shared_state=SHARED_GEMINI_KEY_STATE)
        if (free and paid)
        else (free or paid)
    )
    openai_ocr = _make_openai(os.environ.get("OPENAI_API_KEY"))

    if backend_pref == "openai":
        return openai_ocr or gemini_ocr
    if backend_pref == "gemini":
        return gemini_ocr or openai_ocr
    if gemini_ocr and openai_ocr:
        return GeminiVisionFallbackOcr(gemini_ocr, openai_ocr)
    return gemini_ocr or openai_ocr
