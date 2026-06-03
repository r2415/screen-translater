"""Gemini 비전 OCR — 캡처 이미지를 그대로 멀티모달 모델에 보내 모든 문장 전사.

manga-ocr 은 단일 텍스트 블록만 정확히 읽어 여러 줄/말풍선을 뭉갠다. 비전 모델은
레이아웃·읽는 순서·세로쓰기·후리가나를 스스로 처리하므로 '거의 모든 이미지에서
모든 문장' 인식에 강하다. 키가 있을 때 주력으로 쓰고, 실패 시 manga-ocr 로 폴백
(ocr.fallback.OcrWithFallback).

무료→유료 키 폴백은 llm.backend.GeminiKeyFallback 재사용 — 설명/번역과 같은
검증된 로직.
"""

from __future__ import annotations

import io
import os
import sys

from .base import OcrEngine

# 전사 전용 프롬프트. 번역·설명·말풍선 기호를 덧붙이지 않고 '원문 글자'만 받는다
# (하류 형태소 분석 fugashi 가 깨끗한 일본어 원문을 받아야 토큰화가 정확).
OCR_PROMPT = (
    "이미지에 보이는 일본어 텍스트를 한 글자도 빠짐없이 그대로 전사(transcribe)해줘.\n"
    "규칙:\n"
    "- 읽는 순서대로. 가로쓰기는 위→아래, 세로쓰기는 오른쪽 열→왼쪽 열.\n"
    "- 여러 줄·여러 열·여러 말풍선이어도 읽는 순서로 모두 이어서 출력.\n"
    "- 후리가나(한자 위/옆의 작은 읽기 가나)는 빼고 본문만.\n"
    "- 번역·설명·로마자·따옴표·머리표 등 원문에 없는 건 절대 추가하지 마.\n"
    "- 일본어 원문 글자만 출력. 일본어 텍스트가 전혀 없으면 빈 출력."
)


class GeminiVisionOcr(OcrEngine):
    """단일 Gemini 키로 이미지 → 텍스트. 키 폴백은 GeminiVisionFallbackOcr 가 감싼다."""

    def __init__(self, api_key: str, model: str | None = None):
        from google import genai

        self._client = genai.Client(api_key=api_key)
        # 비전 전용 모델 따로 지정 가능, 없으면 설명용과 같은 모델.
        self._model = (
            model
            or os.environ.get("GEMINI_VISION_MODEL")
            or os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
        )

    def ocr(self, image) -> str:
        from google.genai import types
        from PIL import Image as PILImage

        if isinstance(image, str):
            image = PILImage.open(image)
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="PNG")  # 무손실 PNG 로 전송 (글자 보존)
        part = types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")
        r = self._client.models.generate_content(
            model=self._model, contents=[part, OCR_PROMPT]
        )
        # 모델이 줄/열마다 넣은 줄바꿈 제거 → 연속 문자열(일본어는 띄어쓰기 없음).
        # 한 문장이 화면에서 줄바꿈된 경우 단어가 끊겨 형태소 분석이 깨지는 걸 막는다.
        return "".join(line.strip() for line in (r.text or "").splitlines() if line.strip())


class GeminiVisionFallbackOcr(OcrEngine):
    """무료키로 시도, 실패 시 유료키로 영구 전환 (설명기와 같은 GeminiKeyFallback)."""

    def __init__(self, free: GeminiVisionOcr, paid: GeminiVisionOcr):
        from llm.backend import GeminiKeyFallback

        self._fb = GeminiKeyFallback(free, paid)

    def ocr(self, image) -> str:
        return self._fb.run(lambda b: b.ocr(image))


def build_vision_ocr() -> OcrEngine | None:
    """환경변수의 Gemini 키로 비전 OCR 구성. 키 하나도 없으면 None.

    무료·유료 둘 다 있으면 폴백 엔진, 하나면 단독. 각 초기화를 try 로 감싸
    SDK 미설치/초기화 실패해도 startup 이 안 죽는다(→ manga-ocr 로 폴백).
    """

    def _make(key):
        if not key:
            return None
        try:
            return GeminiVisionOcr(key)
        except Exception as e:  # noqa: BLE001
            print(f"Gemini 비전 OCR 초기화 실패: {e}", file=sys.stderr)
            return None

    free = _make(os.environ.get("GEMINI_API_KEY"))
    paid = _make(os.environ.get("GEMINI_API_KEY_PAID"))
    if free and paid:
        return GeminiVisionFallbackOcr(free, paid)
    return free or paid
