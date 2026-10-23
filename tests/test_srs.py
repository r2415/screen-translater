import unittest
from datetime import date
from review import srs
from review.srs import CardState, due_iso, is_due, parse_date, schedule


class TestSrs(unittest.TestCase):
    def test_sm2_progression_with_good_grade(self):
        s0 = CardState()  # new card: interval=0, ease=2.5, reps=0
        s1 = schedule(s0, 5)
        self.assertEqual(s1.interval, 1)
        self.assertEqual(s1.reps, 1)
        self.assertAlmostEqual(s1.ease, 2.6)

        s2 = schedule(s1, 5)
        self.assertEqual(s2.interval, 6)
        self.assertEqual(s2.reps, 2)
        self.assertAlmostEqual(s2.ease, 2.7)

        s3 = schedule(s2, 5)
        self.assertEqual(s3.interval, round(6 * s2.ease))
        self.assertEqual(s3.reps, 3)

    def test_sm2_failure_resets_interval_and_reps(self):
        s2 = CardState(interval=6, ease=2.7, reps=2, lapses=0)
        sf = schedule(s2, 1)
        self.assertEqual(sf.reps, 0)
        self.assertEqual(sf.lapses, 1)
        self.assertEqual(sf.interval, 1)
        self.assertAlmostEqual(sf.ease, 2.7 - 0.54)

    def test_sm2_vague_passes_but_reduces_ease(self):
        s1 = CardState(interval=1, ease=2.6, reps=1, lapses=0)
        sv = schedule(s1, 3)
        self.assertEqual(sv.reps, 2)
        self.assertEqual(sv.interval, 6)
        self.assertAlmostEqual(sv.ease, 2.6 - 0.14)

    def test_sm2_minimum_ease_floor(self):
        s = CardState(interval=1, ease=1.3, reps=1, lapses=0)
        sf = schedule(s, 1)
        self.assertEqual(sf.ease, 1.3)

    def test_date_helpers(self):
        d = date(2026, 6, 3)
        self.assertEqual(due_iso(d, 6), "2026-06-09")
        self.assertEqual(parse_date("2026-06-09T15:30:00"), date(2026, 6, 9))
        self.assertTrue(is_due(None, d))
        self.assertTrue(is_due("2026-06-01", d))
        self.assertTrue(is_due("2026-06-03", d))
        self.assertFalse(is_due("2026-06-04", d))


if __name__ == "__main__":
    unittest.main()
