"""미연시 화면 단어 풀이 — Phase 1 MVP 진입점.

핫키 → 화면 영역 드래그 → 캡처 → OCR(비전 주력·manga-ocr 폴백) → fugashi 형태소
→ 반투명 오버레이 칩.

핫키 (기본값, .env 로 변경 가능):
    Alt+C  영역 캡처
    Alt+R  마지막 영역 재캡처 (드래그 없이)
    Alt+V  단어장
    Alt+X  종료
"""

import sys
import threading
import traceback

# 한국어 Windows 콘솔(cp949) 대비
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
from pynput import keyboard

from capture.region_select import capture_rect, select_and_capture
from config import CAPTURE_HOTKEY, QUIT_HOTKEY, REPEAT_HOTKEY, REVIEW_HOTKEY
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
    # vision 'cfg' = 키/SDK 가 구성돼 엔진 생성됨(생성은 네트워크 호출 없음).
    # 키 유효성·할당량·네트워크는 검증 안 함 — 첫 실제 캡처에서야 드러남.
    print(
        f"SELFTEST OK | torch {torch.__version__} | tokens {toks} | "
        f"dict {d.available()} | vocab {vocab.count()} | llm {'O' if explainer else 'X'} | "
        f"vision {'cfg' if vision else 'X'}"
    )
    return 0


class Bridge(QObject):
    """핫키 리스너 스레드 → GUI 스레드로 안전하게 넘기는 시그널 다리.

    OCR 워커 스레드 → GUI 스레드 결과 전달도 같은 다리로 (result/capture_failed).
    """

    capture = Signal()
    repeat = Signal()
    review = Signal()
    quit = Signal()
    result = Signal(str, object, object)  # (text, morphs, rect) — OCR 워커 → GUI
    capture_failed = Signal(str)          # 인식 실패/빈결과 — GUI 에서 busy 해제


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
    print(f"  캡처: {CAPTURE_HOTKEY}\n  재캡처: {REPEAT_HOTKEY}\n  단어장: {REVIEW_HOTKEY}\n  종료: {QUIT_HOTKEY}")

    overlay = Overlay(dictionary, explainer, vocab)
    review_window = {"w": None}
    bridge = Bridge()
    state = {"busy": False, "last_rect": None}  # last_rect: 마지막 선택한 전역 QRect

    def do_capture() -> None:
        # GUI 스레드: 영역 드래그·캡처(대화형이라 여기서). OCR(네트워크)+형태소는
        # 워커 스레드로 넘겨 GUI 가 안 멈추게 한다(LLM 호출이 overlay 에서 그러듯).
        if state["busy"]:
            return
        state["busy"] = True
        try:
            res = select_and_capture()
        except Exception as e:  # noqa: BLE001 — 캡처 실패가 앱 전체를 죽이지 않게
            print(f"캡처 실패: {e}", file=sys.stderr)
            traceback.print_exc()
            state["busy"] = False
            return
        if res is None:  # 사용자가 ESC/취소
            state["busy"] = False
            return
        image, rect = res
        state["last_rect"] = rect  # Alt+R 재캡처용으로 기억 (ESC 취소는 위에서 빠져나가 보존)
        threading.Thread(target=_ocr_worker, args=(image, rect), daemon=True).start()

    def do_repeat() -> None:
        # 마지막 선택 영역을 드래그 없이 재캡처. 없으면 일반 캡처로 폴백.
        if state["busy"]:
            return
        if state["last_rect"] is None:
            do_capture()  # 첫 실행 — 저장된 영역 없음 → 평소처럼 드래그
            return
        state["busy"] = True
        try:
            res = capture_rect(state["last_rect"])
        except Exception as e:  # noqa: BLE001 — 재캡처 실패가 앱 전체를 죽이지 않게
            print(f"재캡처 실패: {e}", file=sys.stderr)
            traceback.print_exc()
            state["busy"] = False
            return
        if res is None:  # 모니터 사라짐/화면 밖 → 드래그로 다시 잡게 폴백
            print("저장된 영역 재캡처 불가 → 영역을 다시 드래그하세요", file=sys.stderr)
            state["busy"] = False
            do_capture()
            return
        image, rect = res
        threading.Thread(target=_ocr_worker, args=(image, rect), daemon=True).start()

    def _ocr_worker(image, rect) -> None:
        # 워커 스레드. 결과는 시그널로 GUI 스레드에 넘긴다(위젯 직접 건드리면 안 됨).
        try:
            text = ocr.ocr(image)
            if not text.strip():
                bridge.capture_failed.emit("")  # 빈 결과 — 조용히 종료
                return
            morphs = tokenize(text)
            bridge.result.emit(text, morphs, rect)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()  # 예기치 못한 fugashi/SDK 에러는 스택까지 (캡처 경로와 동일)
            bridge.capture_failed.emit(str(e))

    def on_result(text, morphs, rect) -> None:  # GUI 스레드
        # show_result 가 어떤 이유로든 터져도 busy 는 반드시 풀어 핫키 영구잠금 방지.
        try:
            overlay.show_result(text, morphs, rect)
        finally:
            state["busy"] = False

    def on_capture_failed(msg) -> None:  # GUI 스레드
        if msg:
            print(f"캡처/인식 실패: {msg}", file=sys.stderr)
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
    bridge.repeat.connect(do_repeat)
    bridge.review.connect(open_review)
    bridge.quit.connect(app.quit)
    bridge.result.connect(on_result)            # OCR 워커 → GUI: 오버레이 표시
    bridge.capture_failed.connect(on_capture_failed)  # OCR 워커 → GUI: busy 해제

    listener = keyboard.GlobalHotKeys({
        CAPTURE_HOTKEY: bridge.capture.emit,
        REPEAT_HOTKEY: bridge.repeat.emit,
        REVIEW_HOTKEY: bridge.review.emit,
        QUIT_HOTKEY: bridge.quit.emit,
    })
    listener.daemon = True
    listener.start()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
