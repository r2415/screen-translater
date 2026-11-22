import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtWidgets import QApplication
from review.store import Saved, VocabStore
from review.study import ReviewSession
from review.view import ReviewWindow


class TestAutoRefinePipeline(unittest.TestCase):
    def test_window_show_triggers_background_refine_when_unrefined_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_auto.db")
            try:
                store.save(Saved(lemma="走る", surface="走る", reading="はしる", explanation="달리다"))
                explainer = MagicMock()
                mock_entry = MagicMock(jlpt="N5", formatted_explanation="[핵심] 달리다\n[문맥] 빠르게 뛰다")
                explainer.refine_words_batch.return_value = {
                    "走る": mock_entry
                }

                win = ReviewWindow(store, explainer=explainer)
                self.assertTrue(win.has_unrefined_words())
                # Trigger show / start auto refine
                win.start_auto_refine()
                self.assertTrue(win.is_refining())
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()
                self.assertFalse(win.is_refining())

                # Check store updated
                rows = store.all()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["jlpt"], "N5")
                self.assertIn("[핵심] 달리다", rows[0]["explanation"])
                win.close()
            finally:
                store.close()

    def test_cancellation_flag_stops_worker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_cancel.db")
            try:
                for i in range(25):
                    store.save(Saved(lemma=f"単語{i}", surface=f"単語{i}", reading=f"たんご{i}", explanation=f"단어{i}"))

                explainer = MagicMock()
                # Make refine simulate slight work
                def _fake_refine(batch):
                    time.sleep(0.05)
                    return {
                        w: MagicMock(jlpt="N3", formatted_explanation=f"[핵심] {w}")
                        for w, _ctx in batch
                    }
                explainer.refine_words_batch.side_effect = _fake_refine

                win = ReviewWindow(store, explainer=explainer)
                self.assertTrue(win.has_unrefined_words())
                win.start_auto_refine()
                self.assertTrue(win.is_refining())

                # Cancel immediately
                win.stop_refine()
                self.assertTrue(win._cancel_refine)
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()
                self.assertFalse(win.is_refining())
                win.close()
            finally:
                store.close()

    def test_srs_card_shows_jlpt_badge(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_srs_badge.db")
            try:
                store.save(Saved(lemma="食べる", surface="食べる", reading="たべる", explanation="먹다", jlpt="N5"))
                store.save(Saved(lemma="未知語", surface="未知語", reading="みちご", explanation="알 수 없음"))

                session = ReviewSession(store)
                session.show()
                self.assertEqual(len(session._queue), 2)

                # Card 1: 食べる has jlpt=N5
                self.assertFalse(session._showing_back)
                session._reveal()
                self.assertTrue(session._showing_back)
                self.assertTrue(session._jlpt_badge.isVisible())
                self.assertIn("N5", session._jlpt_badge.text())

                # Grade card 1 to move to card 2
                session._grade(5)
                self.assertFalse(session._showing_back)
                # Card 2: 未知語 has no jlpt
                session._reveal()
                self.assertTrue(session._showing_back)
                self.assertFalse(session._jlpt_badge.isVisible())
                session.close()
            finally:
                store.close()

    def test_show_event_triggers_refine_automatically(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_show.db")
            try:
                store.save(Saved(lemma="本", surface="本", reading="ほん", explanation="책"))
                explainer = MagicMock()
                explainer.refine_words_batch.return_value = {
                    "本": MagicMock(jlpt="N5", formatted_explanation="[핵심] 책")
                }

                win = ReviewWindow(store, explainer=explainer)
                self.assertTrue(win.has_unrefined_words())
                # Trigger show
                win.show()
                self.assertTrue(win.is_refining())
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()
                self.assertFalse(win.is_refining())
                row = store.all()[0]
                self.assertEqual(row["jlpt"], "N5")
                win.close()
            finally:
                store.close()

    def test_chunking_and_api_error_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_chunk_err.db")
            try:
                for i in range(25):
                    store.save(
                        Saved(
                            lemma=f"単語{i}",
                            surface=f"単語{i}",
                            reading=f"たんご{i}",
                            explanation=f"원래설명{i}",
                            context=f"첫문장{i}\n둘째문장{i}\n셋째문장{i}",
                        )
                    )

                chunk_sizes = []
                chunk1_words = []
                chunk2_words = []
                sent_contexts = []
                call_count = 0

                def _fake_refine(batch):
                    nonlocal call_count
                    call_count += 1
                    chunk_sizes.append(len(batch))
                    sent_contexts.extend([ctx for _, ctx in batch])
                    if call_count == 1:
                        chunk1_words.extend([w for w, _ in batch])
                    if call_count == 2:
                        chunk2_words.extend([w for w, _ in batch])
                        raise RuntimeError("Network Timeout")
                    return {
                        w: MagicMock(jlpt="N2", formatted_explanation=f"[핵심] {w} 정제됨")
                        for w, _ctx in batch
                    }

                explainer = MagicMock()
                explainer.refine_words_batch.side_effect = _fake_refine

                win = ReviewWindow(store, explainer=explainer)
                win.start_auto_refine()
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()

                # Chunk sizes should be 20 and 5, and only first context line is sent
                self.assertEqual(chunk_sizes, [20, 5])
                self.assertTrue(all("\n" not in ctx and ctx.startswith("첫문장") for ctx in sent_contexts))
                # Chunk 2 failed: those rows should preserve their original explanation
                rows = {r["lemma"]: r for r in store.all()}
                # Chunk 1 succeeded
                self.assertTrue(len(chunk1_words) == 20)
                for w in chunk1_words:
                    self.assertEqual(rows[w]["jlpt"], "N2")
                    self.assertIn("정제됨", rows[w]["explanation"])
                # Chunk 2 failed, original preserved
                self.assertTrue(len(chunk2_words) == 5)
                for w in chunk2_words:
                    self.assertEqual(rows[w]["jlpt"], "")
                    self.assertTrue(rows[w]["explanation"].startswith("원래설명"))
                win.close()
            finally:
                store.close()

    def test_empty_jlpt_refined_defaults_to_other(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_default_jlpt.db")
            try:
                store.save(Saved(lemma="言葉", surface="言葉", reading="ことば", explanation="말"))
                explainer = MagicMock()
                # Empty jlpt from LLM
                mock_entry = MagicMock(jlpt="", formatted_explanation="[핵심] 말")
                explainer.refine_words_batch.return_value = {"言葉": mock_entry}

                win = ReviewWindow(store, explainer=explainer)
                win.start_auto_refine()
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()

                rows = store.all()
                self.assertEqual(rows[0]["jlpt"], "기타")
                # Ensure no longer unrefined
                self.assertFalse(win.has_unrefined_words())
                win.close()
            finally:
                store.close()

    def test_btn_refine_without_explainer_shows_message(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_no_explainer.db")
            try:
                store.save(Saved(lemma="本", surface="本", reading="ほん", explanation="책"))
                win = ReviewWindow(store, explainer=None)
                win._on_btn_refine_clicked()
                self.assertIn("API", win._refine_status.text())
                win.close()
            finally:
                store.close()

    def test_refine_preserves_scroll_position(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_scroll.db")
            try:
                win = ReviewWindow(store, explainer=None)
                scroll_bar = win._scroll_area.verticalScrollBar()
                if hasattr(scroll_bar, "setRange"):
                    scroll_bar.setRange(0, 300)
                scroll_bar.setValue(150)
                win._on_refine_finished(0)
                self.assertEqual(scroll_bar.value(), 150)
                win.close()
            finally:
                store.close()

    def test_on_refine_finished_after_store_closed_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_closed.db")
            win = ReviewWindow(store, explainer=None)
            win._is_refining = True
            store.close()
            win._on_refine_finished(1)
            self.assertFalse(win.is_refining())
            win.close()

    def test_worker_handles_closed_store_mid_flight_without_error(self):
        import threading

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_mid_close.db")
            thread_errors: list = []
            orig_hook = threading.excepthook
            threading.excepthook = lambda args: thread_errors.append(args.exc_value)
            try:
                store.save(Saved(lemma="走る", surface="走る", reading="はしる", explanation="달리다"))
                explainer = MagicMock()

                def _close_store_during_api(_batch):
                    store.close()
                    return {"走る": MagicMock(jlpt="N5", formatted_explanation="[핵심] 달리다")}

                explainer.refine_words_batch.side_effect = _close_store_during_api
                win = ReviewWindow(store, explainer=explainer)
                win.start_auto_refine()
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                QApplication.processEvents()
                self.assertEqual(thread_errors, [])
                self.assertFalse(win.is_refining())
                win.close()
            finally:
                threading.excepthook = orig_hook
                store.close()

    def test_store_jlpt_case_insensitive_filter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_case.db")
            try:
                store.save(Saved(lemma="猫", surface="猫", reading="ねこ", explanation="고양이"))
                store.update_refined(1, jlpt="n1", explanation="[핵심] 고양이")
                self.assertEqual(len(store.all(jlpt_filter="N1")), 1)
                self.assertEqual(len(store.all(jlpt_filter="n1")), 1)
                self.assertEqual(len(store.search("猫", jlpt_filter="n1")), 1)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
