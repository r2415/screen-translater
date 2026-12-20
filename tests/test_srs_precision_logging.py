"""작업 4 검증: BaseScheduler/SM2Scheduler 추상화 및 review_logs 정밀 로깅."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtWidgets import QApplication  # noqa: E402

from review import srs  # noqa: E402
from review.store import Saved, VocabStore, compute_sibling_group_id  # noqa: E402
from review.study import ReviewSession  # noqa: E402


class SrsPrecisionLoggingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_sm2_scheduler_implements_base_scheduler(self) -> None:
        sched = srs.SM2Scheduler()
        self.assertIsInstance(sched, srs.BaseScheduler)
        ns, due = sched.next_due(srs.CardState(), 5, date(2026, 12, 20))
        self.assertEqual(ns.interval, 1)
        self.assertEqual(due, "2026-12-21")
        recall = sched.predict_recall(ns, 1.0)
        self.assertAlmostEqual(recall, 0.9, places=2)

    def test_answer_time_ms_measures_front_to_reveal_strictly(self) -> None:
        now = [1000]
        with tempfile.TemporaryDirectory() as td:
            store = VocabStore(Path(td) / "vocab.db")
            try:
                store.save(Saved(lemma="食べる", surface="食べた", reading="たべる", gloss="먹다", context="朝ご飯を食べた。"))
                store.save(Saved(lemma="飲む", surface="飲んだ", reading="のむ", gloss="마시다", context="朝ご飯を食べた。"))

                sess = ReviewSession(
                    store,
                    clock_ms=lambda: now[0],
                    semantic_bury_enabled=False,
                )
                # 앞면 표시 시점: 1000ms → 정답 공개 시점: 2350ms => answer_time_ms = 1350ms
                now[0] = 2350
                sess._reveal()
                # 정답 공개 후 채점 버튼 클릭 시점: 6000ms => grade_time_ms = 3650ms
                now[0] = 6000
                sess._grade(5)

                # 두 번째 카드 (같은 context → 동일 sibling_group_id)
                # 앞면 표시 시점: 6000ms → 공개: 6400ms => answer_time_ms = 400ms
                now[0] = 6400
                sess._reveal()
                now[0] = 6900
                sess._grade(3)

                logs = list(reversed(store.get_review_logs(limit=10)))
                self.assertEqual(len(logs), 2)

                l1, l2 = logs[0], logs[1]
                self.assertEqual(l1["answer_time_ms"], 1350)
                self.assertEqual(l1["grade_time_ms"], 3650)
                self.assertEqual(l1["daily_review_count"], 1)
                self.assertEqual(l1["daily_new_count"], 1)
                self.assertTrue(l1["sibling_group_id"])

                self.assertEqual(l2["answer_time_ms"], 400)
                self.assertEqual(l2["grade_time_ms"], 500)
                self.assertEqual(l2["daily_review_count"], 2)
                self.assertEqual(l2["daily_new_count"], 2)
                self.assertEqual(l1["sibling_group_id"], l2["sibling_group_id"])
                self.assertEqual(
                    l1["sibling_group_id"],
                    compute_sibling_group_id("朝ご飯を食べた。", "食べる"),
                )
            finally:
                store.close()

    def test_requeued_card_logs_non_new_and_zero_elapsed(self) -> None:
        now = [1000]
        with tempfile.TemporaryDirectory() as td:
            store = VocabStore(Path(td) / "vocab.db")
            try:
                store.save(Saved(lemma="食べる", surface="食べる", reading="たべる", gloss="먹다"))
                sess = ReviewSession(
                    store,
                    clock_ms=lambda: now[0],
                    semantic_bury_enabled=False,
                )
                now[0] = 1500
                sess._reveal()
                now[0] = 2000
                sess._grade(1)  # 몰랐음 → 재출제

                now[0] = 2500
                sess._reveal()
                now[0] = 3000
                sess._grade(5)  # 재출제 통과

                logs = list(reversed(store.get_review_logs(limit=10)))
                self.assertEqual(len(logs), 2)
                self.assertEqual(logs[0]["daily_new_count"], 1)
                self.assertEqual(logs[1]["daily_new_count"], 1)
                self.assertEqual(logs[1]["elapsed_days"], 0.0)
                self.assertEqual(logs[1]["scheduled_days"], logs[0]["scheduled_days"])
                self.assertTrue(logs[0]["card_sync_id"])
            finally:
                store.close()

    def test_daily_review_counts_no_overcount_on_non_new(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = VocabStore(Path(td) / "vocab.db")
            try:
                store.save(Saved(lemma="猫", surface="猫", reading="ねこ", gloss="고양이"))
                store.save(Saved(lemma="犬", surface="犬", reading="いぬ", gloss="강아지"))
                store.log_review(1, 5, is_new_card=True, elapsed_days=0.0, scheduled_days=1)
                store.log_review(2, 3, is_new_card=False, elapsed_days=0.0, scheduled_days=1)
                rev_cnt, new_cnt = store.get_daily_review_counts()
                self.assertEqual(rev_cnt, 2)
                self.assertEqual(new_cnt, 1)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
