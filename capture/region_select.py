"""화면 영역 선택 + 캡처 (Qt freeze-and-crop + Spotlight 하이라이트).

핫키 누르면:
1. 현재 커서가 위치한 모니터 화면을 통째로 grab(freeze)
2. 딤처리한 전체화면 오버레이를 띄우고 상단에 안내 배너 표시
3. 사용자가 드래그하는 영역 내부는 원본 밝기로 선명하게 표시(Spotlight)
4. 마우스를 떼면 물리 픽셀(DPR 보정)로 crop → (PIL.Image, 전역 QRect) 반환
"""

from __future__ import annotations

import os
import sys

from PIL import Image
from PySide6.QtCore import QEventLoop, QPoint, QRect, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QApplication, QWidget

_active_selector: RegionSelector | None = None


def cancel_active_selection() -> bool:
    """진행 중인 영역 선택기(RegionSelector)가 있으면 즉시 취소하고 True 반환."""
    sel = _active_selector
    if sel is None:
        return False
    sel.cancel()
    return True


def _force_foreground(widget) -> None:
    """Windows 포그라운드 잠금을 우회해 선택기에 키보드 포커스를 최선으로 부여한다."""
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    if not hasattr(widget, "winId"):
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hwnd = int(widget.winId())
        if not hwnd:
            return
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = (
            user32.GetWindowThreadProcessId(wintypes.HWND(fg), None)
            if fg
            else 0
        )
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            user32.BringWindowToTop(wintypes.HWND(hwnd))
            user32.SetForegroundWindow(wintypes.HWND(hwnd))
        finally:
            if attached:
                user32.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception:  # noqa: BLE001, S110
        pass


def _qimage_to_pil(qimg: QImage) -> Image.Image:
    qimg = qimg.convertToFormat(QImage.Format.Format_RGB888)
    w, h = qimg.width(), qimg.height()
    if w <= 0 or h <= 0:
        return Image.new("RGB", (1, 1))
    bpl = qimg.bytesPerLine()  # 행 패딩 포함 stride
    buf = bytes(qimg.constBits())[: bpl * h]
    return Image.frombuffer("RGB", (w, h), buf, "raw", "RGB", bpl, 1)


def _img_size_from_qimg(full_img: QImage | None) -> tuple[int, int]:
    """QImage 또는 테스트 스텁/MagicMock에서 안전하게 (width, height) 추출."""
    if full_img is None:
        return 0, 0
    rect_fn = getattr(full_img, "rect", None)
    if callable(rect_fn):
        try:
            r = rect_fn()
            rw, rh = r.width(), r.height()
            if isinstance(rw, (int, float)) and isinstance(rh, (int, float)):
                return int(rw), int(rh)
        except Exception:
            pass
    w = full_img.width() if hasattr(full_img, "width") else 0
    h = full_img.height() if hasattr(full_img, "height") else 0
    if isinstance(w, (int, float)) and isinstance(h, (int, float)):
        return int(w), int(h)
    return 0, 0


def compute_effective_dpr(screen_geo: QRect | None, full_img: QImage | None, fallback_dpr: float = 1.0) -> tuple[float, float]:
    """Windows 175~200% 비정수 HiDPI(2880×1800 등)에서 실제 픽셀 비율 (dpr_x, dpr_y) 계산.

    `QScreen.devicePixelRatio()` 가 반올림된 값을 돌려주는 경우에도 실제 grabWindow 비트맵 크기와
    논리 geometry 크기의 비율을 사용해 드래그 캡처/재캡처 좌표 어긋남을 방지한다.
    """
    fb = float(fallback_dpr) if fallback_dpr and fallback_dpr > 0 else 1.0
    if screen_geo is None or full_img is None:
        return fb, fb
    gw, gh = screen_geo.width(), screen_geo.height()
    iw, ih = _img_size_from_qimg(full_img)
    if not (isinstance(gw, (int, float)) and isinstance(gh, (int, float))):
        return fb, fb
    if gw <= 0 or gh <= 0 or iw <= 0 or ih <= 0:
        return fb, fb
    dpr_x = iw / float(gw)
    dpr_y = ih / float(gh)
    if dpr_x <= 0.1 or dpr_y <= 0.1:
        return fb, fb
    return dpr_x, dpr_y


def logical_to_physical_rect(
    local_x: int,
    local_y: int,
    width: int,
    height: int,
    dpr: float | tuple[float, float],
    max_w: int,
    max_h: int,
) -> QRect:
    """논리 좌표 사각형을 물리 픽셀 좌표로 정밀 변환하고 이미지 경계로 클램프."""
    if isinstance(dpr, tuple):
        dpr_x, dpr_y = float(dpr[0]), float(dpr[1])
    else:
        dpr_x = dpr_y = float(dpr) if dpr and dpr > 0 else 1.0
    x1 = int(round(local_x * dpr_x))
    y1 = int(round(local_y * dpr_y))
    x2 = int(round((local_x + width) * dpr_x))
    y2 = int(round((local_y + height) * dpr_y))
    x1 = max(0, min(x1, max_w))
    y1 = max(0, min(y1, max_h))
    x2 = max(x1, min(x2, max_w))
    y2 = max(y1, min(y2, max_h))
    return QRect(x1, y1, max(0, x2 - x1), max(0, y2 - y1))


class RegionSelector(QWidget):
    def __init__(self):
        super().__init__()
        self._screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._dpr = self._screen.devicePixelRatio() or 1.0
        self._full = self._screen.grabWindow(0)  # 화면 동결 (QPixmap)
        self._eff_dpr = compute_effective_dpr(
            self._screen.geometry(), self._full, self._dpr
        )

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(self._screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)

        self._origin = QPoint()
        self._current = QPoint()
        self._dragging = False
        self._finished = False
        self._keyboard_grabbed = False
        self._loop = QEventLoop()

        self.sel_rect: QRect | None = None        # 선택 영역 (전역 논리좌표 QRect)
        self.cropped_image: Image.Image | None = None  # 잘라낸 PIL.Image

    def _release_keyboard(self) -> None:
        if self._keyboard_grabbed:
            self._keyboard_grabbed = False
            if hasattr(self, "releaseKeyboard"):
                try:
                    self.releaseKeyboard()
                except Exception:  # noqa: BLE001, S110
                    pass

    def get_selection(self) -> QRect | None:
        """블로킹: 선택 끝날 때까지 로컬 이벤트 루프 돌고 전역 QRect(or None) 반환."""
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        _force_foreground(self)
        if hasattr(self, "grabKeyboard"):
            try:
                self.grabKeyboard()
                self._keyboard_grabbed = True
            except Exception:  # noqa: BLE001
                self._keyboard_grabbed = False
        try:
            self._loop.exec()
        finally:
            self._release_keyboard()
        return self.sel_rect

    def cancel(self) -> None:
        """외부(전역 ESC 등)에서 선택을 안전하게 취소한다."""
        self._finish(None, None)

    # --- paint: 동결 화면 + 딤 + 선택 영역 Spotlight ---
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(self.rect(), self._full)
        p.fillRect(self.rect(), QColor(10, 12, 18, 115))

        if self._dragging:
            r = QRect(self._origin, self._current).normalized().intersected(self.rect())
            if r.width() > 2 and r.height() > 2:
                # 선택 영역 내부는 어두운 딤을 걷어내고 원본 밝기로 그리기 (유효 DPR 반영)
                fw = self._full.width() if hasattr(self._full, "width") else 0
                fh = self._full.height() if hasattr(self._full, "height") else 0
                x1, y1, x2, y2 = logical_to_physical_rect(
                    r.x(), r.y(), r.width(), r.height(), self._eff_dpr, fw, fh
                )
                src_rect = QRect(x1, y1, max(0, x2 - x1), max(0, y2 - y1))
                p.drawPixmap(r, self._full, src_rect)
                pen = QPen(QColor(110, 175, 255, 240), 2)
                p.setPen(pen)
                p.drawRect(r.adjusted(0, 0, -1, -1))
        else:
            # 드래그 시작 전 안내 배너
            banner_w, banner_h = 420, 40
            bx = (self.width() - banner_w) // 2
            by = 32
            banner_rect = QRect(bx, by, banner_w, banner_h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(22, 25, 34, 215))
            p.drawRoundedRect(banner_rect, 10, 10)
            p.setPen(QColor(230, 236, 248))
            p.setFont(QFont("Malgun Gothic", 11))
            p.drawText(
                banner_rect,
                Qt.AlignmentFlag.AlignCenter,
                "드래그하여 번역할 일본어 영역 선택  (ESC 취소 · 우클릭 취소)",
            )

    # --- drag ---
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._finish(None, None)
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self._origin = e.position().toPoint()
            self._current = self._origin
            self._dragging = True
            self.update()

    def mouseMoveEvent(self, e):
        if self._dragging:
            self._current = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self._dragging:
            return
        self._dragging = False
        r = QRect(self._origin, e.position().toPoint()).normalized().intersected(self.rect())
        if r.width() < 6 or r.height() < 6:
            self._finish(None, None)
            return
        full_img = self._full.toImage()
        img_w, img_h = _img_size_from_qimg(full_img)
        eff_dpr = compute_effective_dpr(self._screen.geometry(), full_img, self._dpr)
        phys = logical_to_physical_rect(
            r.x(), r.y(), r.width(), r.height(), eff_dpr, img_w, img_h
        )
        if phys.width() < 2 or phys.height() < 2:
            self._finish(None, None)
            return
        img = _qimage_to_pil(full_img.copy(phys))
        screen_top_left = self._screen.geometry().topLeft()
        global_rect = QRect(screen_top_left + r.topLeft(), r.size())
        self._finish(global_rect, img)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            if hasattr(e, "accept"):
                e.accept()
            self._finish(None, None)

    def _finish(self, rect: QRect | None, img: Image.Image | None):
        if self._finished:
            return
        self._finished = True
        self.sel_rect = rect
        self.cropped_image = img
        self._release_keyboard()
        self.hide()
        self.close()
        if self._loop.isRunning():
            self._loop.quit()


def select_and_capture() -> tuple[Image.Image, QRect] | None:
    """영역 선택 후 (PIL.Image, 전역 QRect) 반환. 취소 시 None."""
    global _active_selector
    if _active_selector is not None:
        return None
    sel = RegionSelector()
    _active_selector = sel
    try:
        rect = sel.get_selection()
    finally:
        if _active_selector is sel:
            _active_selector = None
        QApplication.processEvents()
    if rect is None or sel.cropped_image is None:
        return None
    return sel.cropped_image, rect


def capture_rect(rect: QRect) -> tuple[Image.Image, QRect] | None:
    """지정된 전역 논리좌표 QRect 영역을 드래그 없이 즉시 캡처하여 (PIL.Image, QRect) 반환."""
    if rect is None or rect.width() < 6 or rect.height() < 6:
        return None
    screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
    if screen is None:
        return None
    dpr = screen.devicePixelRatio() or 1.0
    full_pix = screen.grabWindow(0)
    full_img = full_pix.toImage()
    screen_geo = screen.geometry()
    local_x = rect.x() - screen_geo.x()
    local_y = rect.y() - screen_geo.y()
    img_w, img_h = _img_size_from_qimg(full_img)
    eff_dpr = compute_effective_dpr(screen_geo, full_img, dpr)
    phys = logical_to_physical_rect(
        local_x, local_y, rect.width(), rect.height(), eff_dpr, img_w, img_h
    )
    if phys.width() < 2 or phys.height() < 2:
        return None
    img = _qimage_to_pil(full_img.copy(phys))
    return img, rect
