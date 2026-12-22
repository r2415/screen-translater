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
from collections.abc import Callable
from dataclasses import dataclass

from llm.backend import is_remote_failure

from .base import OcrEngine, call_ocr

# 주력/폴백 일시 실패 후 이 시간(초) 동안은 재시도를 유예.
_PRIMARY_RETRY_SEC = 60.0


@dataclass
class CaptureState:
    remote_failed: bool = False


class OcrWithFallback(OcrEngine):
    def __init__(
        self,
        primary: OcrEngine | None,
        make_fallback: Callable[[], OcrEngine],
        retry_sec: float = _PRIMARY_RETRY_SEC,
        fallback_retry_sec: float = _PRIMARY_RETRY_SEC,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._primary = primary
        self._make_fallback = make_fallback  # 지연 생성 팩토리 (호출 시 모델 로드)
        self._fallback: OcrEngine | None = None
        self._fallback_dead = False          # ImportError 등 영구 불가 시 세션 내 포기
        self._retry_sec = retry_sec
        self._fallback_retry_sec = fallback_retry_sec
        self._clock = clock
        self._primary_blocked_until = 0.0    # monotonic 시각; 그 전까진 주력 건너뜀
        self._fallback_blocked_until = 0.0   # 일시적 폴백 초기화 장애 재시도 쿨다운

    def ocr(self, image, *, is_cancelled=None, state: CaptureState | None = None) -> str:
        if is_cancelled is not None and is_cancelled():
            return ""
        # 1) 주력(비전). 최근에 실패했으면 쿨다운 동안 건너뜀.
        if (
            self._primary is not None
            and not (state and state.remote_failed)
            and self._clock() >= self._primary_blocked_until
        ):
            try:
                text = call_ocr(self._primary, image, is_cancelled=is_cancelled)
            except Exception as e:  # noqa: BLE001 — 비전 실패해도 폴백으로 인식 계속
                if is_cancelled is not None and is_cancelled():
                    return ""
                if state and is_remote_failure(e):
                    state.remote_failed = True
                print(f"비전 OCR 실패 → manga-ocr 폴백: {e}", file=sys.stderr)
                self._primary_blocked_until = self._clock() + self._retry_sec
            else:
                if is_cancelled is not None and is_cancelled():
                    return ""
                if text.strip():
                    return text
                # HTTP 200 인데 빈 결과(안전필터 차단·오탐 등)는 예외가 안 난다.
                # 주력이 죽은 건 아니니 쿨다운은 안 걸고, 폴백으로 한 번 더 시도.
                print("비전 OCR 빈 결과 → manga-ocr 폴백 시도", file=sys.stderr)

        if is_cancelled is not None and is_cancelled():
            return ""
        # 2) 폴백(manga-ocr). 최초 1회만 모델 로드.
        return self._fallback_ocr(image, is_cancelled=is_cancelled)

    def _fallback_ocr(self, image, *, is_cancelled=None) -> str:
        if self._fallback_dead:
            return ""
        if self._fallback is None:
            if self._clock() < self._fallback_blocked_until:
                return ""
            try:
                print("manga-ocr 로드 중 (폴백 최초 1회, 모델 다운로드)...", file=sys.stderr)
                self._fallback = self._make_fallback()
            except (ImportError, ModuleNotFoundError) as e:
                print(f"manga-ocr 폴백 미설치(영구 비활성): {e}", file=sys.stderr)
                self._fallback_dead = True
                return ""
            except Exception as e:  # noqa: BLE001
                print(
                    f"manga-ocr 폴백 초기화 일시 실패 ({int(self._fallback_retry_sec)}초 후 재시도): {e}",
                    file=sys.stderr,
                )
                self._fallback_blocked_until = self._clock() + self._fallback_retry_sec
                return ""
        if is_cancelled is not None and is_cancelled():
            return ""
        try:
            return call_ocr(self._fallback, image, is_cancelled=is_cancelled)
        except Exception as e:  # noqa: BLE001
            print(f"manga-ocr 폴백 실패: {e}", file=sys.stderr)
            return ""
