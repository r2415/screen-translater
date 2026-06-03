"""주력 OCR 실패 시 폴백 엔진으로 넘기는 래퍼.

비전 OCR(네트워크)이 오프라인·할당량 소진·API 에러로 실패하면 manga-ocr 로 넘긴다.
폴백 엔진(manga-ocr, torch ~400MB)은 **실제로 실패가 날 때까지 로드하지 않는다** —
비전 키가 있는 정상 상황에선 무거운 모델을 안 띄워 startup 이 빠르다.
"""

from __future__ import annotations

import sys
from typing import Callable

from .base import OcrEngine


class OcrWithFallback(OcrEngine):
    def __init__(self, primary: OcrEngine, make_fallback: Callable[[], OcrEngine]):
        self._primary = primary
        self._make_fallback = make_fallback  # 지연 생성 팩토리 (호출 시 모델 로드)
        self._fallback: OcrEngine | None = None

    def ocr(self, image) -> str:
        try:
            return self._primary.ocr(image)
        except Exception as e:  # noqa: BLE001 — 비전 실패해도 폴백으로 인식 계속
            print(f"비전 OCR 실패 → manga-ocr 폴백: {e}", file=sys.stderr)
            if self._fallback is None:
                print("manga-ocr 로드 중 (폴백 최초 1회, 모델 다운로드)...", file=sys.stderr)
                self._fallback = self._make_fallback()
            return self._fallback.ocr(image)
