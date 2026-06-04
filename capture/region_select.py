"""화면 영역 선택 + 캡처 (Qt freeze-and-crop 방식).

핫키 누르면: 현재 화면을 먼저 통째로 grab(freeze) → 딤처리한 전체화면 오버레이를
띄움 → 사용자가 드래그로 영역 지정 → 그 영역을 물리픽셀로 crop → PIL.Image 반환.

화면을 먼저 얼리므로 오버레이 자신이 캡처에 안 찍히고, dpr만큼 곱해 crop 하므로
고DPI 모니터에서도 좌표가 맞는다. (멀티모니터 혼합 DPI 보강은 Phase 3)
"""

from PIL import Image
from PySide6.QtCore import QEventLoop, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QRubberBand, QWidget


def _qimage_to_pil(qimg: QImage) -> Image.Image:
    qimg = qimg.convertToFormat(QImage.Format.Format_RGB888)
    w, h = qimg.width(), qimg.height()
    bpl = qimg.bytesPerLine()  # 행 패딩 포함 stride
    buf = bytes(qimg.constBits())[: bpl * h]
    return Image.frombuffer("RGB", (w, h), buf, "raw", "RGB", bpl, 1)


class RegionSelector(QWidget):
    def __init__(self):
        super().__init__()
        self._screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._dpr = self._screen.devicePixelRatio()
        self._full = self._screen.grabWindow(0)  # 화면 동결 (QPixmap)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setGeometry(self._screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)

        self._origin = QPoint()
        self._dragging = False
        self._rubber = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self._loop = QEventLoop()

        self.sel_rect = None       # 선택 영역 (전역 논리좌표 QRect) 또는 None
        self.cropped_image = None  # 잘라낸 PIL.Image 또는 None

    def get_selection(self):
        """블로킹: 선택 끝날 때까지 로컬 이벤트 루프 돌고 전역 QRect(or None) 반환."""
        self.show()
        self.raise_()
        self.activateWindow()
        self._loop.exec()
        return self.sel_rect

    # --- paint: 동결 화면 + 딤 ---
    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self._full)
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))

    # --- drag ---
    def mousePressEvent(self, e):
        self._origin = e.position().toPoint()
        self._dragging = True  # isNull() 대신 명시 플래그 — (0,0) 시작도 처리
        self._rubber.setGeometry(QRect(self._origin, QSize()))
        self._rubber.show()

    def mouseMoveEvent(self, e):
        if self._dragging:
            self._rubber.setGeometry(QRect(self._origin, e.position().toPoint()).normalized())

    def mouseReleaseEvent(self, e):
        r = QRect(self._origin, e.position().toPoint()).normalized()
        if r.width() < 5 or r.height() < 5:
            self._finish(None, None)
            return
        dpr = self._dpr
        phys = QRect(
            int(r.x() * dpr), int(r.y() * dpr),
            int(r.width() * dpr), int(r.height() * dpr),
        )
        img = _qimage_to_pil(self._full.toImage().copy(phys))
        global_rect = QRect(self.mapToGlobal(r.topLeft()), r.size())
        self._finish(global_rect, img)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self._finish(None, None)

    def _finish(self, rect, img):
        self.sel_rect = rect
        self.cropped_image = img
        self._rubber.hide()
        self.close()
        if self._loop.isRunning():
            self._loop.quit()


def select_and_capture():
    """영역 선택 후 (PIL.Image, 전역 QRect) 반환. 취소 시 None."""
    sel = RegionSelector()
    rect = sel.get_selection()
    if rect is None or sel.cropped_image is None:
        return None
    return sel.cropped_image, rect


def capture_rect(global_rect):
    """저장된 전역 QRect 을 드래그 없이 즉시 재캡처. (PIL.Image, 전역 QRect) 또는 None.

    rect 이 위치한 모니터를 freeze 후 그 화면의 dpr 로 crop — 멀티모니터/고DPI 대응
    (dpr 을 rect 자기 모니터에서 다시 계산하므로 커서가 다른 배율 모니터에 있어도 정확).
    화면 밖이거나 모니터가 사라졌으면 None.
    """
    if global_rect is None or global_rect.width() < 5 or global_rect.height() < 5:
        return None
    screen = QGuiApplication.screenAt(global_rect.center())
    if screen is None:  # 어느 모니터에도 안 걸림 (해상도 변경/모니터 분리)
        return None
    # 전역 논리좌표 → 화면 로컬 논리좌표, 화면 안으로 클램프(해상도 바뀌어 일부만 남은 경우)
    local = global_rect.translated(-screen.geometry().topLeft())
    local = local.intersected(QRect(QPoint(0, 0), screen.geometry().size()))
    if local.width() < 5 or local.height() < 5:
        return None
    dpr = screen.devicePixelRatio()
    full = screen.grabWindow(0)  # 해당 화면 동결 (물리픽셀)
    phys = QRect(
        int(local.x() * dpr), int(local.y() * dpr),
        int(local.width() * dpr), int(local.height() * dpr),
    )
    img = _qimage_to_pil(full.toImage().copy(phys))
    return img, global_rect
