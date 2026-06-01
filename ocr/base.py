from abc import ABC, abstractmethod


class OcrEngine(ABC):
    """OCR 백엔드 공통 인터페이스. 구현체는 ocr() 하나만 채우면 교체 가능."""

    @abstractmethod
    def ocr(self, image) -> str:
        """image: 파일 경로(str) 또는 PIL.Image -> 인식된 텍스트(str)."""
        ...
