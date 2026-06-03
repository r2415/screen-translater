"""미연시 화면 단어 풀이 — Phase 1 MVP 진입점.

핫키 → 화면 영역 드래그 → 캡처 → manga-ocr → fugashi 형태소 → 반투명 오버레이 칩.

핫키 (기본값, .env 로 변경 가능):
    Alt+C  영역 캡처
    Alt+V  단어장
    Alt+X  종료
"""

import sys
import traceback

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
from ocr import build_ocr
from review.store import VocabStore
from review.view import ReviewWindow
from ui.overlay import Overlay


def _selftest() -> int:
    """frozen exe 검증: 무거운 의존성(torch/manga-ocr/fugashi/jamdict)이 로드되는지."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication([])
    import torch  # noqa: F401  (DLL 번들 검증)
    import manga_ocr  # noqa: F401  (폴백 OCR 번들 검증)
    from ocr.vision import build_vision_ocr  # 비전 OCR 번들 검증
    toks = [m.surface for m in tokenize("日本語")]
    d = Dictionary()
    vocab = VocabStore()           # frozen DB 경로 쓰기 검증
    explainer = build_explainer()  # .env 로드 검증
    vision = build_vision_ocr()    # 비전 OCR 구성 검증 (.env 키)
    Overlay(d, explainer, vocab)   # GUI 위젯 생성 검증
    print(
        f"SELFTEST OK | torch {torch.__version__} | tokens {toks} | "
        f"dict {d.available()} | vocab {vocab.count()} | llm {'O' if explainer else 'X'} | "
        f"vision {'O' if vision else 'X'}"
    )
    return 0


class Bridge(QObject):
    """핫키 리스너 스레드 → GUI 스레드로 안전하게 넘기는 시그널 다리."""

    capture = Signal()
    review = Signal()
    quit = Signal()


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    # DPI 인식은 Qt6 가 자동(Per-Monitor v2)으로 처리 — 수동 설정 시 Qt 와 충돌 경고 발생
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # 오버레이 닫아도 앱 유지
    app.setFont(QFont("Yu Gothic UI", 10))

    # 비전 키 있으면 Gemini 비전 주력(+manga-ocr 지연 폴백), 없으면 manga-ocr 단독
    ocr = build_ocr()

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
        except Exception as e:  # noqa: BLE001 — 한 번의 캡처 실패가 앱 전체를 죽이지 않게
            print(f"캡처/인식 실패: {e}", file=sys.stderr)
            traceback.print_exc()
        finally:
            state["busy"] = False

    def open_review() -> None:
        if state["busy"]:  # 캡처(영역선택) 중에는 리뷰창 열지 않음 — 중첩 루프 충돌 방지
            return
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
