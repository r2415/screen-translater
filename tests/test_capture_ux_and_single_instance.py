from __future__ import annotations

import os
import threading
import time
import types
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from capture import region_select
from main import (
    CAPTURE_HOTKEY_DEBOUNCE_SEC,
    Bridge,
    CaptureCoordinator,
    SingleInstanceGuard,
    _make_debounced,
)
from ui.overlay import Overlay


class _DummyScreen:
    def devicePixelRatio(self) -> float:
        return 1.0

    def geometry(self) -> QRect:
        return QRect(0, 0, 640, 480)

    def grabWindow(self, _wid: int) -> QPixmap:
        return QPixmap(640, 480)


class CaptureUxAndSingleInstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_single_instance_guard_blocks_duplicate_and_reacquires_after_release(self) -> None:
        name = f"Local\\ScreenTranslaterTest_{os.getpid()}_{time.monotonic_ns()}"
        g1 = SingleInstanceGuard(name=name)
        g2 = SingleInstanceGuard(name=name)
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g2.acquire())
            g1.release()
            self.assertTrue(g2.acquire())
        finally:
            g2.release()
            g1.release()

    def test_make_debounced_drops_rapid_repeats_and_allows_after_cooldown(self) -> None:
        now = [0.0]
        calls: list[float] = []
        debounced = _make_debounced(lambda: calls.append(now[0]), cooldown_sec=0.35, clock=lambda: now[0])

        debounced()
        now[0] = 0.10
        debounced()
        now[0] = 0.34
        debounced()
        now[0] = 0.36
        debounced()

        self.assertEqual(calls, [0.0, 0.36])

    def test_capture_coordinator_cooldown_after_cancel_and_global_escape(self) -> None:
        ov = Overlay(dictionary=None, explainer=None)
        bridge = Bridge()
        ocr = MagicMock()

        now = [10.0]
        select_calls: list[float] = []
        cancel_sel = MagicMock(return_value=False)

        def _fake_select():
            select_calls.append(now[0])  # returns None to simulate user cancel

        coord = CaptureCoordinator(
            overlay=ov,
            ocr=ocr,
            explainer=None,
            bridge=bridge,
            select_fn=_fake_select,
            capture_rect_fn=lambda r: (Image.new("RGB", (20, 20)), r),
            one_shot=False,
            cancel_selection_fn=cancel_sel,
            capture_cooldown_sec=CAPTURE_HOTKEY_DEBOUNCE_SEC,
            clock=lambda: now[0],
        )

        coord.do_capture()
        self.assertFalse(coord.busy)
        self.assertEqual(len(select_calls), 1)

        # Within cooldown after cancel -> dropped
        now[0] += 0.20
        coord.do_capture()
        self.assertEqual(len(select_calls), 1)

        # After cooldown -> allowed
        now[0] += 0.25
        coord.do_capture()
        self.assertEqual(len(select_calls), 2)

        # on_escape cancels active RegionSelector first without touching overlay
        cancel_sel.return_value = True
        ov.show_loading(QRect(0, 0, 200, 60))
        self.assertTrue(ov.isVisible())
        coord.on_escape()
        self.assertTrue(ov.isVisible())

        # When no active RegionSelector, on_escape closes loading overlay & clears busy
        cancel_sel.return_value = False
        coord.busy = True
        prev_req = coord.req_id
        coord.on_escape()
        self.assertFalse(ov.isVisible())
        self.assertFalse(coord.busy)
        self.assertNotEqual(coord.req_id, prev_req)

        # Calling on_escape when neither selector nor overlay is active is a clean no-op
        coord.on_escape()
        self.assertFalse(ov.isVisible())
        ov.close()

    def test_cancelled_capture_skips_fallback_and_keeps_only_latest_recapture(self) -> None:
        initial_started = threading.Event()
        release_initial = threading.Event()
        latest_started = threading.Event()
        overlay = MagicMock()
        bridge = Bridge()
        ocr = MagicMock()
        explainer = MagicMock()
        rect = QRect(0, 0, 200, 60)
        images = iter(("initial", "cancelled", "latest"))

        def analyze_image(image):
            if image == "initial":
                initial_started.set()
                release_initial.wait(3.0)
                return None
            if image == "latest":
                latest_started.set()
            return types.SimpleNamespace(sentence=image, morphs=[], translation="번역")

        explainer.analyze_image.side_effect = analyze_image
        coord = CaptureCoordinator(
            overlay,
            ocr,
            explainer,
            bridge,
            capture_rect_fn=lambda target: (next(images), target),
            one_shot=True,
        )

        with patch("main.tokenize", return_value=[]):
            try:
                coord.do_recapture(rect)
                self.assertTrue(initial_started.wait(2.0))
                for _ in range(2):
                    coord.on_cancelled()
                    self.assertFalse(coord.busy)
                    coord.do_recapture(rect)
                self.assertFalse(latest_started.wait(0.1))
            finally:
                release_initial.set()

            self.assertTrue(latest_started.wait(2.0))
            deadline = time.monotonic() + 2.0
            while not overlay.show_result.called and time.monotonic() < deadline:
                self._app.processEvents()
                time.sleep(0.01)

        self.assertEqual(
            [call.args[0] for call in explainer.analyze_image.call_args_list],
            ["initial", "latest"],
        )
        ocr.ocr.assert_not_called()
        overlay.show_result.assert_called_once_with("latest", [], rect, translation="번역")
        self.assertFalse(coord.busy)

    def test_region_selector_focus_policy_esc_cancel_and_reentrancy_guard(self) -> None:
        dummy_screen = _DummyScreen()
        with (
            patch.object(region_select.QGuiApplication, "screenAt", return_value=dummy_screen),
            patch.object(region_select.QGuiApplication, "primaryScreen", return_value=dummy_screen),
        ):
            sel = region_select.RegionSelector()
            self.assertEqual(sel.focusPolicy(), Qt.FocusPolicy.StrongFocus)

            sel.grabKeyboard = MagicMock()
            sel.releaseKeyboard = MagicMock()

            fake_loop = types.SimpleNamespace(
                _running=False,
                exec=lambda: setattr(fake_loop, "_running", True),
                isRunning=lambda: fake_loop._running,
                quit=lambda: setattr(fake_loop, "_running", False),
            )

            # Simulate ESC during _loop.exec via grabKeyboard/releaseKeyboard verification
            def _exec_and_esc():
                fake_loop._running = True
                evt = MagicMock()
                evt.key.return_value = Qt.Key.Key_Escape
                sel.keyPressEvent(evt)

            fake_loop.exec = _exec_and_esc
            sel._loop = fake_loop
            rect = sel.get_selection()
            self.assertIsNone(rect)
            sel.grabKeyboard.assert_called_once()
            sel.releaseKeyboard.assert_called_once()
            self.assertTrue(sel._finished)

            # Test cancel_active_selection and select_and_capture re-entrancy guard
            sel2 = region_select.RegionSelector()
            sel2._loop = types.SimpleNamespace(
                isRunning=lambda: False,
                quit=lambda: None,
            )
            region_select._active_selector = sel2
            try:
                self.assertIsNone(region_select.select_and_capture())
                self.assertTrue(region_select.cancel_active_selection())
                self.assertTrue(sel2._finished)
                self.assertIsNone(sel2.sel_rect)
            finally:
                region_select._active_selector = None
                sel2.close()


if __name__ == "__main__":
    unittest.main()
