import io
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtWidgets import QApplication

from llm import backend
from morph.tokenizer import Morpheme
from review.store import Saved, VocabStore
from review.study import ReviewSession
from review.view import ReviewWindow
from ui.overlay import Overlay


class TestAutoRefinePipeline(unittest.TestCase):
    def test_auto_refine_keeps_explanation_in_original_sentence(self):
        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        store = VocabStore(":memory:")
        try:
            explainer = MagicMock()
            refined = "[핵심] 첫 문장의 설명"
            other = "[핵심] 둘째 문장의 설명"
            explainer.refine_words_batch.return_value = {
                "猫": MagicMock(jlpt="N5", formatted_explanation=refined),
            }
            overlay = Overlay(explainer=explainer, vocab=store)
            first = Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞", meaning="[핵심] 고양이")
            second = Morpheme(surface="猫", lemma="猫", reading="ねこ", pos="名詞", meaning=other)

            with patch("ui.overlay.threading.Thread") as thread:
                overlay.show_result("猫がいる。", [first], None, translation="고양이가 있다.")
                overlay._on_chip_clicked(first)
                overlay._on_add_clicked()
                thread.assert_called_once()
                worker = thread.call_args.kwargs

                overlay.show_result("猫を見た。", [second], None, translation="고양이를 봤다.")
                overlay._on_chip_clicked(second)
                worker["target"](*worker["args"])

            app.processEvents()
            self.assertEqual(overlay._current_saved.explanation, other)
            self.assertEqual(overlay._d_llm.text(), other)
            self.assertEqual(overlay._llm_cache.get("猫|猫を見た。"), other)
            self.assertEqual(overlay._llm_cache.get("猫|猫がいる。"), refined)
            self.assertEqual(store.get_by_lemma("猫")["explanation"], refined)
        finally:
            store.close()

    def test_pending_refinement_preserves_manual_edit(self):
        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        for refine_on_save in (False, True):
            with self.subTest(refine_on_save=refine_on_save):
                store = VocabStore(":memory:")
                try:
                    saved = Saved(lemma="猫", surface="猫", explanation="고양이", context="猫がいる。")
                    store.save(saved)
                    row_id = store.all()[0]["id"]
                    explainer = MagicMock()

                    def refine(_items, store=store, row_id=row_id):
                        store.update_word(row_id, explanation="직접 쓴 설명", context="猫を見た。")
                        return {"猫": MagicMock(jlpt="N5", formatted_explanation="[핵심] 이전 설명")}

                    explainer.refine_words_batch.side_effect = refine
                    with patch("review.view.threading.Thread") as thread:
                        if refine_on_save:
                            widget = Overlay(explainer=explainer, vocab=store)
                            widget._maybe_auto_refine_saved(saved)
                        else:
                            widget = ReviewWindow(store, explainer=explainer)
                            widget.start_auto_refine()
                        thread.call_args.kwargs["target"](*thread.call_args.kwargs.get("args", ()))

                    app.processEvents()
                    row = store.get_by_id(row_id)
                    self.assertEqual(row["explanation"], "직접 쓴 설명")
                    self.assertEqual(row["context"], "猫を見た。")
                    self.assertEqual(row["jlpt"], "")
                finally:
                    store.close()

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
                QApplication.processEvents()
                self.assertFalse(win.is_refining())
            finally:
                store.close()

    def test_srs_card_shows_jlpt_badge(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_srs_badge.db")
            session = None
            try:
                # 신규 카드는 최근 저장 순서로 표시된다. 시스템 시계 정밀도에 의존하지 않는다.
                times = ["2026-12-20T10:00:00.000001", "2026-12-20T10:00:00.000002"]
                with patch("review.store._now", side_effect=times):
                    store.save(Saved(lemma="未知語", surface="未知語", reading="みちご", explanation="알 수 없음"))
                    store.save(Saved(lemma="食べる", surface="食べる", reading="たべる", explanation="먹다", jlpt="N5"))

                session = ReviewSession(store)
                session.show()
                QApplication.processEvents()
                self.assertEqual([row["lemma"] for row in session._queue], ["食べる", "未知語"])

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
                if session is not None:
                    session.close()
                    QApplication.processEvents()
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

    def test_batch_refinement_preserves_explanations_when_response_is_blank(self):
        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        store = VocabStore(":memory:")
        try:
            store.save(Saved(lemma="猫", surface="猫", explanation="고양이"))
            store.save(Saved(lemma="犬", surface="犬", explanation="개"))
            explainer = MagicMock()
            explainer.refine_words_batch.return_value = {
                "猫": MagicMock(jlpt="N5", formatted_explanation=""),
                "犬": MagicMock(jlpt="N5", formatted_explanation=" \t\n"),
            }

            win = ReviewWindow(store, explainer=explainer)
            win.start_auto_refine()
            win._refine_thread.join(timeout=2.0)
            self.assertFalse(win._refine_thread.is_alive())
            app.processEvents()

            rows = {row["lemma"]: row for row in store.get_unrefined_words()}
            self.assertEqual(
                {lemma: row["explanation"] for lemma, row in rows.items()},
                {"猫": "고양이", "犬": "개"},
            )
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

                rows = store.all()
                self.assertEqual(rows[0]["jlpt"], "기타")
                # Ensure no longer unrefined
                self.assertFalse(win.has_unrefined_words())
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
            finally:
                store.close()

    def test_refine_preserves_scroll_position(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_scroll.db")
            try:
                for i in range(20):
                    store.save(Saved(lemma=str(i), surface=str(i)))
                win = ReviewWindow(store, explainer=None)
                win.resize(500, 360)
                win.reload()
                win.show()
                QApplication.processEvents()
                scroll_bar = win._scroll_area.verticalScrollBar()
                scroll_bar.setValue(150)
                self.assertEqual(scroll_bar.value(), 150)
                win._on_refine_finished(0)
                QApplication.processEvents()
                self.assertEqual(scroll_bar.value(), 150)
            finally:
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

    def test_luna_truncation_splits_batch_and_refines_all_ten_words(self):
        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        store = VocabStore(":memory:")
        win = None
        try:
            for i in range(10):
                store.save(
                    Saved(
                        lemma=f"単語{i}",
                        surface=f"単語{i}",
                        reading=f"たんご{i}",
                        explanation=f"원래설명{i}",
                    )
                )
            call_sizes: list[int] = []

            def _fake_open(req, timeout=None):
                payload = json.loads(req.data)
                prompt_text = payload["messages"][-1]["content"]
                words = re.findall(r"^- (単語\d+)", prompt_text, flags=re.MULTILINE)
                call_sizes.append(len(words))
                if len(words) > 5:
                    envelope = {
                        "choices": [
                            {
                                "message": {"content": '{"単語0":{"jlpt":"N3","meaning":"잘린'},
                                "finish_reason": "length",
                            }
                        ]
                    }
                else:
                    body = {
                        w: {"jlpt": "N3", "meaning": f"{w} 정제뜻"}
                        for w in words
                    }
                    envelope = {
                        "choices": [
                            {
                                "message": {"content": json.dumps(body, ensure_ascii=False)},
                                "finish_reason": "stop",
                            }
                        ]
                    }
                return io.BytesIO(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))

            explainer = backend.OpenAICompatExplainer(api_key="luna-key", luna_fallback=True)
            with patch.object(backend, "_OPENAI_URL_OPENER") as opener:
                opener.open.side_effect = _fake_open
                win = ReviewWindow(store, explainer=explainer)
                win.start_auto_refine()
                if win._refine_thread:
                    win._refine_thread.join(timeout=2.0)
                app.processEvents()

            self.assertEqual(call_sizes, [10, 5, 5])
            rows = store.all()
            self.assertEqual(len(rows), 10)
            for row in rows:
                self.assertEqual(row["jlpt"], "N3")
                self.assertIn("[핵심]", row["explanation"])
            self.assertFalse(win.has_unrefined_words())
            self.assertEqual(win._failed_refine_rows, set())
            self.assertEqual(win._last_refine_error, "")
            self.assertTrue(win._refine_status.isHidden())
        finally:
            if win is not None:
                win.close()
            store.close()

    def test_truncation_on_single_word_stops_and_shows_ui_error_without_advancing_progress(self):
        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        store = VocabStore(":memory:")
        win = None
        try:
            with patch(
                "review.store._now",
                side_effect=["2026-12-20T10:00:00.000001", "2026-12-20T10:00:00.000002"],
            ):
                store.save(
                    Saved(lemma="単語1", surface="単語1", reading="たんご1", explanation="원래설명1")
                )
                store.save(
                    Saved(lemma="単語0", surface="単語0", reading="たんご0", explanation="원래설명0")
                )

            def _fake_refine(batch):
                if len(batch) > 1:
                    raise backend.ResponseTruncatedError()
                lemma = batch[0][0]
                if lemma == "単語0":
                    return {"単語0": backend.RefinedEntry(jlpt="N4", meaning="단어0 뜻")}
                raise backend.ResponseTruncatedError()

            explainer = MagicMock()
            explainer.refine_words_batch.side_effect = _fake_refine
            win = ReviewWindow(store, explainer=explainer)
            progress_events: list[tuple[int, int]] = []
            win._refine_signals.progress.connect(lambda cur, tot: progress_events.append((cur, tot)))

            win.start_auto_refine()
            if win._refine_thread:
                win._refine_thread.join(timeout=2.0)
            app.processEvents()

            row0 = store.get_by_lemma("単語0")
            row1 = store.get_by_lemma("単語1")
            self.assertEqual(row0["jlpt"], "N4")
            self.assertIn("[핵심] 단어0 뜻", row0["explanation"])
            self.assertEqual(row1["jlpt"], "")
            self.assertEqual(row1["explanation"], "원래설명1")
            self.assertIn(row1["id"], {int(k[0]) for k in win._failed_refine_rows})
            self.assertEqual(progress_events, [(1, 2)])
            self.assertIn("중단", win._last_refine_error)
            self.assertIn("출력 토큰 상한", win._last_refine_error)
            self.assertEqual(win._refine_status.text(), win._last_refine_error)
            self.assertFalse(win._refine_status.isHidden())
        finally:
            if win is not None:
                win.close()
            store.close()

    def test_cancellation_during_truncation_prevents_split_retry(self):
        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        store = VocabStore(":memory:")
        win = None
        try:
            for i in range(4):
                store.save(
                    Saved(
                        lemma=f"単語{i}",
                        surface=f"単語{i}",
                        reading=f"たんご{i}",
                        explanation=f"원래설명{i}",
                    )
                )
            explainer = MagicMock()
            win = ReviewWindow(store, explainer=explainer)

            def _cancel_and_truncate(_batch):
                win.stop_refine()
                raise backend.ResponseTruncatedError()

            explainer.refine_words_batch.side_effect = _cancel_and_truncate
            win.start_auto_refine()
            if win._refine_thread:
                win._refine_thread.join(timeout=2.0)
            app.processEvents()

            self.assertEqual(explainer.refine_words_batch.call_count, 1)
            self.assertEqual(win._last_refine_error, "")
            self.assertEqual(win._failed_refine_rows, set())
        finally:
            if win is not None:
                win.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
