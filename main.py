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
from config import CAPTURE_HOTKEY, QUIT_HOTKEY, REVIEW_HOTKEY
from dictionary.lookup import Dictionary
from llm.backend import build_explainer
from morph.tokenizer import tokenize
from ocr.manga import MangaOcrEngine
from review.store import VocabStore
from review.view import ReviewWindow
from ui.overlay import Overlay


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
    review = Signal()
    quit = Signal()


def main() -> int:
    set_dpi_aware()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # 오버레이 닫아도 앱 유지
    app.setFont(QFont("Yu Gothic UI", 10))

    print("manga-ocr 로드 중 (최초 1회 모델 다운로드)...")
    ocr = MangaOcrEngine()

    # 오프라인 사전 (JMdict + KANJIDIC2)
    dictionary = None
    try:
        d = Dictionary()
        dictionary = d if d.available() else None
    except Exception as e:  # noqa: BLE001
        print("사전 로드 실패:", e)
    if dictionary is None:
        print("사전 없음 → `python tools/setup_jamdict_db.py` 실행 필요 (뜻/한자 생략됨)")

    # LLM 한국어 설명 (키 없으면 None → 설명 생략)
    explainer = build_explainer()
    vocab = VocabStore()

    print(f"준비 완료.  사전:{'O' if dictionary else 'X'}  LLM:{'O' if explainer else 'X(.env GEMINI_API_KEY)'}  단어장:{vocab.count()}개")
    print(f"  캡처: {CAPTURE_HOTKEY}\n  단어장: {REVIEW_HOTKEY}\n  종료: {QUIT_HOTKEY}")

    overlay = Overlay(dictionary, explainer, vocab)
    review_window = {"w": None}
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

    def open_review() -> None:
        if review_window["w"] is None:
            review_window["w"] = ReviewWindow(vocab)
        w = review_window["w"]
        w.reload()
        w.show()
        w.raise_()
        w.activateWindow()

    bridge.capture.connect(do_capture)  # 스레드 간 → 큐잉되어 GUI 스레드 실행
    bridge.review.connect(open_review)
    bridge.quit.connect(app.quit)

    listener = keyboard.GlobalHotKeys({
        CAPTURE_HOTKEY: bridge.capture.emit,
        REVIEW_HOTKEY: bridge.review.emit,
        QUIT_HOTKEY: bridge.quit.emit,
    })
    listener.daemon = True
    listener.start()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
