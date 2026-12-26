import inspect
from abc import ABC, abstractmethod


class OcrEngine(ABC):
    """OCR 백엔드 공통 인터페이스. 구현체는 ocr() 하나만 채우면 교체 가능."""

    @abstractmethod
    def ocr(self, image) -> str:
        """image: 파일 경로(str) 또는 PIL.Image -> 인식된 텍스트(str)."""
        ...


def call_ocr(engine, image, *, is_cancelled=None) -> str:
    """엔진이 is_cancelled 를 명시적으로 지원할 때만 전달해 하위 호환성을 유지한다."""
    if engine is None or (is_cancelled is not None and is_cancelled()):
        return ""
    fn = engine.ocr
    if is_cancelled is not None:
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        if "is_cancelled" in params:
            return fn(image, is_cancelled=is_cancelled) or ""
    return fn(image) or ""
