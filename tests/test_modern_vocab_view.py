import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from review.store import Saved, VocabStore
from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtWidgets import QApplication

from review.view import ReviewWindow, WordEditDialog


class TestModernVocabView(unittest.TestCase):
    def test_anki_sync_runs_in_background_and_blocks_duplicate_requests(self):
        with patch.dict("os.environ", {"QT_QPA_PLATFORM": "offscreen"}):
            app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        store = VocabStore(":memory:")
        started = threading.Event()
        release = threading.Event()
        gui_thread = threading.get_ident()
        worker_ids = []

        def sync():
            worker_ids.append(threading.get_ident())
            started.set()
            release.wait(timeout=2.0)
            return {"added": 1, "updated": 0, "failed": 0}

        try:
            window = ReviewWindow(store)
            with patch.object(store, "sync_ankiconnect", side_effect=sync) as sync_call:
                try:
                    window._sync_ankiconnect()
                    self.assertTrue(started.wait(timeout=2.0))
                    self.assertNotEqual(worker_ids[0], gui_thread)
                    self.assertFalse(window._btn_ankiconnect.isEnabled())
                    self.assertIn("동기화 중", window._count.text())
                    window._sync_ankiconnect()
                    sync_call.assert_called_once_with()
                finally:
                    release.set()
                    deadline = time.monotonic() + 2.0
                    while "추가 1" not in window._count.text() and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.01)

                self.assertTrue(window._btn_ankiconnect.isEnabled())
                self.assertIn("추가 1", window._count.text())
                sync_call.assert_called_once_with()
        finally:
            store.close()

    def test_filter_by_jlpt_tab(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="단어1", surface="단어1"))
                store.save(Saved(lemma="단어2", surface="단어2"))
                store.update_refined(1, jlpt="N1", explanation="[핵심] 뜻1")
                store.update_refined(2, jlpt="N2", explanation="[핵심] 뜻2")

                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 2)

                # Filter N1
                win._set_jlpt_filter("N1")
                self.assertEqual(len(win._card_widgets), 1)
                self.assertEqual(win._card_widgets[0]._row["lemma"], "단어1")

                # Reset filter to 전체
                win._set_jlpt_filter("전체")
                self.assertEqual(len(win._card_widgets), 2)

                # Filter None
                win._set_jlpt_filter(None)
                self.assertEqual(len(win._card_widgets), 2)
            finally:
                store.close()

    def test_search_and_star_filter(self):
        from PySide6.QtTest import QTest

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="約束", surface="約束", reading="やくそく"))
                store.save(Saved(lemma="勉強", surface="勉強", reading="べんきょう"))
                store.update_refined(1, jlpt="N3", explanation="[핵심] 약속")
                store.update_refined(2, jlpt="N5", explanation="[핵심] 공부")

                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 2)

                # Search
                win._search.setText("약속")
                QTest.qWait(250)
                self.assertEqual(len(win._card_widgets), 1)
                self.assertEqual(win._card_widgets[0]._row["lemma"], "約束")

                win._search.setText("")
                QTest.qWait(250)
                self.assertEqual(len(win._card_widgets), 2)

                # Star filter
                win._toggle_star(1, True)
                win._btn_star_filter.setChecked(True)
                win.reload()
                self.assertEqual(len(win._card_widgets), 1)
                self.assertEqual(win._card_widgets[0]._row["lemma"], "約束")
            finally:
                store.close()

    def test_word_edit_dialog_updates_vocab(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="試す", surface="試した", reading="ためした", explanation="테스트"))
                row = store.all()[0]

                dialog = WordEditDialog(store, row)
                dialog._reading_edit.setText("ためす")
                dialog._explanation_edit.setPlainText("[핵심] 시험해 보다\n[문맥] 새로운 방법을 시험함")
                dialog._context_edit.setPlainText("新しい方法を試した。")
                dialog._on_save()

                updated = store.all()[0]
                self.assertEqual(updated["reading"], "ためす")
                self.assertIn("시험해 보다", updated["explanation"])
                self.assertEqual(updated["context"], "新しい方法を試した。")
            finally:
                store.close()

    def test_card_action_signals_connected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="猫", surface="猫", reading="ねこ", explanation="고양이"))
                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 1)
                card = win._card_widgets[0]

                # Star click via card button
                card.star_button.clicked.emit()
                self.assertEqual(store.all()[0]["starred"], 1)

                # Edit dialog open via double click or edit button
                with patch.object(win, "_open_edit_dialog") as mock_edit:
                    card.edit_button.clicked.emit()
                    mock_edit.assert_called_with(card.row_id)

                with patch.object(win, "_open_edit_dialog") as mock_edit:
                    card.mouseDoubleClickEvent(None)
                    mock_edit.assert_called_with(card.row_id)

                # Delete click via card button
                card.delete_button.clicked.emit()
                self.assertEqual(store.count(), 0)
                self.assertEqual(len(win._card_widgets), 0)
            finally:
                store.close()

    def test_filter_by_jlpt_other(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="単語1", surface="単語1"))
                store.save(Saved(lemma="単語2", surface="単語2"))
                store.update_refined(1, jlpt="N1", explanation="[핵심] 뜻1")
                store.update_refined(2, jlpt="기타", explanation="[핵심] 뜻2")

                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 2)

                win._set_jlpt_filter("기타")
                self.assertEqual(len(win._card_widgets), 1)
                self.assertEqual(win._card_widgets[0]._row["lemma"], "単語2")
            finally:
                store.close()

    def test_open_edit_dialog_and_save(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="犬", surface="犬", reading="いぬ", explanation="개"))
                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 1)

                with patch("review.view.WordEditDialog") as mock_dlg_cls:
                    mock_dlg = MagicMock()
                    mock_dlg.exec.return_value = 1
                    mock_dlg_cls.return_value = mock_dlg

                    win._open_edit_dialog(win._card_widgets[0].row_id)
                    mock_dlg_cls.assert_called_once()
                    mock_dlg.exec.assert_called_once()
            finally:
                store.close()

    def test_esc_key_hides_window(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                win = ReviewWindow(store)
                win.show()
                self.assertTrue(win.isVisible())

                esc_event = MagicMock()
                from PySide6.QtCore import Qt
                esc_event.key.return_value = Qt.Key.Key_Escape
                win.keyPressEvent(esc_event)
                self.assertFalse(win.isVisible())
            finally:
                store.close()

    def test_export_csv_and_study_buttons(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="本", surface="本", reading="ほん"))
                win = ReviewWindow(store)
                win.reload()

                csv_file = Path(tmpdir) / "exported.csv"
                with patch("review.view.QFileDialog.getSaveFileName", return_value=(str(csv_file), "CSV (*.csv)")):
                    win._export_csv()
                    self.assertTrue(csv_file.exists())
                    self.assertIn("1개 내보냄", win._count.text())

                with patch("review.view.ReviewSession") as mock_session_cls:
                    mock_session = MagicMock()
                    mock_session_cls.return_value = mock_session
                    win._open_study()
                    mock_session_cls.assert_called_once_with(store)
                    mock_session.show.assert_called_once()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
