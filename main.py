"""미연시·게임 화면 일본어 번역 및 단어장 학습 도구 진입점.

동작 흐름:
    핫키(Alt+C) → 화면 영역 드래그 캡처
    → [원샷 모드] 비전 LLM(gemini-3.5-flash-lite 등) 단 1회 호출로
       (원문 전사 + 한국어 번역 + 단어별 읽기·기본형·품사·문맥뜻) 동시 추출
    → [폴백 모드] 실패/오프라인 시 manga-ocr + fugashi 활용형 병합 토크나이저 + 오프라인 사전
    → 반투명 FlowLayout 오버레이에 즉시 표시 (단어장 추가 및 SRS 복습 연동)

핫키 (기본값, .env 로 변경 가능):
    Alt+C  영역 캡처
    Alt+V  단어장 / SRS 복습
    Alt+X  종료
"""

from __future__ import annotations

import sys
import threading
import traceback

# 한국어 Windows 콘솔(cp949) 대비
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
from pynput import keyboard

from capture.region_select import select_and_capture
from config import CAPTURE_HOTKEY, ONE_SHOT_MODE, QUIT_HOTKEY, REVIEW_HOTKEY
from dictionary.lookup import Dictionary
from llm.backend import build_explainer
from morph.tokenizer import tokenize
from ocr import build_ocr
from review.store import VocabStore
from review.view import ReviewWindow
from ui.overlay import Overlay


def _selftest() -> int:
    """frozen exe 검증: 무거운 의존성(torch/manga-ocr/fugashi/jamdict) 및 핵심 모듈 검증."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication([])
    import torch  # noqa: F401  (DLL 번들 검증)
    import manga_ocr  # noqa: F401  (폴백 OCR 번들 검증)
    from ocr.vision import build_vision_ocr  # 비전 OCR 번들 검증

    toks = [m.surface for m in tokenize("食べました")]
    d = Dictionary()
    vocab = VocabStore()           # frozen DB 경로 쓰기 검증
    explainer = build_explainer()  # .env 로드 검증
    vision = build_vision_ocr()    # 비전 OCR 구성 검증 (.env 키)
    Overlay(d, explainer, vocab)   # GUI 위젯 생성 검증
    print(
        f"SELFTEST OK | torch {torch.__version__} | tokens {toks} | "
        f"dict {d.available()} | vocab {vocab.count()} | llm {'O' if explainer else 'X'} | "
        f"vision {'cfg' if vision else 'X'}"
    )
    return 0


class Bridge(QObject):
    """핫키 리스너 스레드 / OCR·LLM 워커 스레드 → GUI 스레드로 안전하게 넘기는 시그널 다리."""

    capture = Signal()
    review = Signal()
    quit = Signal()
    result = Signal(str, object, object, str)  # (text, morphs, rect, translation)
    capture_failed = Signal(str)               # 인식 실패/빈결과 — GUI 에서 busy 해제
    prefetch_done = Signal(str, object)        # (sentence, dict[str, str]) 백그라운드 프리페치 완료


def _analyze_capture(image, ocr, explainer, one_shot: bool):
    """워커 스레드용 분석 파이프라인: (text, morphs, translation) 반환.

    1순위: one_shot=True 이고 explainer 가 있으면 analyze_image(image) 1회 호출로
          원문 + 번역 + 단어 리스트를 한 번에 가져온다.
    2순위: 비전 원샷이 실패하거나 텍스트 전용 백엔드면 ocr.ocr(image) 로 원문을 읽은 뒤,
          one_shot 텍스트 분석(analyze_text) 또는 로컬 fugashi tokenize(text) 로 폴백한다.
    """
    if one_shot and explainer is not None:
        try:
            scene = explainer.analyze_image(image)
            if scene and scene.sentence.strip():
                morphs = scene.morphs if scene.morphs else tokenize(scene.sentence)
                return scene.sentence, morphs, scene.translation
        except Exception as e:  # noqa: BLE001
            print(f"원샷 비전 분석 실패 → OCR 폴백 전환: {e}", file=sys.stderr)

    text = (ocr.ocr(image) or "").strip()
    if not text:
        return "", [], ""

    if one_shot and explainer is not None:
        try:
            scene = explainer.analyze_text(text)
            if scene:
                final_text = scene.sentence.strip() or text
                morphs = scene.morphs if scene.morphs else tokenize(final_text)
                return final_text, morphs, scene.translation
        except Exception as e:  # noqa: BLE001
            print(f"원샷 텍스트 분석 실패 → 로컬 형태소 분석 폴백: {e}", file=sys.stderr)

    return text, tokenize(text), ""


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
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
        print("사전 없음 → `python tools/setup_jamdict_db.py` 실행 필요 (오프라인 뜻/한자 생략됨)")

    # LLM 백엔드 (Gemini 3.5 Flash-Lite / OpenAI 호환)
    explainer = build_explainer()
    vocab = VocabStore()

    mode_str = "원샷(1회호출)" if (ONE_SHOT_MODE and explainer) else "온디맨드/오프라인"
    print(
        f"준비 완료.  사전:{'O' if dictionary else 'X'}  "
        f"LLM:{'O' if explainer else 'X(.env API_KEY 설정)'}  "
        f"모드:{mode_str}  단어장:{vocab.count()}개"
    )
    print(f"  캡처: {CAPTURE_HOTKEY}\n  단어장: {REVIEW_HOTKEY}\n  종료: {QUIT_HOTKEY}")

    overlay = Overlay(dictionary, explainer, vocab)
    review_window = {"w": None}
    bridge = Bridge()
    state = {"busy": False}

    def do_capture() -> None:
        if state["busy"]:
            return
        state["busy"] = True
        # 캡처 시 기존 오버레이가 화면을 가리지 않도록 잠시 숨김
        was_visible = overlay.isVisible()
        if was_visible:
            overlay.hide()
            QApplication.processEvents()
        try:
            res = select_and_capture()
        except Exception as e:  # noqa: BLE001
            print(f"캡처 실패: {e}", file=sys.stderr)
            traceback.print_exc()
            state["busy"] = False
            return
        if res is None:  # 사용자가 ESC/우클릭 취소
            state["busy"] = False
            return
        image, rect = res
        # 0.1초 즉각 로딩 오버레이 팝업
        overlay.show_loading(rect)
        QApplication.processEvents()
        threading.Thread(target=_ocr_worker, args=(image, rect), daemon=True).start()

    def _ocr_worker(image, rect) -> None:
        try:
            text, morphs, translation = _analyze_capture(
                image, ocr, explainer, ONE_SHOT_MODE
            )
            if not text.strip():
                bridge.capture_failed.emit("")
                return
            bridge.result.emit(text, morphs, rect, translation)
            # 번역문 및 단어 칩 표시 후 백그라운드에서 문맥 설명 프리페치 가동
            if explainer is not None and hasattr(explainer, "prefetch_explanations") and morphs:
                def _prefetch_task(sent: str, m_list: list):
                    try:
                        res = explainer.prefetch_explanations(sent, m_list)
                        if res:
                            bridge.prefetch_done.emit(sent, res)
                    except Exception as ex:  # noqa: BLE001
                        print(f"프리페치 실패: {ex}", file=sys.stderr)

                threading.Thread(
                    target=_prefetch_task,
                    args=(text, morphs),
                    daemon=True,
                ).start()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            bridge.capture_failed.emit(str(e))

    def on_result(text, morphs, rect, translation) -> None:  # GUI 스레드
        try:
            overlay.show_result(text, morphs, rect, translation=translation)
        finally:
            state["busy"] = False

    def on_capture_failed(msg) -> None:  # GUI 스레드
        if msg:
            print(f"캡처/인식 실패: {msg}", file=sys.stderr)
        overlay.hide()
        state["busy"] = False

    def open_review() -> None:
        if state["busy"]:
            return
        if review_window["w"] is None:
            review_window["w"] = ReviewWindow(vocab, explainer=explainer)
        w = review_window["w"]
        w.reload()
        w.show()
        w.raise_()
        w.activateWindow()

    bridge.capture.connect(do_capture)
    bridge.review.connect(open_review)
    bridge.quit.connect(app.quit)
    bridge.result.connect(on_result)
    bridge.capture_failed.connect(on_capture_failed)
    bridge.prefetch_done.connect(overlay.update_prefetched_explanations)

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
