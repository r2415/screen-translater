from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import ui.overlay as overlay_mod
from morph.tokenizer import Morpheme
from ui.overlay import Overlay


class _FakeScreen:
    def __init__(self, avail: QRect):
        self._avail = avail

    def availableGeometry(self) -> QRect:
        return QRect(self._avail)


def _patch_screen(avail: QRect):
    fake = _FakeScreen(avail)
    return (
        patch("ui.overlay.QGuiApplication.screenAt", return_value=fake),
        patch("ui.overlay.QGuiApplication.primaryScreen", return_value=fake),
    )


class OverlayWideLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _make_morphs(self, count: int, meaning_prefix: str = "설명") -> list[Morpheme]:
        return [
            Morpheme(
                surface=f"単語{i}",
                lemma=f"単語{i}",
                reading=f"たんご{i}",
                pos="名詞",
                meaning=f"{meaning_prefix} {i}",
            )
            for i in range(count)
        ]

    def test_loading_then_result_with_many_chips_expands_beyond_500px(self) -> None:
        ov = Overlay()
        rect = QRect(100, 800, 900, 120)
        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_loading(rect)
            self._app.processEvents()
            morphs = self._make_morphs(20)
            ov.show_result(
                "今日はとてもいい天気だから、みんなで公園へ遊びに行こうと話していた。",
                morphs,
                rect,
                translation="오늘은 날씨가 정말 좋으니까 다 같이 공원에 놀러 가자고 이야기하고 있었다.",
            )
            self._app.processEvents()

        self.assertGreaterEqual(ov.width(), 1056)
        self.assertLessEqual(ov.width(), 1480)
        self.assertLess(ov.minimumWidth(), ov.maximumWidth())
        ov.close()

    def test_few_chips_long_sentence_or_wide_capture_rect_still_opens_wide(self) -> None:
        ov = Overlay()
        rect = QRect(100, 700, 1100, 120)
        morphs = [
            Morpheme(surface="世界", lemma="世界", reading="せかい", pos="名詞", meaning="세계"),
            Morpheme(surface="平和", lemma="平和", reading="へいわ", pos="名詞", meaning="평화"),
        ]
        sentence = "とても長い日本語のセリフでも横幅がしっかり確保されて画面いっぱいに読みやすく表示されるはずです。"
        translation = "아주 긴 일본어 대사라도 가로 폭이 충분히 확보되어 화면에 한눈에 들어오게 읽기 좋게 표시되어야 합니다."

        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_result(sentence, morphs, rect, translation=translation)
            self._app.processEvents()

        self.assertGreaterEqual(ov.width(), 1056)
        self.assertLessEqual(ov.width(), 1480)
        ov.close()

    def test_streaming_partial_translation_expands_width(self) -> None:
        ov = Overlay()
        rect = QRect(100, 700, 300, 80)
        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_loading(rect)
            self._app.processEvents()
            ov.show_partial_translation(
                "君がこんなところまで迎えに来てくれるなんて思ってもみなかったよ。",
                "네가 이런 곳까지 마중 나와 줄 거라고는 생각도 못 했어. 정말 고마워.",
                rect,
            )
            self._app.processEvents()

        self.assertGreaterEqual(ov.width(), 1056)
        ov.close()

    def test_tall_content_and_open_detail_panel_stay_within_screen_height(self) -> None:
        dict_mock = MagicMock()
        dict_mock.lookup_word.return_value = ""
        dict_mock.kanji_breakdown.return_value = [
            {"literal": k, "korean": [f"음{idx}"], "on": ["オン"], "kun": ["くん"], "meanings": ["뜻"]}
            for idx, k in enumerate(["漢", "字", "分", "解", "例"])
        ]
        ov = Overlay(dictionary=dict_mock)
        rect = QRect(50, 450, 900, 100)
        long_meaning = "\n".join(f"상세 설명 줄 {i}: 문맥상 의미와 쓰임새를 자세히 설명합니다." for i in range(10))
        morphs = self._make_morphs(35, meaning_prefix=long_meaning)

        p1, p2 = _patch_screen(QRect(0, 0, 1280, 680))
        with p1, p2:
            ov.show_result(
                "長いセリフのテスト。\n" * 4,
                morphs,
                rect,
                translation="긴 대사 번역 테스트입니다.\n" * 4,
            )
            ov._on_chip_clicked(morphs[0])
            self._app.processEvents()

        self.assertLessEqual(ov.height(), int(680 * 0.85) + 2)
        self.assertGreaterEqual(ov.y(), 0)
        self.assertLessEqual(ov.y() + ov.height(), 680)
        self.assertIs(ov._body_scroll.widget(), ov._body_widget)
        self.assertTrue(ov._panel.isVisible())
        ov.close()

    def test_small_screen_bounds_do_not_overflow_or_crash(self) -> None:
        ov = Overlay()
        rect = QRect(20, 200, 500, 80)
        morphs = self._make_morphs(15)
        p1, p2 = _patch_screen(QRect(0, 0, 640, 480))
        with p1, p2:
            ov.show_result("テスト文章です。" * 4, morphs, rect, translation="테스트 문장입니다." * 4)
            ov._on_chip_clicked(morphs[0])
            self._app.processEvents()

        self.assertLessEqual(ov.width(), 640 - 16)
        self.assertLessEqual(ov.height(), int(480 * 0.85) + 2)
        ov.close()

    def test_edge_hit_testing_and_manual_resize_persists_user_width(self) -> None:
        ov = Overlay()
        rect = QRect(100, 500, 800, 100)
        morphs = self._make_morphs(10)
        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_result("手動リサイズテスト", morphs, rect, translation="수동 리사이즈 테스트")
            self._app.processEvents()

            w, h = ov.width(), ov.height()
            self.assertEqual(ov._hit_test_edges(QPoint(2, h // 2)), {"left"})
            self.assertEqual(ov._hit_test_edges(QPoint(w - 2, h // 2)), {"right"})
            self.assertEqual(ov._hit_test_edges(QPoint(w // 2, 2)), {"top"})
            self.assertEqual(ov._hit_test_edges(QPoint(w // 2, h - 2)), {"bottom"})
            self.assertEqual(ov._hit_test_edges(QPoint(w - 2, h - 2)), {"right", "bottom"})
            self.assertEqual(ov._hit_test_edges(QPoint(w // 2, h // 2)), set())

            start_geom = ov.geometry()
            start_global = QPoint(start_geom.x() + start_geom.width(), start_geom.y() + start_geom.height())
            ov._resize_edges = {"right", "bottom"}
            ov._resize_start_geom = start_geom
            ov._resize_start_global = start_global
            target_global = QPoint(start_global.x() + (920 - start_geom.width()), start_global.y() + 40)
            ov._apply_resize_drag(target_global)
            self._app.processEvents()

            self.assertEqual(ov._user_width, 920)
            self.assertEqual(ov.width(), 920)

            ov.show_result("次の文でも幅維持", self._make_morphs(20), rect, translation="다음 문장에서도 폭 유지")
            self._app.processEvents()
            self.assertEqual(ov.width(), 920)

            ov.reset_user_size()
            self.assertIsNone(ov._user_width)
            self.assertGreaterEqual(ov.width(), 1056)
        ov.close()

    def test_close_button_hides_and_cancels_loading_and_watch_btn_hidden_while_loading(self) -> None:
        ov = Overlay()
        cancelled_calls: list[bool] = []
        ov.cancelled.connect(lambda: cancelled_calls.append(True))

        rect = QRect(100, 300, 600, 100)
        morphs = self._make_morphs(3)
        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_result("準備完了", morphs, rect, translation="준비 완료")
            self.assertTrue(ov._watch_btn.isVisible())

            ov.show_loading(rect)
            self.assertFalse(ov._watch_btn.isVisible())
            ov._close_btn.click()
            self.assertFalse(ov.isVisible())
            self.assertFalse(ov._is_loading)
            self.assertEqual(len(cancelled_calls), 1)

            ov.show_result("完了", morphs, rect, translation="완료")
            ov._close_btn.click()
            self.assertFalse(ov.isVisible())
            self.assertEqual(len(cancelled_calls), 1)
        ov.close()

    def test_stylesheet_has_no_unsupported_box_shadow(self) -> None:
        self.assertNotIn("box-shadow", overlay_mod._STYLE)

    def test_title_bar_drag_moves_overlay(self) -> None:
        ov = Overlay()
        rect = QRect(100, 300, 700, 100)
        morphs = self._make_morphs(4)
        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_result("移動バーテスト", morphs, rect, translation="이동 바 테스트")
            self._app.processEvents()
            self.assertTrue(hasattr(ov, "_title_bar"))
            self.assertTrue(ov._title_bar.isVisible())
            self.assertGreaterEqual(ov._title_bar.height(), 24)

            orig_pos = ov.pos()
            orig_size = ov.size()
            ov._begin_move(QPoint(500, 300))
            ov._update_move(QPoint(640, 385))
            ov._end_move()
            self._app.processEvents()

            self.assertEqual(ov.pos(), QPoint(orig_pos.x() + 140, orig_pos.y() + 85))
            self.assertEqual(ov.size(), orig_size)

            ov.show_loading(rect)
            self._app.processEvents()
            self.assertTrue(ov._title_bar.isVisible())
        ov.close()

    def test_history_navigation_preserves_position_and_width(self) -> None:
        ov = Overlay()
        morphs1 = self._make_morphs(2)
        morphs2 = self._make_morphs(12)
        p1, p2 = _patch_screen(QRect(0, 0, 1920, 1040))
        with p1, p2:
            ov.show_result(
                "最初の文",
                morphs1,
                QRect(80, 120, 700, 90),
                translation="첫 번째 문장",
            )
            ov.show_result(
                "二番目の少し長い文テスト",
                morphs2,
                QRect(450, 620, 950, 100),
                translation="두 번째 조금 긴 문장 테스트",
            )
            self._app.processEvents()

            ov.move(320, 210)
            self._app.processEvents()
            before_pos = ov.pos()
            before_w = ov.width()

            self.assertTrue(ov.show_prev_history())
            self._app.processEvents()
            self.assertEqual(ov.pos(), before_pos)
            self.assertEqual(ov.width(), before_w)

            self.assertTrue(ov.show_next_history())
            self._app.processEvents()
            self.assertEqual(ov.pos(), before_pos)
            self.assertEqual(ov.width(), before_w)

            ov.hide()
            self.assertTrue(ov.show_last_result())
            self._app.processEvents()
            self.assertTrue(ov.isVisible())
            self.assertGreaterEqual(ov.x(), 0)
            self.assertGreaterEqual(ov.y(), 0)
            self.assertLessEqual(ov.x() + ov.width(), 1920)
            self.assertLessEqual(ov.y() + ov.height(), 1040)
        ov.close()


if __name__ == "__main__":
    unittest.main()
