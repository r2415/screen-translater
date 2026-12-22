"""OCR 패키지 — 엔진 선택 팩토리.

비전 키가 있으면 설정된 LLM으로 이미지의 일본어 문장을 전사하고,
실패 시 manga-ocr 로 폴백. 키가 없으면 manga-ocr 단독(완전 오프라인).
"""

from config import ModelSelection

from .base import OcrEngine


def build_ocr(verbose: bool = True, *, selection: ModelSelection | None = None) -> OcrEngine:
    from .fallback import OcrWithFallback
    from .manga import MangaOcrEngine
    from .vision import build_vision_ocr

    vision = build_vision_ocr(selection)
    if verbose:
        if vision is not None:
            print("OCR: 비전 LLM 사용 (manga-ocr 폴백은 실패 시 지연 로드)")
        else:
            print("OCR: 로컬 전용 (첫 캡처 시 manga-ocr 로드)")
    return OcrWithFallback(vision, MangaOcrEngine, retry_sec=0)
