"""주력 OCR 실패·빈결과 시 폴백 엔진으로 넘기는 래퍼.

비전 OCR(네트워크)이 오프라인·할당량 소진·API 에러로 실패하거나, 성공해도 빈
결과(안전필터 차단·오탐)를 주면 manga-ocr 로 넘긴다.

폴백 엔진(manga-ocr, torch ~400MB)은 **실제로 필요할 때까지 로드하지 않는다** —
비전 키가 있는 정상 상황에선 무거운 모델을 안 띄워 startup 이 빠르다.

주력이 한 번 실패하면 짧은 쿨다운 동안은 주력을 건너뛴다 — 오프라인/죽은 키
세션에서 매 캡처마다 죽은 네트워크 왕복을 반복하지 않기 위함. 쿨다운이 지나면
다시 주력을 시도(일시 장애 회복 대비).
"""

from __future__ import annotations

import sys
import time
from typing import Callable

from .base import OcrEngine

# 주력 실패 후 이 시간(초) 동안은 폴백만 사용.
_PRIMARY_RETRY_SEC = 60.0


class OcrWithFallback(OcrEngine):
    def __init__(
        self,
        primary: OcrEngine,
        make_fallback: Callable[[], OcrEngine],
        retry_sec: float = _PRIMARY_RETRY_SEC,
    ):
        self._primary = primary
        self._make_fallback = make_fallback  # 지연 생성 팩토리 (호출 시 모델 로드)
        self._fallback: OcrEngine | None = None
        self._fallback_dead = False          # 폴백 생성 자체가 실패 → 세션 내 포기
        self._retry_sec = retry_sec
        self._primary_blocked_until = 0.0    # monotonic 시각; 그 전까진 주력 건너뜀

    def ocr(self, image) -> str:
        # 1) 주력(비전). 최근에 실패했으면 쿨다운 동안 건너뜀.
        if time.monotonic() >= self._primary_blocked_until:
            try:
                text = self._primary.ocr(image)
            except Exception as e:  # noqa: BLE001 — 비전 실패해도 폴백으로 인식 계속
                print(f"비전 OCR 실패 → manga-ocr 폴백: {e}", file=sys.stderr)
                self._primary_blocked_until = time.monotonic() + self._retry_sec
            else:
                if text.strip():
                    return text
                # HTTP 200 인데 빈 결과(안전필터 차단·오탐 등)는 예외가 안 난다.
                # 주력이 죽은 건 아니니 쿨다운은 안 걸고, 폴백으로 한 번 더 시도.
                print("비전 OCR 빈 결과 → manga-ocr 폴백 시도", file=sys.stderr)

        # 2) 폴백(manga-ocr). 최초 1회만 모델 로드.
        return self._fallback_ocr(image)

    def _fallback_ocr(self, image) -> str:
        if self._fallback_dead:
            return ""
        try:
            if self._fallback is None:
                print("manga-ocr 로드 중 (폴백 최초 1회, 모델 다운로드)...", file=sys.stderr)
                self._fallback = self._make_fallback()
            return self._fallback.ocr(image)
        except Exception as e:  # noqa: BLE001
            print(f"manga-ocr 폴백 실패: {e}", file=sys.stderr)
            # 생성 단계에서 실패(torch 없음·모델 다운로드 실패 등)면 재시도해도 또
            # 실패 → 세션 내 포기(매 캡처 400MB 재시도 방지). 모델은 떴는데 인식만
            # 실패한 경우엔 캐시 유지하고 다음에 재시도.
            if self._fallback is None:
                self._fallback_dead = True
            return ""
