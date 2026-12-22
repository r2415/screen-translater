from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from llm.backend import (
    SHARED_GEMINI_KEY_STATE,
    Explainer,
    GeminiExplainer,
    GeminiFallbackExplainer,
    SceneAnalysis,
    _CachedTextExplainer,
    _SharedKeyState,
    build_explainer,
    encode_image_for_vision,
    extract_partial_scene,
)
from morph.tokenizer import (
    Morpheme,
    format_inline_furigana,
    merge_morphemes,
)
from ocr.segment import segment_lines
from ocr.vision import GeminiVisionFallbackOcr, build_vision_ocr
from review.store import Saved, VocabStore
from review.study import ReviewSession, mask_cloze_context, speak_japanese
from review.view import ReviewWindow
from ui.overlay import Overlay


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


def _fake_google_modules(stream_chunks: list[str] | None = None):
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

    class _Chunk:
        def __init__(self, text: str):
            self.text = text

    class _Models:
        def __init__(self, chunks):
            self._chunks = chunks

        def generate_content_stream(self, **_kwargs):
            return [_Chunk(c) for c in self._chunks]

        def generate_content(self, **_kwargs):
            return _Chunk("".join(self._chunks))

    class _Client:
        def __init__(self, **_kwargs):
            self.models = _Models(stream_chunks or [])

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


class StudyModeAndTtsTests(unittest.TestCase):
    def test_mask_cloze_context_replaces_surface_or_lemma(self) -> None:
        masked = mask_cloze_context("猫が屋根の上で寝ている", "寝て", "寝る")
        self.assertIn("[ ___ ]", masked)
        self.assertNotIn("寝て", masked)

        masked_lemma = mask_cloze_context("彼女が走る姿を見た", "走った", "走る")
        self.assertIn("[ ___ ]", masked_lemma)
        self.assertNotIn("走る", masked_lemma)

    def test_speak_japanese_returns_false_when_empty(self) -> None:
        self.assertFalse(speak_japanese("   "))

    def test_speak_japanese_passes_windows_text_through_stdin(self) -> None:
        spoken = "‘こんにちは’\n'またね'"
        with (
            patch("review.study.sys.platform", "win32"),
            patch("review.study.threading.Thread") as thread,
            patch("review.study.subprocess.Popen") as popen,
        ):
            self.assertTrue(speak_japanese(spoken))
            thread.call_args.kwargs["target"]()

        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertNotIn("こんにちは", command[-1])
        self.assertNotIn("またね", command[-1])
        popen.return_value.communicate.assert_called_once_with(spoken.encode("utf-8"), timeout=10)

    def test_review_session_modes_and_tts_shortcuts(self) -> None:
        from PySide6.QtCore import Qt

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            closing(VocabStore(Path(tmpdir) / "vocab.json")) as store,
        ):
            store.save(
                Saved(
                    surface="食べた",
                    lemma="食べる",
                    reading="たべる",
                    pos="動詞",
                    gloss="먹다",
                    context="朝ごはんを食べた。",
                )
            )
            win = ReviewSession(store)
            self.assertEqual(win._mode, "standard")
            self.assertEqual(win._surface.text(), "食べた")

            win.set_mode("cloze")
            self.assertEqual(win._mode, "cloze")
            self.assertIn("[ ___ ]", win._surface.text())

            win.set_mode("reverse")
            self.assertEqual(win._mode, "reverse")
            self.assertEqual(win._surface.text(), "먹다")

            win.keyPressEvent(_KeyEvent(Qt.Key.Key_M))
            self.assertEqual(win._mode, "standard")
            self.assertEqual(win._surface.text(), "食べた")

            with patch("review.study.speak_japanese", return_value=True) as mock_tts:
                win.keyPressEvent(_KeyEvent(Qt.Key.Key_P))
                mock_tts.assert_called_once()


class ContextAccumulationAndAnkiExportTests(unittest.TestCase):
    def test_save_accumulates_up_to_three_unique_contexts(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            closing(VocabStore(Path(tmpdir) / "vocab.json")) as store,
        ):
            for ctx in ["文1", "文2", "文2", "文3", "文4"]:
                store.save(
                    Saved(
                        surface="猫",
                        lemma="猫",
                        reading="ねこ",
                        pos="名詞",
                        gloss="고양이",
                        context=ctx,
                    )
                )
            rows = store.all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["context"].splitlines(), ["文1", "文2", "文3"])

    def test_export_anki_tsv_writes_tab_separated_cards(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            closing(VocabStore(Path(tmpdir) / "vocab.json")) as store,
        ):
            store.save(
                Saved(
                    surface="猫",
                    lemma="猫",
                    reading="ねこ",
                    pos="名詞",
                    gloss="고양이\t귀여움",
                    context="猫がいる。\n猫が寝る。",
                    jlpt="N5",
                )
            )
            out = Path(tmpdir) / "anki.tsv"
            count = store.export_anki_tsv(out)
            self.assertEqual(count, 1)
            text = out.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#separator:tab\n#html:true\n#tags column:6\n"))
            data_lines = [line for line in text.splitlines() if not line.startswith("#")]
            self.assertEqual(len(data_lines), 1)
            fields = data_lines[0].split("\t")
            self.assertEqual(len(fields), 6)
            self.assertEqual(fields[0], "猫")
            self.assertEqual(fields[1], "ねこ")
            self.assertEqual(fields[2], "고양이 귀여움")
            self.assertIn("猫がいる。<br>猫が寝る。", fields[3])
            self.assertEqual(fields[4], "N5")
            self.assertIn("JLPT::N5", fields[5])


class MergeMorphemesAndFuriganaTests(unittest.TestCase):
    def test_format_inline_furigana_and_merge_morphemes(self) -> None:
        m1 = Morpheme(surface="食", lemma="食", reading="しょく", pos="名詞")
        m2 = Morpheme(surface="事", lemma="事", reading="じ", pos="名詞")
        merged = merge_morphemes([m1, m2])
        self.assertEqual(merged.surface, "食事")
        self.assertEqual(merged.reading, "しょくじ")

        furi = format_inline_furigana("食事をする", [merged])
        self.assertIn("食事", furi)
        self.assertIn("(しょくじ)", furi)
        self.assertIn("する", furi)

    def test_overlay_furigana_toggle_and_shift_range_merge(self) -> None:
        from PySide6.QtCore import QRect, Qt

        dict_mock = MagicMock()
        dict_mock.lookup_word.return_value = "공부"
        explainer = MagicMock()
        explainer.get_cached_explanation.return_value = None

        overlay = Overlay(dictionary=dict_mock, explainer=explainer)
        m1 = Morpheme(surface="勉", lemma="勉", reading="べん", pos="名詞")
        m2 = Morpheme(surface="強", lemma="強", reading="きょう", pos="名詞")
        m3 = Morpheme(surface="する", lemma="する", reading="する", pos="動詞")

        overlay.show_result("勉強する", [m1, m2, m3], QRect(0, 0, 100, 40), translation="공부하다")

        self.assertEqual(overlay._text.text(), "勉強する")
        toggled = overlay.toggle_furigana()
        self.assertTrue(toggled)
        self.assertIn("勉", overlay._text.text())
        self.assertIn("(べん)", overlay._text.text())
        overlay.keyPressEvent(_KeyEvent(Qt.Key.Key_F))
        self.assertEqual(overlay._text.text(), "勉強する")

        overlay._chips[0].clicked.emit(m1)
        overlay._chips[1].shift_clicked.emit(m2)
        self.assertIn("勉強", overlay._d_title.text())
        self.assertEqual(overlay._current_saved.surface, "勉強")


class StreamingTranslationTests(unittest.TestCase):
    def test_extract_partial_scene_reads_unfinished_json(self) -> None:
        raw = '{"sentence": "猫が好き", "translation": "고양이를 좋아'
        sentence, tr = extract_partial_scene(raw)
        self.assertEqual(sentence, "猫が好き")
        self.assertEqual(tr, "고양이를 좋아")

    def test_gemini_explainer_streams_partial_then_parses_final(self) -> None:
        chunks = [
            '{"sentence": "猫", ',
            '"translation": "고양이", "words": []}',
        ]
        with patch.dict(sys.modules, _fake_google_modules(chunks)):
            expl = GeminiExplainer(api_key="k", model="m")
            seen: list[tuple[str, str]] = []
            scene = expl.analyze_image_stream(
                Image.new("RGB", (50, 50), "white"),
                on_partial=lambda s, tr: seen.append((s, tr)),
            )

        self.assertEqual(scene.sentence, "猫")
        self.assertEqual(scene.translation, "고양이")
        self.assertTrue(any(tr == "고양이" for _, tr in seen))

    def test_truncated_vision_stream_uses_ocr_and_is_not_cached(self) -> None:
        from main import _analyze_capture

        image = Image.new("RGB", (50, 50), "white")
        chunks = ['{"sentence": "不完全", "translation": "중간']
        ocr = MagicMock()
        ocr.ocr.return_value = "猫"

        with patch.dict(sys.modules, _fake_google_modules(chunks)), patch("main.tokenize", return_value=[]):
            explainer = GeminiExplainer(api_key="k", model="m")
            with patch.object(explainer, "analyze_text", return_value=SceneAnalysis(sentence="猫")):
                sentence, _, _ = _analyze_capture(image, ocr, explainer, True, on_partial=MagicMock())

            self.assertEqual(sentence, "猫")
            ocr.ocr.assert_called_once_with(image)
            chunks[:] = ['{"sentence":"犬","translation":"개"}']
            self.assertEqual(explainer.analyze_image_stream(image).sentence, "犬")

    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_capture_coordinator_forwards_partial_result(self) -> None:
        from main import Bridge, CaptureCoordinator

        overlay = MagicMock()
        coord = CaptureCoordinator(
            overlay=overlay,
            ocr=MagicMock(),
            explainer=MagicMock(),
            bridge=Bridge(),
            select_fn=lambda: None,
            capture_rect_fn=lambda r: None,
            one_shot=False,
        )
        coord.req_id = 3
        coord.on_partial_result(3, "日本語", "일본어", (10, 20, 30, 40))
        overlay.show_partial_translation.assert_called_once_with("日本語", "일본어", (10, 20, 30, 40))

        # Stale request is ignored.
        coord.on_partial_result(2, "old", "old", (0, 0, 10, 10))
        overlay.show_partial_translation.assert_called_once()


class SegmentationAndSmallImageTests(unittest.TestCase):
    def test_segment_lines_splits_vertical_columns_right_to_left(self) -> None:
        img = Image.new("L", (100, 300), 255)
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 20, 35, 260], fill=0)
        draw.rectangle([65, 20, 90, 260], fill=0)

        parts = segment_lines(img.convert("RGB"))
        self.assertEqual(len(parts), 2)
        self.assertLess(parts[0].width, 80)
        self.assertLess(parts[1].width, 80)

    def test_segment_lines_splits_multiline_horizontal_top_to_bottom(self) -> None:
        img = Image.new("L", (240, 120), 255)
        draw = ImageDraw.Draw(img)
        draw.rectangle([15, 10, 220, 42], fill=0)
        draw.rectangle([15, 78, 220, 110], fill=0)

        parts = segment_lines(img.convert("RGB"))
        self.assertEqual(len(parts), 2)

    def test_encode_image_for_vision_uses_high_quality_for_small_capture(self) -> None:
        small = Image.new("RGB", (120, 40), "white")
        qualities: list[int] = []
        orig_save = Image.Image.save

        def _spy_save(self_img, fp, *args, **kwargs):
            if "quality" in kwargs:
                qualities.append(kwargs["quality"])
            return orig_save(self_img, fp, *args, **kwargs)

        with patch.object(Image.Image, "save", _spy_save):
            encode_image_for_vision(small, webp_quality=80)
        self.assertTrue(qualities)
        self.assertGreaterEqual(qualities[0], 92)


class SharedStateAndConsolidationTests(unittest.TestCase):
    def test_explainer_and_vision_share_gemini_key_cooldown_state(self) -> None:
        env = {
            "PAID_LLM_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_API_KEY": "free-k",
            "GEMINI_API_KEY_PAID": "paid-k",
        }
        SHARED_GEMINI_KEY_STATE.free_blocked_until = 0.0
        SHARED_GEMINI_KEY_STATE.free_permanently_dead = False
        try:
            with (
                patch.dict(sys.modules, _fake_google_modules([])),
                patch.dict(os.environ, env, clear=False),
            ):
                expl = build_explainer()
                vis = build_vision_ocr()
                self.assertIsInstance(expl, GeminiFallbackExplainer)
                self.assertIsInstance(vis, GeminiVisionFallbackOcr)
                self.assertIs(expl._fb._state, SHARED_GEMINI_KEY_STATE)
                self.assertIs(vis._fb._state, SHARED_GEMINI_KEY_STATE)

                class _QuotaErr(Exception):
                    code = 429

                expl._fb._free.translate = MagicMock(side_effect=_QuotaErr("429 RESOURCE_EXHAUSTED"))
                expl._fb._paid.translate = MagicMock(return_value="ok")
                self.assertEqual(expl.translate("テスト"), "ok")

                # Because state is shared, Vision OCR skips the blocked free backend immediately.
                vis._fb._free.ocr = MagicMock(side_effect=AssertionError("free OCR should be skipped"))
                vis._fb._paid.ocr = MagicMock(return_value="paid-ocr")
                self.assertEqual(vis.ocr(Image.new("RGB", (20, 20), "white")), "paid-ocr")
                vis._fb._free.ocr.assert_not_called()
        finally:
            SHARED_GEMINI_KEY_STATE.free_blocked_until = 0.0
            SHARED_GEMINI_KEY_STATE.free_permanently_dead = False

    def test_cached_text_explainer_is_explainer_subclass(self) -> None:
        self.assertTrue(issubclass(_CachedTextExplainer, Explainer))
        self.assertIsInstance(_SharedKeyState(), _SharedKeyState)


class InPlaceVocabViewTests(unittest.TestCase):
    def test_toggle_star_and_delete_update_without_recreating_sibling_cards(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            closing(VocabStore(Path(tmpdir) / "vocab.json")) as store,
        ):
            store.save(Saved(surface="猫", lemma="猫", reading="ねこ", pos="名詞", gloss="고양이"))
            store.save(Saved(surface="犬", lemma="犬", reading="いぬ", pos="名詞", gloss="개"))

            win = ReviewWindow(store)
            win.reload()
            self.assertEqual(len(win._card_widgets), 2)
            cat_card_before = next(c for c in win._card_widgets if c._row["lemma"] == "猫")
            dog_card_before = next(c for c in win._card_widgets if c._row["lemma"] == "犬")

            win._toggle_star(cat_card_before.row_id, True)
            cat_card_after = next(c for c in win._card_widgets if c._row["lemma"] == "猫")
            self.assertIs(cat_card_before, cat_card_after)
            self.assertTrue(cat_card_after._starred)

            win._delete(cat_card_before.row_id)
            self.assertEqual(len(win._card_widgets), 1)
            self.assertIs(win._card_widgets[0], dog_card_before)


if __name__ == "__main__":
    unittest.main()
