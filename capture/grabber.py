"""화면 영역 캡처. DXcam 우선, 실패 시 mss 폴백.

좌표는 모두 물리 픽셀(physical px) 기준 (left, top, right, bottom).
"""

from __future__ import annotations

from PIL import Image


class ScreenGrabber:
    def __init__(self) -> None:
        self._cam = None  # dxcam 카메라 (지연 생성, 재사용)
        self._dxcam_ok = True

    def _grab_dxcam(self, l: int, t: int, r: int, b: int) -> Image.Image | None:
        try:
            if self._cam is None:
                import dxcam

                self._cam = dxcam.create(output_color="RGB")
            if self._cam is None:
                return None
            # dxcam 은 변화 없으면 None 반환 → 몇 번 재시도
            for _ in range(3):
                frame = self._cam.grab(region=(l, t, r, b))
                if frame is not None:
                    return Image.fromarray(frame)
            return None
        except Exception:
            self._dxcam_ok = False
            return None

    @staticmethod
    def _grab_mss(l: int, t: int, r: int, b: int) -> Image.Image:
        import mss

        with mss.mss() as sct:
            raw = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def grab(self, left: int, top: int, right: int, bottom: int) -> Image.Image:
        """주어진 물리픽셀 영역을 PIL.Image(RGB)로 반환."""
        if self._dxcam_ok:
            img = self._grab_dxcam(left, top, right, bottom)
            if img is not None:
                return img
        return self._grab_mss(left, top, right, bottom)
