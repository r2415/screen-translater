import csv
import tempfile
import unittest
from pathlib import Path

from review.store import Saved, VocabStore


class TestVocabStore(unittest.TestCase):
    def test_export_csv_includes_gloss(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            csv_path = Path(tmpdir) / "out.csv"
            store = VocabStore(db_path)
            try:
                store.save(
                    Saved(
                        lemma="食べる",
                        surface="食べた",
                        reading="たべた",
                        pos="動詞",
                        gloss="to eat",
                        explanation="",
                        context="ご飯を食べた。",
                    )
                )
                count = store.export_csv(csv_path)
                self.assertEqual(count, 1)

                with open(csv_path, encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    rows = list(reader)

                self.assertEqual(len(rows), 1)
                self.assertIn("gloss", rows[0])
                self.assertEqual(rows[0]["gloss"], "to eat")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
