from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from llm.backend import (  # noqa: E402
    GeminiExplainer,
    PersistentLLMCache,
    SceneAnalysis,
    compute_dhash,
    hamming_distance,
)
from morph.tokenizer import Morpheme  # noqa: E402
from review.store import LEECH_LAPSE_THRESHOLD, Saved, VocabStore  # noqa: E402
from review.study import ReviewSession  # noqa: E402
from review.view import PAGE_SIZE, ReviewWindow  # noqa: E402
from ui.overlay import Overlay  # noqa: E402


class _KeyEvent:
    def __init__(self, key: int, modifiers: int = 0) -> None:
        self._key = key
        self._modifiers = modifiers
        self.accepted = False

    def key(self) -> int:
        return self._key

    def modifiers(self) -> int:
        return self._modifiers

    def accept(self) -> None:
        self.accepted = True


def _fake_google_modules():
    google_mod = types.ModuleType("google")
    genai_mod = types.ModuleType("google.genai")
    types_mod = types.ModuleType("google.genai.types")

    class _HttpOptions:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _Part:
        @staticmethod
        def from_bytes(data=b"", mime_type="image/webp"):
            return (data, mime_type)

    class _Models:
        def generate_content(self, **_kwargs):
            return types.SimpleNamespace(text="")

    class _Client:
        def __init__(self, **_kwargs):
            self.models = _Models()

    types_mod.HttpOptions = _HttpOptions
    types_mod.GenerateContentConfig = _GenerateContentConfig
    types_mod.Part = _Part
    genai_mod.Client = _Client
    genai_mod.types = types_mod
    google_mod.genai = genai_mod
    return {
        "google": google_mod,
        "google.genai": genai_mod,
        "google.genai.types": types_mod,
    }


def _make_sample_text_box_image(cursor_color: int | None = None) -> Image.Image:
    img = Image.new("RGB", (240, 80), (20, 24, 38))
    draw = ImageDraw.Draw(img)
    # Draw fixed synthetic dialogue shapes
    draw.rectangle([16, 18, 80, 34], fill=(240, 240, 250))
    draw.rectangle([92, 18, 170, 34], fill=(220, 230, 255))
    draw.rectangle([16, 44, 130, 58], fill=(200, 220, 245))
    if cursor_color is not None:
        # Small cursor triangle/dot that changes pixels slightly without changing dialogue
        draw.rectangle([224, 62, 230, 68], fill=(cursor_color, cursor_color, cursor_color))
    return img


class AnkiConnectAndLeechTests(unittest.TestCase):
    def test_sync_ankiconnect_adds_and_updates_existing_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                store.save(Saved(surface="猫", lemma="猫", reading="ねこ", pos="名詞", gloss="고양이"))
                store.save(Saved(surface="犬", lemma="犬", reading="いぬ", pos="名詞", gloss="개"))

                calls: list[tuple[str, dict]] = []

                def _fake_urlopen(req, timeout=5.0):
                    body = json.loads(req.data.decode("utf-8"))
                    action = body["action"]
                    params = body["params"]
                    calls.append((action, params))
                    if action == "createDeck":
                        resp = {"result": 1, "error": None}
                    elif action == "addNotes":
                        resp = {"result": [101, None], "error": None}
                    elif action == "findNotes":
                        resp = {"result": [201, 202, 203], "error": None}
                    elif action == "notesInfo":
                        self.assertEqual(params["notes"], [201, 202, 203])
                        front = calls[1][1]["notes"][1]["fields"]["Front"]
                        resp = {
                            "result": [
                                {
                                    "noteId": 201,
                                    "modelName": "Basic",
                                    "tags": [],
                                    "fields": {"Front": {"value": front}},
                                },
                                {
                                    "noteId": 202,
                                    "modelName": "Basic",
                                    "tags": ["screen-translater"],
                                    "fields": {"Front": {"value": front}},
                                },
                                {
                                    "noteId": 203,
                                    "modelName": "Basic",
                                    "tags": ["screen-translater"],
                                    "fields": {
                                        "Front": {"value": front if ambiguous else "散歩"},
                                        "Back": {"value": front},
                                    },
                                },
                            ],
                            "error": None,
                        }
                    elif action == "updateNoteFields":
                        resp = {"result": None, "error": None}
                    else:
                        resp = {"result": None, "error": None}

                    class _Resp:
                        def __enter__(self):
                            return self

                        def __exit__(self, *args):
                            return False

                        def read(self):
                            return json.dumps(resp).encode("utf-8")

                    return _Resp()

                for ambiguous in (False, True):
                    with self.subTest(ambiguous=ambiguous):
                        calls.clear()
                        with patch("review.store.urllib.request.urlopen", side_effect=_fake_urlopen):
                            summary = store.sync_ankiconnect(deck_name="JPDeck")

                        self.assertEqual(
                            summary, {"added": 1, "updated": int(not ambiguous), "failed": int(ambiguous)}
                        )
                        actions = [action for action, _ in calls]
                        expected = ["createDeck", "addNotes", "findNotes", "notesInfo"]
                        if not ambiguous:
                            expected.append("updateNoteFields")
                            self.assertEqual(calls[-1][1]["note"]["id"], 202)
                        self.assertEqual(actions, expected)
            finally:
                store.close()

    def test_study_stats_and_automatic_leech_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                store.save(Saved(surface="難しい", lemma="難しい", reading="むずかしい", gloss="어렵다"))
                row = store.all()[0]
                row_id = row["id"]
                store.update_srs(
                    row_id,
                    due="2000-01-01",
                    interval=1,
                    ease=1.5,
                    reps=0,
                    lapses=LEECH_LAPSE_THRESHOLD - 1,
                )

                session = ReviewSession(store)
                session._reveal()
                session._grade(1)  # pushes lapses to LEECH_LAPSE_THRESHOLD

                updated = store.get_by_id(row_id)
                self.assertEqual(updated["starred"], 1)
                self.assertIn(row_id, session._leech_ids)

                stats = store.get_study_stats()
                self.assertEqual(stats["total"], 1)
                self.assertEqual(stats["starred"], 1)
                self.assertEqual(stats["leeches"], 1)
            finally:
                store.close()


class AutoWatchAndDragSelectionTests(unittest.TestCase):
    def test_auto_watch_retries_unchanged_frame_once_after_failure(self) -> None:
        from PySide6.QtCore import QRect
        from main import AUTO_WATCH_INTERVAL_MS, Bridge, CaptureCoordinator

        image = _make_sample_text_box_image()
        rect = QRect(0, 0, 240, 80)
        overlay = MagicMock()
        overlay._last_anchor_rect = rect
        now = [0.0]
        coord = CaptureCoordinator(
            overlay,
            MagicMock(),
            None,
            Bridge(),
            capture_rect_fn=lambda target: (image, target),
            clock=lambda: now[0],
        )
        coord.set_auto_watch(True)

        with patch("main.threading.Thread"), patch("main.QApplication.processEvents"):
            self.assertTrue(coord.poll_watch_region())
            first_request = coord.req_id
            coord.on_capture_failed(first_request, "")
            self.assertFalse(coord.poll_watch_region())

            now[0] += AUTO_WATCH_INTERVAL_MS / 1000
            self.assertTrue(coord.poll_watch_region())
            self.assertGreater(coord.req_id, first_request)
            coord.on_capture_failed(first_request, "")
            self.assertTrue(coord.busy)
            coord.on_capture_failed(coord.req_id, "")

            now[0] += 10
            self.assertFalse(coord.poll_watch_region())

    def test_overlay_auto_watch_toggle_and_drag_range_selection(self) -> None:
        from PySide6.QtCore import QRect, Qt

        overlay = Overlay()
        watched: list[bool] = []
        overlay.auto_watch_toggled.connect(watched.append)

        m1 = Morpheme(surface="気", lemma="気", reading="き", pos="名詞")
        m2 = Morpheme(surface="に", lemma="に", reading="に", pos="助詞")
        m3 = Morpheme(surface="入る", lemma="入る", reading="いる", pos="動詞")
        overlay.show_result("気に入る", [m1, m2, m3], QRect(0, 0, 120, 40), translation="마음에 들다")

        self.assertTrue(overlay._watch_btn.isVisible())
        self.assertTrue(overlay.toggle_auto_watch())
        overlay.keyPressEvent(_KeyEvent(Qt.Key.Key_W))
        self.assertEqual(watched, [True, False])

        # Drag across chips 0 -> 1 (since single-char particle 'に' was filtered out, 2 chips: 気, 入る)
        overlay.begin_chip_drag(0)
        overlay.drag_chip_to(1)
        overlay.end_chip_drag()
        self.assertEqual(overlay._current_saved.surface, "気入る")

    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_capture_coordinator_poll_watch_skips_similar_and_triggers_on_change(self) -> None:
        from PySide6.QtCore import QRect
        from main import Bridge, CaptureCoordinator

        img_a1 = _make_sample_text_box_image(cursor_color=10)
        img_a2 = _make_sample_text_box_image(cursor_color=250)  # tiny cursor flicker -> small dHash delta
        img_b = Image.new("RGB", (240, 80), (240, 240, 240))
        draw_b = ImageDraw.Draw(img_b)
        for y in range(10, 70, 8):
            draw_b.rectangle([10, y, 220, y + 3], fill=(10, 20, 40))

        rect = QRect(0, 0, 240, 80)
        frames = iter([(img_a1, rect), (img_a2, rect), (img_b, rect)])
        overlay = MagicMock()
        overlay._last_anchor_rect = rect
        coord = CaptureCoordinator(
            overlay=overlay,
            ocr=MagicMock(),
            explainer=MagicMock(),
            bridge=Bridge(),
            select_fn=lambda: None,
            capture_rect_fn=lambda _r: next(frames, None),
            one_shot=True,
        )
        coord.set_auto_watch(True)

        with patch.object(coord, "_start_analysis") as mock_start:
            # First frame triggers capture
            self.assertTrue(coord.poll_watch_region())
            coord.busy = False
            # Second frame with tiny cursor delta is skipped
            self.assertFalse(coord.poll_watch_region())
            # Third completely different dialogue frame triggers again
            self.assertTrue(coord.poll_watch_region())
            self.assertEqual(mock_start.call_count, 2)


class PerceptualDHashAndPersistentCacheTests(unittest.TestCase):
    def test_compute_dhash_tolerates_minor_cursor_change(self) -> None:
        img1 = _make_sample_text_box_image(cursor_color=10)
        img2 = _make_sample_text_box_image(cursor_color=250)
        dh1 = compute_dhash(img1)
        dh2 = compute_dhash(img2)
        self.assertNotEqual(dh1, 0)
        self.assertLessEqual(hamming_distance(dh1, dh2), 4)

    def test_similar_dialogue_images_are_analyzed_separately(self) -> None:
        img1 = _make_sample_text_box_image(cursor_color=10)
        img2 = img1.copy()
        ImageDraw.Draw(img2).line((38, 19, 38, 32), fill=(20, 24, 38), width=3)
        self.assertNotEqual(compute_dhash(img1), 0)
        self.assertLessEqual(hamming_distance(compute_dhash(img1), compute_dhash(img2)), 4)

        for persistent in (False, True):
            with self.subTest(persistent=persistent), tempfile.TemporaryDirectory() as tmpdir:
                with patch.dict(sys.modules, _fake_google_modules()):
                    db_path = Path(tmpdir) / "llm_cache.db"
                    explainer = GeminiExplainer(api_key="k", model="m")
                    if persistent:
                        cache = explainer.enable_persistent_cache(db_path)
                    explainer._gen = MagicMock(return_value=json.dumps({
                        "sentence": "大丈夫だ",
                        "translation": "괜찮아",
                        "words": [{"s": "大丈夫", "l": "大丈夫", "m": "괜찮음"}],
                    }))
                    try:
                        self.assertEqual(explainer.analyze_image(img1).translation, "괜찮아")
                    finally:
                        if persistent:
                            cache.close()

                    if persistent:
                        explainer = GeminiExplainer(api_key="k", model="m")
                        cache = explainer.enable_persistent_cache(db_path)
                    explainer._gen = MagicMock(return_value='{"sentence":"大変だ","translation":"큰일이야"}')
                    try:
                        self.assertEqual(explainer.analyze_image(img1.copy()).translation, "괜찮아")
                        if persistent:
                            self.assertEqual(explainer.explain("大丈夫", "大丈夫だ"), "괜찮음")
                        self.assertEqual(explainer.analyze_image(img2).translation, "큰일이야")
                        self.assertEqual(explainer.analyze_image(img2.copy()).translation, "큰일이야")
                        self.assertEqual(explainer._gen.call_count, 1)
                    finally:
                        if persistent:
                            cache.close()


class PaginationAndInPlaceEditTests(unittest.TestCase):
    def test_review_window_paginates_large_vocab_and_edits_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                total = PAGE_SIZE + 15
                for idx in range(total):
                    store.save(
                        Saved(
                            surface=f"単語{idx}",
                            lemma=f"単語{idx}",
                            reading=f"たんご{idx}",
                            pos="名詞",
                            gloss=f"뜻{idx}",
                        )
                    )

                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), PAGE_SIZE)
                self.assertTrue(win._btn_load_more.isVisible())

                added = win.load_more_cards()
                self.assertEqual(added, 15)
                self.assertEqual(len(win._card_widgets), total)
                self.assertFalse(win._btn_load_more.isVisible())

                target_card = win._card_widgets[0]
                sibling_card = win._card_widgets[1]
                store.update_word(target_card.row_id, explanation="수정된 뜻")

                fake_dlg = MagicMock()
                fake_dlg.exec.return_value = 1
                with patch("review.view.WordEditDialog", return_value=fake_dlg):
                    win._open_edit_dialog(target_card.row_id)

                self.assertIs(win._card_widgets[1], sibling_card)
                self.assertIsNot(win._card_widgets[0], target_card)
                self.assertIn("수정된 뜻", str(win._card_widgets[0]._row["explanation"]))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
