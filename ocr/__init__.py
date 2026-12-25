"""OCR 패키지 — OpenAI GPT 비전 OCR 팩토리.

OPENAI_API_KEY가 있으면 OpenAI GPT 비전(기본 gpt-6-luna) 엔진을 반환하고,
키가 없으면 None을 반환한다(화면 캡처 번역 비활성 — 단어장/사전만 사용 가능).
"""

from __future__ import annotations

from .base import OcrEngine


def build_ocr(verbose: bool = True) -> OcrEngine | None:
    from .vision import build_vision_ocr

    vision = build_vision_ocr()
    if vision is not None:
        if verbose:
            model = getattr(vision, "_model", None)
            if not isinstance(model, str) or not model.strip():
                from config import get_openai_model

                model = get_openai_model()
            print(f"OCR: OpenAI GPT 비전({model.strip()})")
        return vision

    if verbose:
        print("OCR: OPENAI_API_KEY 미설정 (화면 캡처 번역 비활성 — 단어장/사전만 사용 가능)")
    return None
