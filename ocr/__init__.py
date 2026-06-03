"""OCR 패키지 — 엔진 선택 팩토리.

비전 키가 있으면 Gemini 비전을 주력으로(거의 모든 이미지에서 모든 문장 인식),
실패 시 manga-ocr 로 폴백. 키가 없으면 manga-ocr 단독(완전 오프라인).
"""

from .base import OcrEngine


def build_ocr(verbose: bool = True) -> OcrEngine:
    from .vision import build_vision_ocr

    vision = build_vision_ocr()
    if vision is not None:
        from .fallback import OcrWithFallback
        from .manga import MangaOcrEngine

        if verbose:
            print("OCR: Gemini 비전 주력 (manga-ocr 폴백은 실패 시 지연 로드)")
        # manga-ocr 은 람다 안에서만 생성 → 비전 정상이면 무거운 모델 안 띄움
        return OcrWithFallback(vision, lambda: MangaOcrEngine())

    from .manga import MangaOcrEngine

    if verbose:
        print("OCR: 비전 키 없음 → manga-ocr. 로드 중 (최초 1회 모델 다운로드)...")
    return MangaOcrEngine()
