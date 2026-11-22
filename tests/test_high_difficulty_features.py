from __future__ import annotations

import json
import os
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
                        resp = {"result": [202], "error": None}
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

                with patch("review.store.urllib.request.urlopen", side_effect=_fake_urlopen):
                    summary = store.sync_ankiconnect(deck_name="JPDeck")

                self.assertEqual(summary, {"added": 1, "updated": 1, "failed": 0})
                actions = [a for a, _ in calls]
                self.assertEqual(actions, ["createDeck", "addNotes", "findNotes", "updateNoteFields"])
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

    def test_explainer_exact_image_hash_hit_and_persistent_sqlite_cache(self) -> None:
        img1 = _make_sample_text_box_image(cursor_color=10)
        img2 = _make_sample_text_box_image(cursor_color=250)
        self.assertLessEqual(hamming_distance(compute_dhash(img1), compute_dhash(img2)), 4)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "llm_cache.db"
            with patch.dict(sys.modules, _fake_google_modules()):
                expl1 = GeminiExplainer(api_key="k", model="m")
                p1 = expl1.enable_persistent_cache(db_path)
                try:
                    expl1._gen = MagicMock(
                        side_effect=[
                            '{"sentence":"大丈夫だ","translation":"괜찮아","words":[{"s":"大丈夫","l":"大丈夫","r":"だいじょうぶ","p":"形状詞","m":"괜찮음","j":"N4"}]}',
                            '{"sentence":"本当か","translation":"진짜야","words":[{"s":"本当","l":"本当","r":"ほんとう","p":"名詞","m":"진실","j":"N4"}]}',
                            '{"sentence":"大丈夫だ","translation":"괜찮아(재번역)","words":[{"s":"大丈夫","l":"大丈夫","r":"だいじょうぶ","p":"形状詞","m":"괜찮음","j":"N4"}]}',
                        ]
                    )
                    s1 = expl1.analyze_image(img1)
                    self.assertEqual(s1.sentence, "大丈夫だ")
                    self.assertEqual(expl1._gen.call_count, 1)

                    # Identical image hits in-memory exact cache (0 extra API calls)
                    s1_cached = expl1.analyze_image(img1)
                    self.assertEqual(s1_cached.translation, "괜찮아")
                    self.assertEqual(expl1._gen.call_count, 1)

                    # Different image bytes must NOT hit previous translation via fuzzy dHash
                    s2 = expl1.analyze_image(img2)
                    self.assertEqual(s2.sentence, "本当か")
                    self.assertEqual(s2.translation, "진짜야")
                    self.assertEqual(expl1._gen.call_count, 2)

                    # Explicit bypass_cache=True forces fresh analysis even on identical image and updates cache
                    s1_forced = expl1.analyze_image(img1, bypass_cache=True)
                    self.assertEqual(s1_forced.translation, "괜찮아(재번역)")
                    self.assertEqual(expl1._gen.call_count, 3)
                finally:
                    p1.close()

                # New instance reading same SQLite persistent cache hits 0 API calls on exact img1
                expl2 = GeminiExplainer(api_key="k", model="m")
                p2 = expl2.enable_persistent_cache(db_path)
                try:
                    expl2._gen = MagicMock(
                        return_value='{"sentence":"大丈夫だ","translation":"괜찮아(강제)","words":[]}'
                    )
                    s3 = expl2.analyze_image(img1)
                    self.assertEqual(s3.sentence, "大丈夫だ")
                    self.assertEqual(s3.translation, "괜찮아(재번역)")
                    self.assertEqual(expl2._gen.call_count, 0)
                    self.assertEqual(expl2.explain("大丈夫", "大丈夫だ"), "괜찮음")

                    # bypass_cache=True on new instance forces fresh call despite persistent cache
                    s3_forced = expl2.analyze_image(img1, bypass_cache=True)
                    self.assertEqual(s3_forced.translation, "괜찮아(강제)")
                    self.assertEqual(expl2._gen.call_count, 1)
                finally:
                    p2.close()

    def test_build_explainer_enables_persistent_cache_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {
                "LLM_BACKEND": "gemini",
                "GEMINI_API_KEY": "fake-free-key",
                "GEMINI_API_KEY_PAID": "",
                "OPENAI_API_KEY": "",
            }
            with (
                patch.dict(sys.modules, _fake_google_modules()),
                patch.dict(os.environ, env, clear=False),
                patch("llm.backend.APP_DIR", Path(tmpdir)),
            ):
                from llm.backend import build_explainer

                expl = build_explainer()
                self.assertIsNotNone(expl)
                self.assertIsNotNone(expl._persistent_cache)
                try:
                    self.assertTrue((Path(tmpdir) / "llm_cache.db").exists())
                finally:
                    expl._persistent_cache.close()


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
                win.show()
                win.reload()
                self.assertEqual(len(win._card_widgets), PAGE_SIZE)
                self.assertTrue(win._btn_load_more.isVisible())

                deleted_id = win._card_widgets[-1].row_id
                win._delete(deleted_id)
                self.assertEqual(win._count.text(), f"총 {total - 1}개")
                self.assertEqual(len(win._card_widgets), PAGE_SIZE - 1)
                self.assertEqual(len(win._filtered_rows), total - 1)

                added = win.load_more_cards()
                self.assertEqual(added, 15)
                self.assertEqual(len(win._card_widgets), total - 1)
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
                win.close()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
