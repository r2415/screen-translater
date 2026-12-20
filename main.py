"""미연시·게임 화면 일본어 번역 및 단어장 학습 도구 진입점.

동작 흐름:
    핫키(Alt+C) → 화면 영역 드래그 캡처
    → [원샷 모드] 비전 LLM(gemini-3.5-flash-lite 등) 단 1회 호출로
       (원문 전사 + 한국어 번역 + 단어별 읽기·기본형·품사·문맥뜻) 동시 추출
    → [폴백 모드] 실패/오프라인 시 manga-ocr + fugashi 활용형 병합 토크나이저 + 오프라인 사전
    → 반투명 FlowLayout 오버레이에 즉시 표시 (단어장 추가 및 SRS 복습 연동)

핫키 (기본값, .env 로 변경 가능):
    Alt+C  영역 캡처
    Alt+R  직전 영역 재캡처
    Alt+V  단어장 / SRS 복습
    Alt+X  종료
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from typing import Self

# 한국어 Windows 콘솔(cp949) 대비
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
from pynput import keyboard

from capture.region_select import cancel_active_selection, capture_rect, select_and_capture
from config import (
    AUTO_WATCH_INTERVAL_MS as CFG_AUTO_WATCH_INTERVAL_MS,
    AUTO_WATCH_STABLE_FRAMES,
    CAPTURE_HOTKEY,
    NARRATIVE_MEMORY_ENABLED,
    NARRATIVE_WINDOW_TURNS,
    ONE_SHOT_MODE,
    QUIT_HOTKEY,
    RECAPTURE_HOTKEY,
    REVIEW_HOTKEY,
    SUPABASE_SYNC_ENABLED,
)
from dictionary.lookup import Dictionary, build_local_word_chips, enrich_morphs_kanji
from llm.backend import (
    Explainer,
    build_explainer,
    compute_dhash,
    hamming_distance,
    needs_prefetch,
)

AUTO_WATCH_INTERVAL_MS = CFG_AUTO_WATCH_INTERVAL_MS
AUTO_WATCH_DIFF_THRESHOLD = 6
SINGLE_INSTANCE_MUTEX_NAME = "Local\\ScreenTranslaterSingleInstance"
CAPTURE_HOTKEY_DEBOUNCE_SEC = 0.35
HIDE_OVERLAY_SETTLE_SEC = 0.035


class SingleInstanceGuard:
    """프로세스 중복 실행 방지(Windows Named Mutex / 비-Windows 파일 락)."""

    def __init__(self, name: str = SINGLE_INSTANCE_MUTEX_NAME):
        self._name = name
        self._handle = None
        self._k32 = None
        self._lock_file = None

    def acquire(self) -> bool:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            handle = k32.CreateMutexW(None, False, self._name)
            err = ctypes.get_last_error()
            if not handle:
                return True
            if err == 183:  # ERROR_ALREADY_EXISTS
                k32.CloseHandle(handle)
                return False
            self._k32 = k32
            self._handle = handle
            return True

        import fcntl
        import tempfile
        from pathlib import Path

        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in self._name)
        lock_path = Path(tempfile.gettempdir()) / f"{safe_name}.lock"
        fp = lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fp.close()
            return False
        self._lock_file = fp
        return True

    def release(self) -> None:
        if self._handle is not None and self._k32 is not None:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:  # noqa: BLE001, S110
                pass
            self._handle = None
            self._k32 = None
        if self._lock_file is not None:
            try:
                self._lock_file.close()
            except Exception:  # noqa: BLE001, S110
                pass
            self._lock_file = None

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *_args) -> None:
        self.release()


def _make_debounced(
    fn,
    cooldown_sec: float = CAPTURE_HOTKEY_DEBOUNCE_SEC,
    clock=time.monotonic,
):
    """짧은 시간 내 키 반복(key-repeat)으로 인한 중복 트리거를 무시한다."""
    last_ts = [float("-inf")]

    def _wrapped() -> None:
        now = clock()
        if (now - last_ts[0]) < cooldown_sec:
            return
        last_ts[0] = now
        fn()

    return _wrapped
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
    recapture = Signal()
    review = Signal()
    quit = Signal()
    escape = Signal()
    partial_result = Signal(int, str, str, object)  # (req_id, sentence, translation, rect)
    sentence_ready = Signal(int, str, object, object)  # (req_id, sentence, morphs, rect)
    result = Signal(int, str, object, object, str)  # (req_id, text, morphs, rect, translation)
    capture_failed = Signal(int, str)               # (req_id, msg) — 인식 실패/빈결과
    prefetch_done = Signal(int, str, object)        # (req_id, sentence, dict[str, str])


class CaptureCoordinator:
    """캡처·재캡처·취소 및 요청 세대(req_id) 기반 상태 관리."""

    def __init__(
        self,
        overlay: Overlay,
        ocr,
        explainer,
        bridge: Bridge,
        select_fn=select_and_capture,
        capture_rect_fn=capture_rect,
        one_shot: bool = ONE_SHOT_MODE,
        cancel_selection_fn=cancel_active_selection,
        capture_cooldown_sec: float = CAPTURE_HOTKEY_DEBOUNCE_SEC,
        clock=time.monotonic,
        dictionary=None,
        narrative_memory=None,
        watch_stable_frames: int = 1,
    ):
        self.overlay = overlay
        self.ocr = ocr
        self.explainer = explainer
        self.bridge = bridge
        self.dictionary = dictionary if dictionary is not None else getattr(overlay, "_dict", None)
        self.narrative_memory = narrative_memory
        self._select_fn = select_fn
        self._capture_rect_fn = capture_rect_fn
        self._one_shot = one_shot
        self._cancel_selection_fn = cancel_selection_fn
        self._capture_cooldown_sec = capture_cooldown_sec
        self._clock = clock
        self._last_capture_cancel_ts: float | None = None
        self.busy = False
        self.req_id = 0
        self.auto_watch_enabled = False
        self._last_watch_dhash: int | None = None
        self._pending_watch_dhash: int | None = None
        self._pending_watch_count: int = 0
        self._watch_stable_frames: int = max(1, int(watch_stable_frames))

        self.bridge.partial_result.connect(self.on_partial_result)
        if hasattr(self.bridge, "sentence_ready"):
            self.bridge.sentence_ready.connect(self.on_sentence_ready)
        self.bridge.result.connect(self.on_result)
        self.bridge.capture_failed.connect(self.on_capture_failed)
        self.bridge.prefetch_done.connect(self.on_prefetch_done)
        if hasattr(self.bridge, "escape"):
            self.bridge.escape.connect(self.on_escape)
        if hasattr(self.overlay, "cancelled"):
            self.overlay.cancelled.connect(self.on_cancelled)
        if hasattr(self.overlay, "capture_requested"):
            self.overlay.capture_requested.connect(self.do_capture)
        if hasattr(self.overlay, "recapture_requested"):
            self.overlay.recapture_requested.connect(self.do_recapture)
        if hasattr(self.overlay, "auto_watch_toggled"):
            self.overlay.auto_watch_toggled.connect(self.set_auto_watch)

    def _hide_overlay_for_capture(self) -> None:
        if self.overlay.isVisible():
            self.overlay.hide()
            QApplication.processEvents()
            if os.environ.get("QT_QPA_PLATFORM") != "offscreen" and HIDE_OVERLAY_SETTLE_SEC > 0:
                time.sleep(HIDE_OVERLAY_SETTLE_SEC)
                QApplication.processEvents()

    def do_capture(self) -> None:
        if self.busy:
            return
        if (
            self._last_capture_cancel_ts is not None
            and (self._clock() - self._last_capture_cancel_ts) < self._capture_cooldown_sec
        ):
            return
        self.busy = True
        self._hide_overlay_for_capture()
        try:
            res = self._select_fn()
        except Exception as e:  # noqa: BLE001
            print(f"캡처 실패: {e}", file=sys.stderr)
            traceback.print_exc()
            self.busy = False
            return
        if res is None:  # 사용자가 ESC/우클릭 취소
            self._last_capture_cancel_ts = self._clock()
            self.busy = False
            return
        image, rect = res
        self._start_analysis(image, rect)

    def on_escape(self) -> None:
        """전역 ESC 폴백: 게임 창에 포커스가 묶여 있어도 선택기/오버레이를 즉시 닫는다."""
        if self._cancel_selection_fn():
            return
        if self.overlay.isVisible():
            if hasattr(self.overlay, "_on_close_clicked"):
                self.overlay._on_close_clicked()
            else:
                self.overlay.hide()
                self.on_cancelled()

    def do_recapture(self, rect=None) -> None:
        if self.busy:
            return
        target = rect if rect is not None else getattr(self.overlay, "_last_anchor_rect", None)
        if target is None:
            self.do_capture()
            return
        self.busy = True
        self._hide_overlay_for_capture()
        try:
            res = self._capture_rect_fn(target)
        except Exception as e:  # noqa: BLE001
            print(f"재캡처 실패: {e}", file=sys.stderr)
            traceback.print_exc()
            self.busy = False
            return
        if res is None:
            self.busy = False
            return
        image, captured_rect = res
        self._start_analysis(image, captured_rect, bypass_cache=True)

    def set_auto_watch(self, enabled: bool) -> None:
        self.auto_watch_enabled = bool(enabled)
        if not self.auto_watch_enabled:
            self._last_watch_dhash = None
            self._pending_watch_dhash = None
            self._pending_watch_count = 0

    def poll_watch_region(self) -> bool:
        """고정 대사창 영역을 주기 폴링해 화면 변화 안정화(디바운스) 후 자동 재번역."""
        if not self.auto_watch_enabled or self.busy:
            return False
        target = getattr(self.overlay, "_last_anchor_rect", None)
        if target is None:
            return False
        try:
            res = self._capture_rect_fn(target)
        except Exception:  # noqa: BLE001
            return False
        if res is None:
            return False
        image, rect = res
        cur_dhash = compute_dhash(image)
        if (
            self._last_watch_dhash is not None
            and hamming_distance(cur_dhash, self._last_watch_dhash) < AUTO_WATCH_DIFF_THRESHOLD
        ):
            self._pending_watch_dhash = None
            self._pending_watch_count = 0
            return False
        if self._watch_stable_frames > 1:
            if (
                self._pending_watch_dhash is not None
                and hamming_distance(cur_dhash, self._pending_watch_dhash) < AUTO_WATCH_DIFF_THRESHOLD
            ):
                self._pending_watch_count += 1
            else:
                self._pending_watch_dhash = cur_dhash
                self._pending_watch_count = 1
            if self._pending_watch_count < self._watch_stable_frames:
                return False
        self._last_watch_dhash = cur_dhash
        self._pending_watch_dhash = None
        self._pending_watch_count = 0
        self.busy = True
        self._start_analysis(image, rect)
        return True

    def _start_analysis(self, image, rect, *, bypass_cache: bool = False) -> None:
        self.req_id += 1
        current_id = self.req_id
        self.overlay.show_loading(rect)
        QApplication.processEvents()
        threading.Thread(
            target=self._ocr_worker,
            args=(current_id, image, rect, bypass_cache),
            daemon=True,
        ).start()

    def _ocr_worker(self, req_id: int, image, rect, bypass_cache: bool = False) -> None:
        def _on_sentence_ready(sent: str, morphs: list) -> None:
            if req_id == self.req_id and sent.strip() and hasattr(self.bridge, "sentence_ready"):
                self.bridge.sentence_ready.emit(req_id, sent, morphs, rect)

        def _on_partial(sent: str, trans: str, *_args) -> None:
            if req_id == self.req_id and (sent or trans):
                self.bridge.partial_result.emit(req_id, sent, trans, rect)

        try:
            text, morphs, translation = _analyze_capture(
                image,
                self.ocr,
                self.explainer,
                self._one_shot,
                on_partial=_on_partial,
                bypass_cache=bypass_cache,
                on_sentence_ready=_on_sentence_ready,
                dictionary=self.dictionary,
                narrative_memory=self.narrative_memory,
            )
            if req_id != self.req_id:
                return
            if not text.strip():
                self.bridge.capture_failed.emit(req_id, "")
                return
            if self.narrative_memory is not None:
                try:
                    self.narrative_memory.append_turn(text, translation)
                except Exception:  # noqa: BLE001
                    pass
            self.bridge.result.emit(req_id, text, morphs, rect, translation)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            if req_id == self.req_id:
                self.bridge.capture_failed.emit(req_id, str(e))

    def on_cancelled(self) -> None:
        """로딩 중 사용자가 Esc로 취소한 즉시 busy 잠금을 풀고 진행 중 요청 무효화."""
        self.req_id += 1
        self.busy = False

    def on_sentence_ready(self, req_id: int, sentence: str, morphs, rect) -> None:
        if req_id != self.req_id:
            return
        if hasattr(self.overlay, "show_sentence_chips"):
            self.overlay.show_sentence_chips(sentence, morphs, rect)

    def on_partial_result(self, req_id: int, sentence: str, translation: str, rect) -> None:
        if req_id != self.req_id:
            return
        if hasattr(self.overlay, "show_partial_translation"):
            self.overlay.show_partial_translation(sentence, translation, rect)

    def on_result(self, req_id: int, text: str, morphs, rect, translation: str) -> None:
        if req_id != self.req_id:
            return
        try:
            self.overlay.show_result(text, morphs, rect, translation=translation)
        finally:
            self.busy = False

    def on_capture_failed(self, req_id: int, msg: str) -> None:
        if req_id != self.req_id:
            return
        if msg:
            print(f"캡처/인식 실패: {msg}", file=sys.stderr)
        self.overlay.hide()
        self.busy = False

    def on_prefetch_done(self, req_id: int, sentence: str, explanations) -> None:
        if req_id != self.req_id:
            return
        self.overlay.update_prefetched_explanations(sentence, explanations)


def _setup_tray(app: QApplication, overlay: Overlay, bridge: Bridge, open_review_fn):
    """시스템 트레이 아이콘 및 컨텍스트 메뉴 구성 (미지원 환경에선 조용히 생략)."""
    try:
        from PySide6.QtWidgets import QMenu, QStyle, QSystemTrayIcon

        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        icon = app.style().standardIcon(QStyle.StandardPixmap.SP_DesktopIcon)
        tray = QSystemTrayIcon(icon, app)
        tray.setToolTip("Screen Translater (일본어 번역·단어장)")
        menu = QMenu()
        act_capture = menu.addAction(f"영역 캡처 ({CAPTURE_HOTKEY})")
        act_capture.triggered.connect(bridge.capture.emit)
        act_recapture = menu.addAction(f"직전 영역 재캡처 ({RECAPTURE_HOTKEY})")
        act_recapture.triggered.connect(bridge.recapture.emit)
        act_last = menu.addAction("최근 번역 다시 보기")
        act_last.triggered.connect(overlay.show_last_result)
        act_review = menu.addAction(f"단어장 / 복습 ({REVIEW_HOTKEY})")
        act_review.triggered.connect(open_review_fn)
        menu.addSeparator()
        act_quit = menu.addAction(f"종료 ({QUIT_HOTKEY})")
        act_quit.triggered.connect(bridge.quit.emit)
        tray.setContextMenu(menu)
        tray.show()
        return tray
    except Exception:  # noqa: BLE001
        return None


def _analyze_capture(
    image,
    ocr,
    explainer,
    one_shot: bool,
    on_partial=None,
    bypass_cache: bool = False,
    on_sentence_ready=None,
    dictionary=None,
    narrative_memory=None,
):
    """워커 스레드용 분석 파이프라인: (text, morphs, translation) 반환.

    1순위: one_shot=True 이고 explainer 가 있으면 analyze_image_stream(또는 analyze_image)
          1회 호출로 원문 + 번역을 스트리밍하고, 원문 완성 즉시 로컬 morph+사전 칩을 생성한다.
    2순위: 비전 원샷이 실패하거나 텍스트 전용 백엔드면 ocr.ocr(image) 로 원문을 읽은 뒤,
          로컬 칩 선표시 후 one_shot 텍스트 분석(analyze_text) 또는 로컬 fugashi 로 폴백한다.
    """
    narrative_ctx = None
    if narrative_memory is not None:
        try:
            narrative_ctx = narrative_memory.build_prompt_context(
                "", window_turns=NARRATIVE_WINDOW_TURNS
            )
        except Exception:  # noqa: BLE001
            narrative_ctx = None

    def _call_analysis(fn, *args, ctx=None, **kwargs):
        call_kwargs = dict(kwargs)
        if bypass_cache:
            call_kwargs["bypass_cache"] = True
        if ctx is not None and not (hasattr(ctx, "is_empty") and ctx.is_empty()):
            call_kwargs["narrative_context"] = ctx
        for _ in range(3):
            try:
                return fn(*args, **call_kwargs)
            except TypeError as exc:
                msg = str(exc)
                removed = False
                if (
                    "narrative_context" in call_kwargs
                    and (
                        "unexpected keyword argument 'narrative_context'" in msg
                        or 'unexpected keyword argument "narrative_context"' in msg
                    )
                ):
                    call_kwargs.pop("narrative_context", None)
                    removed = True
                if (
                    "bypass_cache" in call_kwargs
                    and (
                        "unexpected keyword argument 'bypass_cache'" in msg
                        or 'unexpected keyword argument "bypass_cache"' in msg
                    )
                ):
                    call_kwargs.pop("bypass_cache", None)
                    removed = True
                if not removed:
                    raise
        return fn(*args, **call_kwargs)

    early_state: dict[str, object] = {"sent": "", "morphs": None}

    def _stream_partial(sent: str, trans: str, sent_done: bool | None = None) -> None:
        sent_clean = (sent or "").strip()
        is_ready = (sent_done is True) or (sent_done is None)
        if sent_clean and is_ready and not early_state["sent"]:
            early_morphs = build_local_word_chips(sent_clean, dictionary)
            early_state["sent"] = sent_clean
            early_state["morphs"] = early_morphs
            if on_sentence_ready is not None:
                on_sentence_ready(sent_clean, early_morphs)
        if on_partial is not None:
            on_partial(sent, trans)

    prefer_ocr = getattr(explainer, "prefer_ocr_before_translate", False) is True
    if one_shot and explainer is not None and not prefer_ocr:
        try:
            if (on_partial is not None or on_sentence_ready is not None) and isinstance(
                explainer, Explainer
            ):
                scene = _call_analysis(
                    explainer.analyze_image_stream,
                    image,
                    on_partial=_stream_partial,
                    ctx=narrative_ctx,
                )
            else:
                scene = _call_analysis(explainer.analyze_image, image, ctx=narrative_ctx)
            if scene and scene.sentence.strip():
                final_sent = scene.sentence.strip()
                if scene.morphs:
                    morphs = enrich_morphs_kanji(scene.morphs, dictionary)
                elif early_state["morphs"] is not None and early_state["sent"] == final_sent:
                    morphs = early_state["morphs"]  # type: ignore[assignment]
                else:
                    morphs = build_local_word_chips(scene.sentence, dictionary)
                return scene.sentence, morphs, scene.translation
        except Exception as e:  # noqa: BLE001
            print(f"원샷 비전 분석 실패 → OCR 폴백 전환: {e}", file=sys.stderr)

    text = (ocr.ocr(image) or "").strip()
    if not text:
        return "", [], ""

    local_morphs = build_local_word_chips(text, dictionary)
    if on_sentence_ready is not None:
        on_sentence_ready(text, local_morphs)

    if one_shot and explainer is not None:
        try:
            text_ctx = narrative_ctx
            if narrative_memory is not None:
                try:
                    text_ctx = narrative_memory.build_prompt_context(
                        text, window_turns=NARRATIVE_WINDOW_TURNS
                    )
                except Exception:  # noqa: BLE001
                    text_ctx = narrative_ctx
            scene = _call_analysis(explainer.analyze_text, text, ctx=text_ctx)
            if scene:
                final_text = scene.sentence.strip() or text
                if scene.morphs:
                    morphs = enrich_morphs_kanji(scene.morphs, dictionary)
                elif final_text == text:
                    morphs = local_morphs
                else:
                    morphs = build_local_word_chips(final_text, dictionary)
                return final_text, morphs, scene.translation
        except Exception as e:  # noqa: BLE001
            print(f"원샷 텍스트 분석 실패 → 로컬 형태소 분석 폴백: {e}", file=sys.stderr)

    return text, local_morphs, ""


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()

    guard = SingleInstanceGuard()
    if not guard.acquire():
        print(
            "이미 screen-translater가 실행 중입니다. "
            f"기존 실행 창을 종료({QUIT_HOTKEY})한 뒤 다시 실행하세요.",
            file=sys.stderr,
        )
        return 0

    try:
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

        # LLM 백엔드 (Gemini 3.5 Flash-Lite / PLaMo 로컬 / 하이브리드 / OpenAI 호환)
        explainer = build_explainer()
        vocab = VocabStore()

        # 서사 메모리 (SQLite FTS5 + Bi-Temporal, 쓰기 API 비용 0)
        narrative_memory = None
        if NARRATIVE_MEMORY_ENABLED:
            try:
                from memory.narrative import NarrativeMemory

                narrative_memory = NarrativeMemory()
            except Exception as e:  # noqa: BLE001
                print(f"서사 메모리 초기화 실패(비활성 계속): {e}", file=sys.stderr)

        # Supabase Local-First 백그라운드 동기화 (기본 비활성)
        sync_manager = None
        if SUPABASE_SYNC_ENABLED:
            try:
                from sync.supabase_sync import SupabaseSyncManager

                sync_manager = SupabaseSyncManager(
                    vocab_store=vocab,
                    narrative_memory=narrative_memory,
                )
                sync_manager.start_background()
            except Exception as e:  # noqa: BLE001
                print(f"Supabase 동기화 초기화 실패(로컬 전용 계속): {e}", file=sys.stderr)

        mode_str = "원샷(1회호출)" if (ONE_SHOT_MODE and explainer) else "온디맨드/오프라인"
        print(
            f"준비 완료.  사전:{'O' if dictionary else 'X'}  "
            f"LLM:{'O' if explainer else 'X(.env API_KEY 설정)'}  "
            f"모드:{mode_str}  단어장:{vocab.count()}개"
        )
        print(
            f"  캡처: {CAPTURE_HOTKEY}\n  재캡처: {RECAPTURE_HOTKEY}\n"
            f"  단어장: {REVIEW_HOTKEY}\n  종료: {QUIT_HOTKEY}"
        )

        overlay = Overlay(dictionary, explainer, vocab)
        review_window = {"w": None}
        bridge = Bridge()
        coordinator = CaptureCoordinator(
            overlay,
            ocr,
            explainer,
            bridge,
            one_shot=ONE_SHOT_MODE,
            dictionary=dictionary,
            narrative_memory=narrative_memory,
            watch_stable_frames=AUTO_WATCH_STABLE_FRAMES,
        )

        def open_review() -> None:
            if coordinator.busy:
                return
            if review_window["w"] is None:
                review_window["w"] = ReviewWindow(vocab, explainer=explainer)
            w = review_window["w"]
            w.reload()
            w.show()
            w.raise_()
            w.activateWindow()

        bridge.capture.connect(coordinator.do_capture)
        bridge.recapture.connect(coordinator.do_recapture)
        bridge.review.connect(open_review)
        bridge.quit.connect(app.quit)

        _tray = _setup_tray(app, overlay, bridge, open_review)

        _watch_timer = None
        try:
            from PySide6.QtCore import QTimer

            if callable(QTimer):
                _watch_timer = QTimer(app)
                _watch_timer.setInterval(AUTO_WATCH_INTERVAL_MS)
                _watch_timer.timeout.connect(coordinator.poll_watch_region)
                _watch_timer.start()
        except Exception:  # noqa: BLE001
            _watch_timer = None

        hotkeys = {
            CAPTURE_HOTKEY: _make_debounced(bridge.capture.emit),
            RECAPTURE_HOTKEY: _make_debounced(bridge.recapture.emit),
            REVIEW_HOTKEY: _make_debounced(bridge.review.emit),
            QUIT_HOTKEY: bridge.quit.emit,
        }
        hotkeys.setdefault("<esc>", bridge.escape.emit)
        listener = keyboard.GlobalHotKeys(hotkeys)
        listener.daemon = True
        listener.start()

        return app.exec()
    finally:
        if "sync_manager" in locals() and sync_manager is not None:
            try:
                sync_manager.stop_background(flush=True)
            except Exception:  # noqa: BLE001, S110
                pass
        if "narrative_memory" in locals() and narrative_memory is not None:
            try:
                narrative_memory.close()
            except Exception:  # noqa: BLE001, S110
                pass
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
