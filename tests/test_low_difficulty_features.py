import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication

from llm.backend import (
    ONE_SHOT_TEXT_PROMPT,
    ONE_SHOT_VISION_PROMPT,
    GeminiExplainer,
    RefinedEntry,
    needs_prefetch,
    parse_scene_json,
)
from morph.tokenizer import Morpheme
from review.store import VocabStore
from ui.overlay import Overlay


class TestLowDifficultyFeatures(unittest.TestCase):
    # ---------- [3-1] 원샷 프롬프트 m/j 통합 및 2차 프리페치 생략 ----------
    def test_one_shot_prompts_include_meaning_and_jlpt(self):
        self.assertIn('"m"', ONE_SHOT_VISION_PROMPT)
        self.assertIn('"j"', ONE_SHOT_VISION_PROMPT)
        self.assertIn('"m"', ONE_SHOT_TEXT_PROMPT)
        self.assertIn('"j"', ONE_SHOT_TEXT_PROMPT)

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

    # ---------- [1-1] 단어 저장 즉시 자동 정제(Auto-Refine on Save) ----------
    def test_auto_refine_on_save_updates_store_and_preserves_jlpt(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "auto_save.db")
            try:
                explainer = MagicMock()
                explainer.get_cached_explanation.return_value = None
                explainer.explain_detail.return_value = "배신"
                done_evt = threading.Event()

                def _refine(items):
                    done_evt.set()
                    return {
                        "裏切り": RefinedEntry(
                            jlpt="N1",
                            meaning="배신, 배반",
                            nuance="믿음을 저버림",
                            kanji="裏(속 리) · 切(끊을 절)",
                        )
                    }

                explainer.refine_words_batch.side_effect = _refine

                overlay = Overlay(dictionary=None, explainer=explainer, vocab=store)
                m = Morpheme(
                    surface="裏切り",
                    lemma="裏切り",
                    reading="うらぎり",
                    pos="名詞",
                    meaning="배신",
                    jlpt="N1",
                )
                overlay.show_result("裏切りだ", [m], QRect(0, 0, 200, 60), translation="배신이다")
                overlay._on_chip_clicked(m)
                self.assertEqual(overlay._current_saved.jlpt, "N1")

                overlay._on_add_clicked()
                deadline = time.monotonic() + 2.0
                while not done_evt.is_set() and time.monotonic() < deadline:
                    QApplication.processEvents()
                    done_evt.wait(timeout=0.01)
                self.assertTrue(done_evt.is_set())
                # 백그라운드 DB 업데이트 완료 대기
                deadline = time.monotonic() + 2.0
                row = store.all()[0]
                while "[핵심]" not in (row["explanation"] or "") and time.monotonic() < deadline:
                    time.sleep(0.02)
                    row = store.all()[0]

                self.assertEqual(row["jlpt"], "N1")
                self.assertIn("[핵심] 배신, 배반", row["explanation"])
                self.assertIn("[한자] 裏(속 리)", row["explanation"])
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


if __name__ == "__main__":
    unittest.main()
