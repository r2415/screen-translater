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

    def test_crud_and_query_methods(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_crud.db"
            store = VocabStore(db_path)
            try:
                self.assertEqual(store.count(), 0)
                self.assertFalse(store.has_lemma("見る"))

                # 1. Save word
                store.save(Saved(lemma="見る", surface="見た", reading="みた", pos="動詞", explanation="보다"))
                self.assertEqual(store.count(), 1)
                self.assertTrue(store.has_lemma("見る"))
                self.assertEqual(store.get_saved_lemmas(), {"見る"})

                rows = store.all()
                row_id = rows[0]["id"]

                # 2. Update word inline
                store.update_word(row_id, reading="みたら", explanation="보았더니", context="海を見た。")
                updated_row = store.all()[0]
                self.assertEqual(updated_row["reading"], "みたら")
                self.assertEqual(updated_row["explanation"], "보았더니")
                self.assertEqual(updated_row["context"], "海を見た。")

                # 3. Star toggle & search
                store.set_star(row_id, True)
                self.assertEqual(len(store.search("海", starred_only=True)), 1)
                self.assertEqual(len(store.search("존재하지않음")), 0)

                # 4. SRS schedule update & due query
                self.assertEqual(store.due_count("2026-06-01"), 1)
                store.update_srs(row_id, due="2026-06-10", interval=6, ease=2.6, reps=1, lapses=0)
                self.assertEqual(store.due_count("2026-06-01"), 0)
                self.assertEqual(store.due_count("2026-06-15"), 1)

                # 5. Delete word
                store.delete(row_id)
                self.assertEqual(store.count(), 0)
                self.assertFalse(store.has_lemma("見る"))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
