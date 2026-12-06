import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from llm.backend import (  # noqa: E402
    ONE_SHOT_TEXT_PROMPT,
    ONE_SHOT_VISION_PROMPT,
    Explainer,
    GeminiExplainer,
    RefinedEntry,
    SceneAnalysis,
    needs_prefetch,
    parse_scene_json,
)
from morph.tokenizer import Morpheme  # noqa: E402
from review.store import Saved, VocabStore  # noqa: E402
from ui.overlay import Overlay  # noqa: E402


class TestLowDifficultyFeatures(unittest.TestCase):
    # ---------- [3-1] 원샷 프롬프트 경량화(sentence/translation 2필드) 및 세로쓰기 지침 ----------
    def test_one_shot_prompts_include_meaning_and_jlpt(self):
        self.assertIn('"sentence"', ONE_SHOT_VISION_PROMPT)
        self.assertIn('"translation"', ONE_SHOT_VISION_PROMPT)
        self.assertIn("가장 오른쪽 열부터 왼쪽 열", ONE_SHOT_VISION_PROMPT)
        self.assertNotIn('"words"', ONE_SHOT_VISION_PROMPT)
        self.assertNotIn('"m":', ONE_SHOT_VISION_PROMPT)
        self.assertNotIn('"j":', ONE_SHOT_VISION_PROMPT)
        self.assertIn('"sentence"', ONE_SHOT_TEXT_PROMPT)
        self.assertIn('"translation"', ONE_SHOT_TEXT_PROMPT)
        self.assertNotIn('"words"', ONE_SHOT_TEXT_PROMPT)

    def test_parse_scene_json_extracts_meaning_and_jlpt(self):
        raw = '''{
            "sentence": "裏切りは許さない。",
            "translation": "배신은 용서하지 않아.",
            "words": [
                {"s": "裏切り", "l": "裏切り", "r": "うらぎり", "p": "名詞", "m": "배신", "j": "n1"},
                {"s": "許さない", "l": "許す", "r": "ゆるさない", "p": "動詞", "m": "용서하다(부정)", "j": "N3"}
            ]
        }'''
        scene = parse_scene_json(raw)
        self.assertEqual(len(scene.morphs), 2)
        self.assertEqual(scene.morphs[0].meaning, "배신")
        self.assertEqual(scene.morphs[0].jlpt, "N1")
        self.assertEqual(scene.morphs[1].meaning, "용서하다(부정)")
        self.assertEqual(scene.morphs[1].jlpt, "N3")
        self.assertFalse(needs_prefetch(scene.morphs))

    def test_needs_prefetch_and_skips_preexplained_words(self):
        mock_google = MagicMock()
        mock_genai = MagicMock()
        mock_google.genai = mock_genai
        with patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai}):
            explainer = GeminiExplainer(api_key="fake-key")
            explainer._gen = MagicMock(return_value='{"行く": "가다"}')
            words = [
                Morpheme(surface="学校", lemma="学校", reading="がっこう", pos="名詞", meaning="학교", jlpt="N5"),
                Morpheme(surface="行く", lemma="行く", reading="いく", pos="動詞", meaning=""),
            ]
            self.assertTrue(needs_prefetch(words))
            res = explainer.prefetch_explanations("学校へ行く", words)
            self.assertEqual(res, {"行く": "가다"})
            # 学校는 이미 meaning이 있으므로 캐시에 적재되고 API 프롬프트에서는 제외됨
            self.assertEqual(explainer.get_cached_explanation("学校", "学校へ行く"), "학교")
            prompt_called = explainer._gen.call_args[0][0]
            self.assertNotIn("学校", prompt_called.splitlines()[-1])
            self.assertIn("行く", prompt_called.splitlines()[-1])

    # ---------- [1-1] 저장 시 즉시 API 호출 제거 + 기본형 표시/저장 + 단어장 오픈 시 일괄 정제 ----------
    def test_auto_refine_on_save_updates_store_and_preserves_jlpt(self):
        from morph.tokenizer import get_lemma_reading
        from review.view import ReviewWindow

        self.assertEqual(get_lemma_reading("食べる", "たべちゃった"), "たべる")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "auto_save.db")
            try:
                explainer = MagicMock()
                explainer.get_cached_explanation.return_value = None
                explainer.get_cached_detail_explanation.return_value = None
                done_evt = threading.Event()

                def _refine(items):
                    done_evt.set()
                    return {
                        "裏切る": RefinedEntry(
                            jlpt="N1",
                            meaning="배신하다, 저버리다",
                            nuance="믿음을 저버림",
                            kanji="裏(속 리) · 切(끊을 절)",
                        )
                    }

                explainer.refine_words_batch.side_effect = _refine

                overlay = Overlay(dictionary=None, explainer=explainer, vocab=store)
                m = Morpheme(
                    surface="裏切った",
                    lemma="裏切る",
                    reading="うらぎった",
                    pos="動詞",
                    meaning="배신했다",
                    jlpt="N1",
                )
                overlay.show_result("裏切ったのだ", [m], QRect(0, 0, 200, 60), translation="배신한 것이다")
                # 칩 라벨은 활용형(裏切った) 대신 사전 기본형(裏切る)으로 표시됨
                self.assertEqual(overlay._chips[0]._surface_label.text(), "裏切る")

                overlay._on_chip_clicked(m)
                self.assertIn("裏切る", overlay._d_title.text())
                self.assertEqual(overlay._current_saved.lemma, "裏切る")
                self.assertEqual(overlay._current_saved.surface, "裏切った")
                self.assertEqual(overlay._current_saved.reading, "うらぎる")
                self.assertEqual(overlay._current_saved.jlpt, "N1")

                # 저장 시 즉시 refine_words_batch API를 호출하지 않고, 미정제 목록에 남음
                overlay._on_add_clicked()
                explainer.refine_words_batch.assert_not_called()
                self.assertEqual(overlay._chips[0]._surface_label.text(), "★ 裏切る")
                saved_row = store.all()[0]
                self.assertEqual(saved_row["lemma"], "裏切る")
                self.assertEqual(saved_row["surface"], "裏切った")
                self.assertEqual(saved_row["reading"], "うらぎる")
                self.assertEqual(len(store.get_unrefined_words()), 1)

                from review.card import WordCardWidget
                from review.study import mask_cloze_context

                card = WordCardWidget(saved_row)
                self.assertEqual(card.word_label.text(), "裏切る")
                self.assertIn("<span", card.context_label.text())
                self.assertEqual(
                    mask_cloze_context(saved_row["context"], saved_row["surface"], saved_row["lemma"]),
                    "[ ___ ]のだ",
                )
                self.assertEqual(
                    mask_cloze_context("彼女は笑って答えた。", "笑う", "笑う"),
                    "彼女は[ ___ ]って答えた。",
                )

                # 나중에 단어장 창을 열 때(start_auto_refine) 일괄 정제 실행
                win = ReviewWindow(store, explainer=explainer)
                self.assertTrue(win.has_unrefined_words())
                win.start_auto_refine()
                self.assertTrue(done_evt.wait(timeout=2.0))
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()

                row = store.all()[0]
                self.assertEqual(row["jlpt"], "N1")
                self.assertIn("[핵심] 배신하다, 저버리다", row["explanation"])
                self.assertIn("[한자] 裏(속 리)", row["explanation"])
                self.assertEqual(store.get_unrefined_words(), [])
                win.close()
            finally:
                store.close()

    # ---------- [2-1] 직전 영역 재캡처(Repeat Last Capture) ----------
    def test_overlay_recapture_button_and_r_key_emit_last_rect(self):
        overlay = Overlay()
        anchor = QRect(100, 120, 400, 90)
        m = Morpheme(surface="本", lemma="本", reading="ほん", pos="名詞", meaning="책")
        overlay.show_result("本だ", [m], anchor, translation="책이다")

        emitted = []
        overlay.recapture_requested.connect(emitted.append)

        overlay._recapture_btn.clicked.emit()
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0], anchor)

        r_evt = MagicMock()
        r_evt.key.return_value = Qt.Key.Key_R
        overlay.keyPressEvent(r_evt)
        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[1], anchor)

    def test_overlay_new_capture_button_c_key_and_trans_cache_overwrite(self):
        overlay = Overlay()
        anchor = QRect(100, 120, 400, 90)
        m1 = Morpheme(surface="本", lemma="本", reading="ほん", pos="名詞", meaning="책")

        overlay.show_loading(anchor)
        self.assertFalse(overlay._new_capture_btn.isVisible())

        overlay.show_result("本だ", [m1], anchor, translation="이전 번역")
        self.assertTrue(overlay._new_capture_btn.isVisible())
        self.assertEqual(overlay._trans_cache.get("本だ"), "이전 번역")

        # Pre-populate stale detailed cache to ensure fresh brief meaning evicts it on re-capture
        overlay._llm_cache["本|本だ"] = "[핵심] 이전 상세 뜻"

        # Re-translating the same text must overwrite cached translation and brief meaning
        m2 = Morpheme(surface="本", lemma="本", reading="ほん", pos="名詞", meaning="새 뜻")
        overlay.show_result("本だ", [m2], anchor, translation="새 번역")
        self.assertEqual(overlay._trans_cache.get("本だ"), "새 번역")
        self.assertEqual(overlay._trans_label.text(), "새 번역")
        self.assertEqual(overlay._brief_cache.get("本|本だ"), "새 뜻")
        overlay._on_chip_clicked(m2)
        self.assertEqual(overlay._d_llm.text(), "새 뜻")

        captured = []
        overlay.capture_requested.connect(lambda: captured.append(True))

        overlay._new_capture_btn.clicked.emit()
        self.assertEqual(len(captured), 1)

        c_evt = MagicMock()
        c_evt.key.return_value = Qt.Key.Key_C
        overlay.keyPressEvent(c_evt)
        self.assertEqual(len(captured), 2)

    def test_capture_rect_crops_target_region(self):
        from capture.region_select import capture_rect

        fake_qimg = MagicMock()
        fake_qimg.rect.return_value = QRect(0, 0, 1920, 1080)
        cropped_qimg = MagicMock()
        fake_qimg.copy.return_value = cropped_qimg

        fake_pix = MagicMock()
        fake_pix.toImage.return_value = fake_qimg

        fake_screen = MagicMock()
        fake_screen.devicePixelRatio.return_value = 1.0
        fake_screen.geometry.return_value = QRect(0, 0, 1920, 1080)
        fake_screen.grabWindow.return_value = fake_pix

        with (
            patch("capture.region_select.QGuiApplication.screenAt", return_value=fake_screen),
            patch("capture.region_select._qimage_to_pil", return_value=Image.new("RGB", (200, 80))),
        ):
            res = capture_rect(QRect(50, 60, 200, 80))
            self.assertIsNotNone(res)
            img, rect = res
            self.assertEqual(img.size, (200, 80))
            self.assertEqual(rect, QRect(50, 60, 200, 80))

    # ---------- [2-3] 캡처 히스토리 탐색 및 다시 보기 ----------
    def test_overlay_history_navigation_and_cap(self):
        overlay = Overlay()
        rect = QRect(0, 0, 300, 80)
        for i in range(12):
            m = Morpheme(surface=f"語{i}", lemma=f"語{i}", reading="ご", pos="名詞")
            overlay.show_result(f"文{i}", [m], rect, translation=f"번역{i}")

        # 최대 10개 유지 (文2 ~ 文11)
        self.assertEqual(len(overlay._history), 10)
        self.assertEqual(overlay._sentence, "文11")
        self.assertTrue(overlay._prev_btn.isEnabled())
        self.assertFalse(overlay._next_btn.isEnabled())

        # 이전([) 이동
        left_evt = MagicMock()
        left_evt.key.return_value = Qt.Key.Key_BracketLeft
        overlay.keyPressEvent(left_evt)
        self.assertEqual(overlay._sentence, "文10")
        self.assertEqual(overlay._trans_label.text(), "번역10")
        self.assertTrue(overlay._next_btn.isEnabled())

        # 히스토리 탐색 시 중복 추가되지 않음
        self.assertEqual(len(overlay._history), 10)

        # 다음(]) 이동
        right_evt = MagicMock()
        right_evt.key.return_value = Qt.Key.Key_BracketRight
        overlay.keyPressEvent(right_evt)
        self.assertEqual(overlay._sentence, "文11")

        # 닫은 뒤 최근 결과 다시 보기
        overlay.hide()
        self.assertFalse(overlay.isVisible())
        self.assertTrue(overlay.show_last_result())
        self.assertTrue(overlay.isVisible())
        self.assertEqual(overlay._sentence, "文11")

    # ---------- [4-2] 로딩 중 Esc 취소 시 busy 데드락 해소 및 req_id 검증 ----------
    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_esc_cancels_loading_unlocks_busy_and_ignores_stale_result(self):
        from main import Bridge, CaptureCoordinator

        overlay = Overlay()
        bridge = Bridge()
        ocr = MagicMock()
        explainer = MagicMock()
        rect = QRect(10, 10, 250, 70)

        gate = threading.Event()
        fake_img = Image.new("RGB", (50, 20))

        def _slow_analyze(_img):
            gate.wait(timeout=2.0)
            return MagicMock(
                sentence="遅い文",
                translation="느린 문장",
                morphs=[Morpheme(surface="遅い", lemma="遅い", reading="おそい", pos="形容詞", meaning="느리다")],
            )

        explainer.analyze_image.side_effect = _slow_analyze

        coord = CaptureCoordinator(
            overlay=overlay,
            ocr=ocr,
            explainer=explainer,
            bridge=bridge,
            select_fn=lambda: (fake_img, rect),
            capture_rect_fn=lambda r: (fake_img, r),
            one_shot=True,
        )

        coord.do_capture()
        self.assertTrue(coord.busy)
        self.assertTrue(overlay.isVisible())
        self.assertTrue(overlay._is_loading)
        stale_req_id = coord.req_id

        # 로딩 중 Esc 취소 -> 즉시 busy 해제 및 req_id 무효화
        esc_evt = MagicMock()
        esc_evt.key.return_value = Qt.Key.Key_Escape
        overlay.keyPressEvent(esc_evt)
        self.assertFalse(coord.busy)
        self.assertFalse(overlay.isVisible())
        self.assertNotEqual(coord.req_id, stale_req_id)

        # 워커 해제 후 뒤늦은 결과 도착해도 무시됨
        gate.set()
        coord.on_result(stale_req_id, "遅い文", [], rect, "느린 문장")
        self.assertFalse(overlay.isVisible())
        self.assertEqual(overlay._sentence, "")

    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_recapture_bypasses_cache_and_new_capture_signal_triggers_do_capture(self):
        from main import Bridge, CaptureCoordinator

        overlay = Overlay()
        bridge = Bridge()
        ocr = MagicMock()
        rect = QRect(10, 10, 250, 70)
        fake_img = Image.new("RGB", (60, 30), "white")

        class _StubExplainer(Explainer):
            def __init__(self):
                self.calls = []

            def explain(self, word: str, sentence: str) -> str:
                return ""

            def translate(self, sentence: str) -> str:
                return ""

            def analyze_image(self, image, *, bypass_cache: bool = False) -> SceneAnalysis:
                self.calls.append(("analyze_image", bypass_cache))
                return SceneAnalysis(
                    sentence="新しい文",
                    translation="새 번역" if bypass_cache else "이전 번역",
                    morphs=[Morpheme(surface="新しい", lemma="新しい", reading="あたらしい", pos="形容詞")],
                )

            def analyze_image_stream(
                self, image, on_partial=None, *, bypass_cache: bool = False
            ) -> SceneAnalysis:
                self.calls.append(("analyze_image_stream", bypass_cache))
                return SceneAnalysis(
                    sentence="新しい文",
                    translation="새 번역" if bypass_cache else "이전 번역",
                    morphs=[Morpheme(surface="新しい", lemma="新しい", reading="あたらしい", pos="形容詞")],
                )

        explainer = _StubExplainer()
        select_calls = []

        def _fake_select():
            select_calls.append(True)
            return None

        coord = CaptureCoordinator(
            overlay=overlay,
            ocr=ocr,
            explainer=explainer,
            bridge=bridge,
            select_fn=_fake_select,
            capture_rect_fn=lambda r: (fake_img, r),
            one_shot=True,
        )

        # Trigger recapture via overlay signal
        overlay.show_result("古い文", [], rect, translation="이전 번역")
        overlay.recapture_requested.emit(rect)
        deadline = time.monotonic() + 2.0
        while coord.busy and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)

        self.assertFalse(coord.busy)
        self.assertTrue(any(bypass for _, bypass in explainer.calls))
        self.assertEqual(overlay._trans_label.text(), "새 번역")

        # Trigger new capture via overlay capture_requested signal
        overlay.capture_requested.emit()
        self.assertEqual(len(select_calls), 1)

    def test_overlay_keyboard_shortcuts_s_and_t_work_without_window_shown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "keys_hidden.db")
            try:
                explainer = MagicMock()
                explainer.get_cached_explanation.return_value = None
                explainer.get_cached_detail_explanation.return_value = None

                overlay = Overlay(dictionary=None, explainer=explainer, vocab=store)
                m = Morpheme(surface="本", lemma="本", reading="ほん", pos="名詞", meaning="책")
                overlay.show_result("本", [m], QRect(0, 0, 200, 60), translation="")
                overlay.hide()  # Simulate offscreen/unshown parent state

                # T shortcut must still trigger translation when _trans_btn is not hidden
                gate_evt = threading.Event()
                done_evt = threading.Event()

                def _gated_translate(_s):
                    gate_evt.wait(timeout=1.0)
                    return "번역됨"

                explainer.translate.side_effect = _gated_translate
                on_done_marker = lambda _s, _t, _ok: done_evt.set()
                overlay._trans_sig.done.connect(on_done_marker)
                try:
                    t_evt = MagicMock()
                    t_evt.key.return_value = Qt.Key.Key_T
                    overlay.keyPressEvent(t_evt)
                    self.assertIn("불러오는 중", overlay._trans_label.text())
                    gate_evt.set()
                    deadline = time.monotonic() + 2.0
                    while not done_evt.is_set() and time.monotonic() < deadline:
                        QApplication.processEvents()
                        time.sleep(0.01)
                    self.assertTrue(done_evt.is_set())
                    self.assertEqual(overlay._trans_label.text(), "번역됨")
                finally:
                    overlay._trans_sig.done.disconnect(on_done_marker)

                # S shortcut before opening panel must NOT save; after opening panel MUST save
                s_evt = MagicMock()
                s_evt.key.return_value = Qt.Key.Key_S
                overlay.keyPressEvent(s_evt)
                self.assertEqual(store.count(), 0)

                overlay._on_chip_clicked(m)
                overlay.keyPressEvent(s_evt)
                self.assertEqual(store.count(), 1)
                overlay.close()
            finally:
                store.close()

    def test_recapture_new_brief_meaning_not_shadowed_by_explainer_detail_cache(self):
        mock_google = MagicMock()
        mock_genai = MagicMock()
        mock_google.genai = mock_genai
        with patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai}):
            expl = GeminiExplainer(api_key="fake-key")
            expl._gen = MagicMock(
                side_effect=[
                    "[핵심] 옛 뜻\n[문맥] 옛 문맥\n[한자] 本(근본 본)",
                    '{"sentence":"本だ","translation":"새 번역","words":[{"s":"本","l":"本","r":"ほん","p":"名詞","m":"새 요약 뜻","j":"N5"}]}',
                ]
            )
            # 1) Earlier detail fetch populates detail:本|本だ inside explainer
            detail = expl.explain_detail("本", "本だ")
            self.assertIn("옛 뜻", detail)
            self.assertEqual(expl.get_cached_detail_explanation("本", "本だ"), detail)

            # 2) Explicit recapture (bypass_cache=True) yields fresh scene with new brief meaning
            scene = expl.analyze_image(Image.new("RGB", (32, 32), "white"), bypass_cache=True)
            self.assertIsNone(expl.get_cached_detail_explanation("本", "本だ"))

            overlay = Overlay(dictionary=None, explainer=expl)
            overlay.show_result("本だ", scene.morphs, QRect(0, 0, 200, 60), translation=scene.translation)
            overlay._on_chip_clicked(scene.morphs[0])
            self.assertEqual(overlay._d_llm.text(), "새 요약 뜻")
            overlay.close()

    def test_w_key_ignored_when_watch_btn_hidden(self):
        overlay = Overlay()
        m = Morpheme(surface="本", lemma="本", reading="ほん", pos="名詞")
        overlay.show_result("本", [m], None, translation="책")
        self.assertFalse(overlay._widget_shown(overlay._watch_btn))
        w_evt = MagicMock()
        w_evt.key.return_value = Qt.Key.Key_W
        overlay.keyPressEvent(w_evt)
        self.assertFalse(overlay._auto_watch)
        overlay.close()

    @patch.dict("sys.modules", {"pynput": MagicMock(), "pynput.keyboard": MagicMock()})
    def test_analyze_capture_does_not_swallow_unrelated_type_error(self):
        from main import _analyze_capture

        ocr = MagicMock()
        ocr.ocr.return_value = "フォールバック"
        explainer = MagicMock()
        explainer.analyze_image.side_effect = TypeError("internal bug")
        explainer.analyze_text.return_value = None

        text, _, _ = _analyze_capture("fake_img", ocr, explainer, one_shot=True, bypass_cache=True)
        self.assertEqual(text, "フォールバック")
        self.assertEqual(explainer.analyze_image.call_count, 1)


if __name__ == "__main__":
    unittest.main()
