"""미연시·게임 화면 일본어 번역 및 단어장 학습 도구 진입점.

동작 흐름:
    핫키(Alt+C) → 화면 영역 드래그 캡처
    → [원샷 모드] OpenAI GPT 비전 LLM(기본 gpt-6-luna) 단 1회 호출로
       (원문 전사 + 한국어 번역 + 단어별 읽기·기본형·품사·문맥뜻) 동시 추출
    → [보조 경로] ONE_SHOT_MODE=false 또는 원샷 비전 미인식 시 OpenAI GPT 비전 OCR +
       텍스트 분석(또는 로컬 fugashi 활용형 병합 토크나이저 + 오프라인 사전)
    → 반투명 FlowLayout 오버레이에 즉시 표시 (단어장 추가 및 SRS 복습 연동)

핫키 (기본값, .env 로 변경 가능):
    Alt+C  영역 캡처
    Alt+R  직전 영역 재캡처
    Alt+V  단어장 / SRS 복습
    Alt+X  종료
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from typing import Self

# 한국어 Windows 콘솔(cp949) 대비
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from pynput import keyboard
from PySide6.QtCore import QObject, QRect, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from capture.region_select import (
    cancel_active_selection,
    capture_rect,
    select_and_capture,
)
from config import (
    APP_DIR,
    CAPTURE_HOTKEY,
    DEFAULT_CAPTURE_HOTKEY,
    DEFAULT_QUIT_HOTKEY,
    DEFAULT_RECAPTURE_HOTKEY,
    DEFAULT_REVIEW_HOTKEY,
    ONE_SHOT_MODE,
    QUIT_HOTKEY,
    RECAPTURE_HOTKEY,
    REVIEW_HOTKEY,
    get_legacy_env_warning,
    get_openai_model,
    is_supabase_configured,
)
from dictionary.lookup import Dictionary
from llm.backend import (
    Explainer,
    _accepts_is_cancelled,
    _is_auth_error,
    _is_quota_error,
    _is_timeout_or_network_error,
    build_explainer,
    compute_dhash,
    hamming_distance,
    needs_prefetch,
)

AUTO_WATCH_INTERVAL_MS = 1200
AUTO_WATCH_DIFF_THRESHOLD = 6
SINGLE_INSTANCE_MUTEX_NAME = "Local\\ScreenTranslaterSingleInstance"
CAPTURE_HOTKEY_DEBOUNCE_SEC = 0.35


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
from ocr.base import call_ocr
from review.store import VocabStore
from review.supabase_sync import SupabaseConfig, SupabaseSyncManager
from review.view import ReviewWindow
from ui.overlay import Overlay


def _selftest() -> int:
    """frozen exe 검증: 핵심 런타임(PySide6/fugashi/jamdict/OpenAI 비전·LLM/단어장) 검증."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = getattr(QApplication, "instance", lambda: None)() or QApplication([])

    from ocr.vision import build_vision_ocr  # 비전 OCR 번들 검증

    toks = [m.surface for m in tokenize("食べました")]
    d = Dictionary()
    vocab = VocabStore()           # frozen DB 경로 쓰기 검증
    overlay = None
    try:
        explainer = build_explainer()  # .env 로드 검증
        vision = build_vision_ocr()    # 비전 OCR 구성 검증 (.env 키)
        overlay = Overlay(d, explainer, vocab)   # GUI 위젯 생성 검증
        print(
            f"SELFTEST OK | tokens {toks} | "
            f"dict {d.available()} | vocab {vocab.count()} | llm {'O' if explainer else 'X'} | "
            f"vision {'cfg' if vision else 'X'} | supabase {'cfg' if is_supabase_configured() else 'X'}"
        )
    finally:
        if overlay is not None and hasattr(overlay, "close"):
            overlay.close()
        vocab.close()
    del _app
    return 0


class Bridge(QObject):
    """핫키 리스너 스레드 / OCR·LLM 워커 스레드 → GUI 스레드로 안전하게 넘기는 시그널 다리."""

    capture = Signal()
    recapture = Signal()
    review = Signal()
    quit = Signal()
    escape = Signal()
    partial_result = Signal(int, str, str, object)  # (req_id, sentence, translation, rect)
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
    ):
        self.overlay = overlay
        self.ocr = ocr
        self.explainer = explainer
        self.bridge = bridge
        self._select_fn = select_fn
        self._capture_rect_fn = capture_rect_fn
        self._one_shot = one_shot
        self._cancel_selection_fn = cancel_selection_fn
        self._capture_cooldown_sec = capture_cooldown_sec
        self._clock = clock
        self._last_capture_cancel_ts: float | None = None
        self.busy = False
        self.req_id = 0
        self._analysis_lock = threading.Lock()
        self._analysis_running = False
        self._pending_analysis = None
        self.auto_watch_enabled = False
        self._watch_generation = 0
        self._last_captured_dhash: int | None = None
        self._last_watch_dhash: int | None = None
        self._watch_request_id: int | None = None
        self._watch_retry_at: float | None = None
        self._watch_retried = False

        self.bridge.partial_result.connect(self.on_partial_result)
        self.bridge.result.connect(self.on_result)
        self.bridge.capture_failed.connect(self.on_capture_failed)
        self.bridge.prefetch_done.connect(self.on_prefetch_done)
        if hasattr(self.bridge, "escape"):
            self.bridge.escape.connect(self.on_escape)
        if hasattr(self.overlay, "cancelled"):
            self.overlay.cancelled.connect(self.on_cancelled)
        if hasattr(self.overlay, "recapture_requested"):
            self.overlay.recapture_requested.connect(self.do_recapture)
        if hasattr(self.overlay, "auto_watch_toggled"):
            self.overlay.auto_watch_toggled.connect(self.set_auto_watch)

    def _hide_overlay_for_capture(self) -> None:
        if self.overlay.isVisible():
            self.overlay.hide()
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
        if self.overlay.isVisible() or getattr(self.overlay, "hidden_for_watch_capture", False) is True:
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
        self._start_analysis(image, captured_rect)

    def set_auto_watch(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.auto_watch_enabled != enabled:
            self._watch_generation += 1
        self.auto_watch_enabled = enabled
        if not self.auto_watch_enabled:
            self._last_watch_dhash = None
            self._watch_request_id = None
            self._watch_retry_at = None
            self._watch_retried = False
        elif self._last_watch_dhash is None and self._last_captured_dhash is not None:
            # 직전 캡처와 동일한 화면을 자동 감시 시작 직후 중복 호출하지 않도록 기준 해시 초기화
            self._last_watch_dhash = self._last_captured_dhash

    def _overlay_intersects_rect(self, target) -> bool:
        if not self.overlay.isVisible():
            return False
        try:
            geom = self.overlay.geometry()
            return (
                isinstance(geom, QRect)
                and isinstance(target, QRect)
                and geom.left() <= target.right()
                and target.left() <= geom.right()
                and geom.top() <= target.bottom()
                and target.top() <= geom.bottom()
            )
        except Exception:  # noqa: BLE001
            return False

    def poll_watch_region(self) -> bool:
        """화면이 바뀌거나 직전 화면의 재시도 시간이 되면 자동으로 분석한다."""
        if not self.auto_watch_enabled or self.busy:
            return False
        target = getattr(self.overlay, "_last_anchor_rect", None)
        if target is None:
            return False
        hide_overlay = self._overlay_intersects_rect(target)
        generation = self.req_id
        watch_generation = self._watch_generation

        def watch_is_current() -> bool:
            return (
                self.auto_watch_enabled
                and self.req_id == generation
                and self._watch_generation == watch_generation
            )

        self.busy = True
        try:
            if hide_overlay:
                self.overlay.hide_for_watch_capture()
                QApplication.processEvents()
                if not watch_is_current() or self._overlay_intersects_rect(target):
                    return False
            res = self._capture_rect_fn(target)
        except Exception:  # noqa: BLE001
            return False
        finally:
            try:
                if hide_overlay:
                    self.overlay.finish_watch_capture(restore=self.req_id == generation)
            finally:
                if self.req_id == generation:
                    self.busy = False
        if res is None or not watch_is_current():
            return False
        image, rect = res
        cur_dhash = compute_dhash(image)
        same_frame = (
            self._last_watch_dhash is not None
            and hamming_distance(cur_dhash, self._last_watch_dhash) < AUTO_WATCH_DIFF_THRESHOLD
        )
        if same_frame and (
            self._watch_retry_at is None or self._clock() < self._watch_retry_at
        ):
            return False
        self._last_watch_dhash = cur_dhash
        self._watch_retried = same_frame
        self._watch_retry_at = None
        self.busy = True
        self._start_analysis(image, rect, auto_watch=True)
        return True

    def _start_analysis(self, image, rect, *, auto_watch: bool = False) -> None:
        self.req_id += 1
        current_id = self.req_id
        self._watch_request_id = current_id if auto_watch else None
        dh = compute_dhash(image)
        if dh != 0:
            self._last_captured_dhash = dh
        self.overlay.show_loading(rect)
        QApplication.processEvents()
        try:
            with self._analysis_lock:
                if current_id != self.req_id:
                    return
                self._pending_analysis = (current_id, image, rect)
                if not self._analysis_running:
                    threading.Thread(target=self._drain_analysis, daemon=True).start()
                    self._analysis_running = True
        except RuntimeError as e:
            with self._analysis_lock:
                self._pending_analysis = None
            self.on_capture_failed(current_id, str(e))

    def _drain_analysis(self) -> None:
        while True:
            with self._analysis_lock:
                request = self._pending_analysis
                self._pending_analysis = None
                if request is None:
                    self._analysis_running = False
                    return
            self._ocr_worker(*request)

    def _ocr_worker(self, req_id: int, image, rect) -> None:
        def _is_cancelled() -> bool:
            return req_id != self.req_id

        def _on_partial(sent: str, trans: str) -> None:
            if not _is_cancelled() and (sent or trans):
                self.bridge.partial_result.emit(req_id, sent, trans, rect)

        try:
            text, morphs, translation = _analyze_capture(
                image, self.ocr, self.explainer, self._one_shot,
                on_partial=_on_partial, is_cancelled=_is_cancelled,
            )
            if _is_cancelled():
                return
            if not text.strip():
                self.bridge.capture_failed.emit(req_id, "")
                return
            self.bridge.result.emit(req_id, text, morphs, rect, translation)
            if (
                self.explainer is not None
                and hasattr(self.explainer, "prefetch_explanations")
                and needs_prefetch(morphs)
            ):
                def _prefetch_task(rid: int, sent: str, m_list: list):
                    try:
                        if rid != self.req_id:
                            return
                        prefetch = self.explainer.prefetch_explanations
                        if _accepts_is_cancelled(prefetch):
                            res = prefetch(sent, m_list, is_cancelled=lambda: rid != self.req_id)
                        else:
                            res = prefetch(sent, m_list)
                        if res and rid == self.req_id:
                            self.bridge.prefetch_done.emit(rid, sent, res)
                    except Exception as ex:  # noqa: BLE001
                        print(f"프리페치 실패: {ex}", file=sys.stderr)

                threading.Thread(
                    target=_prefetch_task,
                    args=(req_id, text, morphs),
                    daemon=True,
                ).start()
        except Exception as e:  # noqa: BLE001
            if not _is_cancelled():
                traceback.print_exc()
                self.bridge.capture_failed.emit(req_id, str(e))

    def on_cancelled(self) -> None:
        """로딩 중 사용자가 Esc로 취소한 즉시 busy 잠금을 풀고 진행 중 요청 무효화."""
        with self._analysis_lock:
            self.req_id += 1
            self._pending_analysis = None
        self._watch_request_id = None
        self.busy = False

    def on_partial_result(self, req_id: int, sentence: str, translation: str, rect) -> None:
        if req_id != self.req_id:
            return
        if hasattr(self.overlay, "show_partial_translation"):
            self.overlay.show_partial_translation(sentence, translation, rect)

    def on_result(self, req_id: int, text: str, morphs, rect, translation: str) -> None:
        if req_id != self.req_id:
            return
        self._watch_request_id = None
        try:
            self.overlay.show_result(text, morphs, rect, translation=translation)
        finally:
            self.busy = False

    def on_capture_failed(self, req_id: int, msg: str) -> None:
        if req_id != self.req_id:
            return
        if req_id == self._watch_request_id:
            self._watch_request_id = None
            if not self._watch_retried:
                self._watch_retry_at = self._clock() + AUTO_WATCH_INTERVAL_MS / 1000
        if msg:
            print(f"캡처/인식 실패: {msg}", file=sys.stderr)
        self.overlay.hide()
        self.busy = False

    def on_prefetch_done(self, req_id: int, sentence: str, explanations) -> None:
        if req_id != self.req_id:
            return
        self.overlay.update_prefetched_explanations(sentence, explanations)


def _setup_tray(
    app: QApplication,
    overlay: Overlay,
    bridge: Bridge,
    open_review_fn,
    show_last_fn=None,
):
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
        act_last.triggered.connect(
            show_last_fn if callable(show_last_fn) else overlay.show_last_result
        )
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


def _should_abort_one_shot_fallback(exc: Exception) -> bool:
    """동일 GPT 엔드포인트에 대한 연쇄 재호출을 막아야 하는 오류인지 판별."""
    return bool(
        _is_auth_error(exc)
        or _is_quota_error(exc)
        or _is_timeout_or_network_error(exc)
    )


def _analyze_capture(image, ocr, explainer, one_shot: bool, on_partial=None, *, is_cancelled=lambda: False):
    """워커 스레드용 분석 파이프라인: (text, morphs, translation) 반환.

    1순위: one_shot=True 이고 explainer 가 있으면 analyze_image_stream(또는 analyze_image)
          1회 호출로 원문 + 번역 + 단어 리스트를 한 번에 가져온다.
          인증/할당량/타임아웃/네트워크 오류 시 동일 GPT API 연쇄 재호출을 막기 위해 즉시 빈 결과를 반환한다.
    2순위: one_shot=False 이거나 원샷이 빈 sentence/비-인프라 오류를 반환한 경우에만
          call_ocr(ocr, image) 로 원문을 읽은 뒤 analyze_text 또는 로컬 tokenize(text) 로 폴백한다.
          ocr 가 None 이면 call_ocr() 를 호출하지 않고 안전하게 빈 결과를 반환한다.
    """
    if is_cancelled():
        return "", [], ""

    if one_shot and explainer is not None:
        try:
            if isinstance(explainer, Explainer):
                if on_partial is not None:
                    scene = explainer.analyze_image_stream(
                        image, on_partial=on_partial, is_cancelled=is_cancelled
                    )
                else:
                    scene = explainer.analyze_image(image, is_cancelled=is_cancelled)
            else:
                scene = explainer.analyze_image(image)
            if is_cancelled():
                return "", [], ""
            if scene and scene.sentence.strip():
                morphs = scene.morphs if scene.morphs else tokenize(scene.sentence)
                return scene.sentence, morphs, scene.translation
        except Exception as e:  # noqa: BLE001
            if is_cancelled():
                return "", [], ""
            if _should_abort_one_shot_fallback(e):
                print(f"원샷 비전 분석 실패(동일 API 재호출 중단): {e}", file=sys.stderr)
                return "", [], ""
            if ocr is None:
                print(f"원샷 비전 분석 실패(OCR 엔진 없음): {e}", file=sys.stderr)
                return "", [], ""
            print(f"원샷 비전 분석 실패 → OCR 폴백 전환: {e}", file=sys.stderr)

    if is_cancelled():
        return "", [], ""
    if ocr is None:
        print(
            "OCR 엔진 없음: .env 에 OPENAI_API_KEY 를 설정하세요.",
            file=sys.stderr,
        )
        return "", [], ""
    try:
        text = (call_ocr(ocr, image, is_cancelled=is_cancelled) or "").strip()
    except Exception:
        if is_cancelled():
            return "", [], ""
        raise
    if not text or is_cancelled():
        return "", [], ""

    if one_shot and explainer is not None:
        try:
            if _accepts_is_cancelled(explainer.analyze_text):
                scene = explainer.analyze_text(text, is_cancelled=is_cancelled)
            else:
                scene = explainer.analyze_text(text)
            if is_cancelled():
                return "", [], ""
            if scene:
                final_text = scene.sentence.strip() or text
                morphs = scene.morphs if scene.morphs else tokenize(final_text)
                return final_text, morphs, scene.translation
        except Exception as e:  # noqa: BLE001
            if is_cancelled():
                return "", [], ""
            print(f"원샷 텍스트 분석 실패 → 로컬 형태소 분석 폴백: {e}", file=sys.stderr)

    if is_cancelled():
        return "", [], ""
    return text, tokenize(text), ""


def _build_safe_hotkeys(
    entries: list[tuple[str, str, str, object]],
    *,
    escape_cb=None,
    parser=None,
) -> dict[str, object]:
    """명시적으로 지정한 핫키를 먼저 등록하고 비어 있는 조합에만 기본값을 사용한다."""
    parse_fn = parser if parser is not None else keyboard.HotKey.parse
    hotkeys: dict[str, object] = {}
    registered = set()

    def register(key: str, callback: object) -> None:
        combination = frozenset(parse_fn(key) or (key,))
        if combination in registered:
            raise ValueError("이미 등록된 키 조합")
        registered.add(combination)
        hotkeys[key] = callback

    if escape_cb is not None:
        register("<esc>", escape_cb)
    defaults = []
    for label, configured, default_key, callback in entries:
        key = (configured or "").strip()
        if key:
            try:
                register(key, callback)
                continue
            except Exception as e:  # noqa: BLE001
                print(f"핫키 설정({label}={key!r}: {e}) → 기본값 시도", file=sys.stderr)
        defaults.append((label, default_key, callback))

    for label, key, callback in defaults:
        try:
            register(key, callback)
        except Exception as e:  # noqa: BLE001
            print(f"핫키 등록 생략({label}={key!r}: {e})", file=sys.stderr)
    return hotkeys


def _shutdown_resources(
    *,
    cancel_selection_fn=cancel_active_selection,
    watch_timer=None,
    listener=None,
    tray=None,
    overlay=None,
    review_window=None,
    sync_manager=None,
    vocab=None,
    explainer=None,
) -> None:
    """앱 종료 시 중첩 선택 루프·핫키 훅·트레이·창·DB 리소스를 멱등하게 정리."""
    for fn in (
        cancel_selection_fn,
        getattr(watch_timer, "stop", None),
        getattr(listener, "stop", None),
        getattr(tray, "hide", None),
    ):
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001, S110
                pass
    if overlay is not None:
        try:
            if hasattr(overlay, "_on_close_clicked"):
                overlay._on_close_clicked()
            else:
                overlay.close()
        except Exception:  # noqa: BLE001, S110
            pass
    if review_window is not None:
        try:
            session = getattr(review_window, "_session", None)
            if session is not None and hasattr(session, "close"):
                session.close()
            if hasattr(review_window, "stop_refine"):
                review_window.stop_refine()
            review_window.close()
        except Exception:  # noqa: BLE001, S110
            pass
    if sync_manager is not None:
        try:
            if vocab is not None:
                vocab.set_change_listener(None)
            sync_manager.stop(flush=True, timeout_sec=3.0)
        except Exception:  # noqa: BLE001, S110
            pass
    for obj in (explainer, vocab):
        close_fn = getattr(obj, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:  # noqa: BLE001, S110
                pass


def _emit_legacy_env_warning(stream=None) -> bool:
    """OPENAI_API_KEY 미설정 상태에서 레거시 키가 남아 있으면 stderr에 1회 경고 출력."""
    warning = get_legacy_env_warning()
    if not warning:
        return False
    print(f"[경고] {warning}", file=sys.stderr if stream is None else stream)
    return True


def _format_llm_status(explainer) -> str:
    """시작 콘솔용 LLM 상태 문자열(모델명 또는 OPENAI_API_KEY 안내)."""
    if not explainer:
        return "X(.env OPENAI_API_KEY 설정)"
    model = getattr(explainer, "_model", None)
    if not isinstance(model, str) or not model.strip():
        model = get_openai_model()
    return f"O({model.strip()})"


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
        _emit_legacy_env_warning()

        # OPENAI_API_KEY 있으면 OpenAI GPT 비전 OCR, 없으면 None (화면 캡처 번역 비활성)
        ocr = build_ocr()

        # 오프라인 사전 (JMdict + KANJIDIC2 + 내장 한국어 한자 훈음 테이블)
        dictionary = None
        try:
            d = Dictionary()
            if d.available() or d.has_hanja_kr():
                dictionary = d
        except Exception as e:  # noqa: BLE001
            print("사전 로드 실패:", e)
        if dictionary is None or not dictionary.available():
            print(
                "사전 DB 없음 → `python tools/setup_jamdict_db.py` 실행 필요 "
                "(한자 음독/훈독 생략, 내장 한국어 훈음만 사용)"
            )

        # OpenAI GPT LLM 백엔드 (기본 gpt-6-luna) + SQLite 영속 캐시 연결
        explainer = build_explainer()
        if explainer is not None and hasattr(explainer, "enable_persistent_cache"):
            try:
                explainer.enable_persistent_cache(APP_DIR / "llm_cache.db")
            except Exception as e:  # noqa: BLE001
                print(f"영속 LLM 캐시 초기화 실패(메모리 캐시만 사용): {e}", file=sys.stderr)
        vocab = VocabStore()
        sync_manager = None
        try:
            sync_config = SupabaseConfig.from_env()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
        else:
            if sync_config is not None:
                sync_manager = SupabaseSyncManager(vocab, sync_config)
                vocab.set_change_listener(sync_manager.schedule_sync)

        if ONE_SHOT_MODE and explainer:
            mode_str = "원샷(1회호출)"
        elif ocr is not None:
            mode_str = "비전OCR+온디맨드"
        else:
            mode_str = "단어장/사전 전용"
        dict_str = (
            "O"
            if (dictionary and dictionary.available())
            else ("훈음만" if dictionary else "X")
        )
        print(
            f"준비 완료.  사전:{dict_str}  "
            f"LLM:{_format_llm_status(explainer)}  "
            f"모드:{mode_str}  단어장:{vocab.count()}개  Supabase:{'O' if sync_manager else 'X'}"
        )
        print(
            f"  캡처: {CAPTURE_HOTKEY}\n  재캡처: {RECAPTURE_HOTKEY}\n"
            f"  단어장: {REVIEW_HOTKEY}\n  종료: {QUIT_HOTKEY}"
        )

        overlay = Overlay(dictionary, explainer, vocab)
        review_window = {"w": None}
        bridge = Bridge()
        coordinator = CaptureCoordinator(overlay, ocr, explainer, bridge, one_shot=ONE_SHOT_MODE)
        _tray = None
        _watch_timer = None
        listener = None
        cleaned_up = {"done": False}

        def cleanup_once() -> None:
            if cleaned_up["done"]:
                return
            cleaned_up["done"] = True
            _shutdown_resources(
                cancel_selection_fn=cancel_active_selection,
                watch_timer=_watch_timer,
                listener=listener,
                tray=_tray,
                overlay=overlay,
                review_window=review_window["w"],
                sync_manager=sync_manager,
                vocab=vocab,
                explainer=explainer,
            )

        def open_review() -> None:
            if coordinator.busy:
                return
            if review_window["w"] is None:
                review_window["w"] = ReviewWindow(vocab, explainer=explainer, sync_manager=sync_manager)
            w = review_window["w"]
            w.reload()
            if w.isMinimized():
                w.showNormal()
            else:
                w.show()
            w.raise_()
            w.activateWindow()

        def quit_app() -> None:
            cleanup_once()
            app.quit()

        bridge.capture.connect(coordinator.do_capture)
        bridge.recapture.connect(coordinator.do_recapture)
        bridge.review.connect(open_review)
        bridge.quit.connect(quit_app)

        def show_last_if_idle() -> None:
            if not coordinator.busy:
                overlay.show_last_result()

        _tray = _setup_tray(app, overlay, bridge, open_review, show_last_fn=show_last_if_idle)

        try:
            from PySide6.QtCore import QTimer

            if callable(QTimer):
                _watch_timer = QTimer(app)
                _watch_timer.setInterval(AUTO_WATCH_INTERVAL_MS)
                _watch_timer.timeout.connect(coordinator.poll_watch_region)
                _watch_timer.start()
        except Exception:  # noqa: BLE001
            _watch_timer = None

        hotkeys = _build_safe_hotkeys(
            [
                ("CAPTURE_HOTKEY", CAPTURE_HOTKEY, DEFAULT_CAPTURE_HOTKEY, _make_debounced(bridge.capture.emit)),
                ("RECAPTURE_HOTKEY", RECAPTURE_HOTKEY, DEFAULT_RECAPTURE_HOTKEY, _make_debounced(bridge.recapture.emit)),
                ("REVIEW_HOTKEY", REVIEW_HOTKEY, DEFAULT_REVIEW_HOTKEY, _make_debounced(bridge.review.emit)),
                ("QUIT_HOTKEY", QUIT_HOTKEY, DEFAULT_QUIT_HOTKEY, bridge.quit.emit),
            ],
            escape_cb=bridge.escape.emit,
        )
        listener = keyboard.GlobalHotKeys(hotkeys)
        listener.daemon = True
        listener.start()

        try:
            if sync_manager is not None:
                sync_manager.sync_async()
            return app.exec()
        finally:
            cleanup_once()
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
