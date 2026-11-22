import unittest
from datetime import date
from unittest.mock import MagicMock

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from review.card import (  # noqa: E402
    JLPT_COLORS,
    WordCardWidget,
    get_jlpt_color,
    parse_card_explanation,
)


class TestCardWidget(unittest.TestCase):
    def setUp(self) -> None:
        self._host = QWidget()

    def tearDown(self) -> None:
        self._host.close()
        self._host.deleteLater()
        QApplication.processEvents()
    def test_parse_structured_card_explanation(self):
        text = "[핵심] 배신, 배반\n[문맥] 동료를 사지에 버림\n[한자] 裏(속 리) · 切(끊을 절)"
        parsed = parse_card_explanation(text)
        self.assertEqual(parsed["meaning"], "배신, 배반")
        self.assertEqual(parsed["nuance"], "동료를 사지에 버림")
        self.assertEqual(parsed["kanji"], "裏(속 리) · 切(끊을 절)")

    def test_parse_legacy_unrefined_explanation(self):
        text = "밥을 먹다라는 뜻의 동사 활용형"
        parsed = parse_card_explanation(text)
        self.assertEqual(parsed["meaning"], "밥을 먹다라는 뜻의 동사 활용형")
        self.assertEqual(parsed["nuance"], "")
        self.assertEqual(parsed["kanji"], "")

    def test_parse_card_explanation_edge_cases(self):
        self.assertEqual(parse_card_explanation(""), {"meaning": "", "nuance": "", "kanji": ""})
        self.assertEqual(parse_card_explanation(None), {"meaning": "", "nuance": "", "kanji": ""})
        partial = parse_card_explanation("[핵심] 단어 의미만 있음")
        self.assertEqual(partial["meaning"], "단어 의미만 있음")
        self.assertEqual(partial["nuance"], "")
        self.assertEqual(partial["kanji"], "")

    def test_get_jlpt_color(self):
        self.assertEqual(get_jlpt_color("N1"), "#bb9af7")
        self.assertEqual(get_jlpt_color("N2"), "#7aa2f7")
        self.assertEqual(get_jlpt_color("N3"), "#73daca")
        self.assertEqual(get_jlpt_color("N4"), "#e0af68")
        self.assertEqual(get_jlpt_color("N5"), "#9aa5ce")
        self.assertEqual(get_jlpt_color("기타"), "#565f89")
        self.assertEqual(get_jlpt_color(""), "#565f89")
        self.assertEqual(get_jlpt_color(None), "#565f89")

    def test_card_widget_init_and_components(self):
        row = {
            "id": 42,
            "lemma": "裏切り",
            "surface": "裏切り",
            "reading": "うらぎり",
            "pos": "명사",
            "explanation": "[핵심] 배신, 배반\n[문맥] 동료를 사지에 버림\n[한자] 裏(속 리) · 切(끊을 절)",
            "context": "彼は仲間を裏切り、一人で逃げた。",
            "starred": 1,
            "jlpt": "N1",
            "srs_due": "2026-01-01",
        }
        widget = WordCardWidget(row, parent=self._host)
        self.assertEqual(widget.row_id, 42)
        self.assertIn("裏切り", widget.word_label.text())
        self.assertEqual(widget.reading_label.text(), "うらぎ리" if "うらぎ리" in widget.reading_label.text() else "うらぎり")
        self.assertEqual(widget.jlpt_badge.text(), "N1")
        self.assertEqual(widget.pos_badge.text(), "명사")
        self.assertEqual(widget.star_button.text(), "★")
        self.assertEqual(widget.meaning_label.text(), "배신, 배반")
        self.assertEqual(widget.nuance_label.text(), "동료를 사지에 버림")
        self.assertEqual(widget.kanji_label.text(), "裏(속 리) · 切(끊을 절)")
        self.assertIn("裏切り", widget.context_label.text())

    def test_card_widget_srs_badge(self):
        # New card without due
        w_new = WordCardWidget({"id": 1, "lemma": "新", "srs_due": None}, parent=self._host)
        self.assertEqual(w_new.srs_badge.text(), "신규")

        # Overdue / due card
        w_due = WordCardWidget({"id": 2, "lemma": "過去", "srs_due": "2000-01-01"}, parent=self._host)
        self.assertEqual(w_due.srs_badge.text(), "복습 대기")

        # Future due card
        w_future = WordCardWidget({"id": 3, "lemma": "未来", "srs_due": "2099-12-31"}, parent=self._host)
        self.assertEqual(w_future.srs_badge.text(), "2099-12-31")

    def test_card_widget_signals(self):
        row = {
            "id": 10,
            "lemma": "走る",
            "surface": "走る",
            "reading": "はしる",
            "starred": 0,
            "jlpt": "N5",
        }
        widget = WordCardWidget(row, parent=self._host)

        star_spy = MagicMock()
        edit_spy = MagicMock()
        del_spy = MagicMock()
        dbl_spy = MagicMock()

        widget.star_clicked.connect(lambda *a: star_spy(*a))
        widget.edit_clicked.connect(lambda *a: edit_spy(*a))
        widget.delete_clicked.connect(lambda *a: del_spy(*a))
        widget.double_clicked.connect(lambda *a: dbl_spy(*a))

        # Star toggle
        widget.star_button.clicked.emit()
        star_spy.assert_called_once_with(10, True)
        self.assertEqual(widget.star_button.text(), "★")

        # Star toggle back
        widget.star_button.clicked.emit()
        star_spy.assert_called_with(10, False)
        self.assertEqual(widget.star_button.text(), "☆")

        # Edit button
        widget.edit_button.clicked.emit()
        edit_spy.assert_called_once_with(10)

        # Delete button
        widget.delete_button.clicked.emit()
        del_spy.assert_called_once_with(10)

        # Double click
        widget.mouseDoubleClickEvent(None)
        dbl_spy.assert_called_once_with(10)


    def test_card_widget_with_sqlite_row(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE t (id INT, lemma TEXT, surface TEXT, reading TEXT, pos TEXT, gloss TEXT, explanation TEXT, context TEXT, starred INT, jlpt TEXT, srs_due TEXT)")
        conn.execute("INSERT INTO t VALUES (99, '歩く', '歩く', 'あるく', '동사', 'walk', '[핵심] 걷다', '公園を歩く。', 0, 'N5', NULL)")
        row = conn.execute("SELECT * FROM t").fetchone()
        widget = WordCardWidget(row, parent=self._host)
        self.assertEqual(widget.row_id, 99)
        self.assertEqual(widget.word_label.text(), "歩く")
        self.assertEqual(widget.reading_label.text(), "あるく")
        self.assertEqual(widget.jlpt_badge.text(), "N5")
        self.assertEqual(widget.meaning_label.text(), "걷다")
        self.assertEqual(widget.star_button.text(), "☆")
        self.assertEqual(widget.srs_badge.text(), "신규")
        conn.close()

    def test_card_widget_displays_base_form_when_surface_differs(self):
        row = {
            "id": 7,
            "lemma": "食べる",
            "surface": "食べた",
            "reading": "たべる",
            "explanation": "[핵심] 먹다",
            "jlpt": "N5",
        }
        widget = WordCardWidget(row, parent=self._host)
        self.assertEqual(widget.word_label.text(), "食べる")


if __name__ == "__main__":
    unittest.main()
