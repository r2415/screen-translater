"""미연시 화면 단어 풀이 — Phase 1 MVP 진입점.

핫키 → 화면 영역 드래그 → 캡처 → manga-ocr → fugashi 형태소 → 반투명 오버레이 칩.

핫키:
    Ctrl+Shift+J  영역 캡처
    Ctrl+Shift+Q  종료
"""

import ctypes
import sys

# 한국어 Windows 콘솔(cp949) 대비
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
from pynput import keyboard

from capture.region_select import select_and_capture
from morph.tokenizer import tokenize
from ocr.manga import MangaOcrEngine
from ui.overlay import Overlay

CAPTURE_HOTKEY = "<ctrl>+<shift>+j"
QUIT_HOTKEY = "<ctrl>+<shift>+q"


def set_dpi_aware() -> None:
    """QApplication 생성 전에 Per-Monitor DPI 인식 설정 (좌표 정확도)."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class Bridge(QObject):
    """핫키 리스너 스레드 → GUI 스레드로 안전하게 넘기는 시그널 다리."""

    capture = Signal()
    quit = Signal()


def main() -> int:
    set_dpi_aware()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # 오버레이 닫아도 앱 유지
    app.setFont(QFont("Yu Gothic UI", 10))

    print("manga-ocr 로드 중 (최초 1회 모델 다운로드)...")
    ocr = MangaOcrEngine()
    print("준비 완료.\n  캡처: Ctrl+Shift+J\n  종료: Ctrl+Shift+Q")

    overlay = Overlay()
    bridge = Bridge()
    state = {"busy": False}

    def do_capture() -> None:
        if state["busy"]:
            return
        state["busy"] = True
        try:
            res = select_and_capture()
            if res is None:
                return
            image, rect = res
            text = ocr.ocr(image)
            if not text.strip():
                return
            morphs = tokenize(text)
            overlay.show_result(text, morphs, rect)
        finally:
            state["busy"] = False

    bridge.capture.connect(do_capture)  # 스레드 간 → 큐잉되어 GUI 스레드 실행
    bridge.quit.connect(app.quit)

    listener = keyboard.GlobalHotKeys({
        CAPTURE_HOTKEY: bridge.capture.emit,
        QUIT_HOTKEY: bridge.quit.emit,
    })
    listener.daemon = True
    listener.start()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
