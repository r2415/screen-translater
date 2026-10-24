import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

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
                self.assertFalse(win.is_refining())

                # Check store updated
                rows = store.all()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["jlpt"], "N5")
                self.assertIn("[핵심] 달리다", rows[0]["explanation"])
            finally:
                store.close()

    def test_cancellation_flag_stops_worker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_cancel.db")
            try:
                for i in range(15):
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
                self.assertFalse(win.is_refining())
            finally:
                store.close()

    def test_srs_card_shows_jlpt_badge(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_srs_badge.db")
            try:
                store.save(Saved(lemma="食べる", surface="食べる", reading="たべる", explanation="먹다", jlpt="N5"))
                store.save(Saved(lemma="未知語", surface="未知語", reading="みちご", explanation="알 수 없음"))

                session = ReviewSession(store)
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
                self.assertFalse(win.is_refining())
                row = store.all()[0]
                self.assertEqual(row["jlpt"], "N5")
            finally:
                store.close()

    def test_chunking_and_api_error_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_chunk_err.db")
            try:
                for i in range(15):
                    store.save(Saved(lemma=f"単語{i}", surface=f"単語{i}", reading=f"たんご{i}", explanation=f"원래설명{i}"))

                chunk_sizes = []
                chunk1_words = []
                chunk2_words = []
                call_count = 0

                def _fake_refine(batch):
                    nonlocal call_count
                    call_count += 1
                    chunk_sizes.append(len(batch))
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

                # Chunk sizes should be 10 and 5
                self.assertEqual(chunk_sizes, [10, 5])
                # Chunk 2 failed: those rows should preserve their original explanation
                rows = {r["lemma"]: r for r in store.all()}
                # Chunk 1 succeeded
                self.assertTrue(len(chunk1_words) == 10)
                for w in chunk1_words:
                    self.assertEqual(rows[w]["jlpt"], "N2")
                    self.assertIn("정제됨", rows[w]["explanation"])
                # Chunk 2 failed, original preserved
                self.assertTrue(len(chunk2_words) == 5)
                for w in chunk2_words:
                    self.assertEqual(rows[w]["jlpt"], "")
                    self.assertTrue(rows[w]["explanation"].startswith("원래설명"))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
