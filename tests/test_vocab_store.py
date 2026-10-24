import csv
import sqlite3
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

    def test_jlpt_column_and_unrefined_query(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_jlpt.db")
            try:
                store.save(Saved(lemma="裏切り", surface="裏切り", reading="うらぎり", explanation="배신"))
                rows = store.all()
                self.assertIn("jlpt", rows[0].keys())
                self.assertEqual(rows[0]["jlpt"], "")

                # Unrefined words query
                unrefined = store.get_unrefined_words()
                self.assertEqual(len(unrefined), 1)
                self.assertEqual(unrefined[0]["lemma"], "裏切り")

                # Update refined
                row_id = rows[0]["id"]
                store.update_refined(row_id, jlpt="N1", explanation="[핵심] 배신\n[문맥] 동료를 버림")
                updated = store.all()[0]
                self.assertEqual(updated["jlpt"], "N1")
                self.assertIn("[문맥]", updated["explanation"])

                # Filter by JLPT
                self.assertEqual(len(store.all(jlpt_filter="N1")), 1)
                self.assertEqual(len(store.all(jlpt_filter="N2")), 0)
                self.assertEqual(len(store.get_unrefined_words()), 0)

                # Search with JLPT filter
                self.assertEqual(len(store.search("裏切り", jlpt_filter="N1")), 1)
                self.assertEqual(len(store.search("裏切り", jlpt_filter="N2")), 0)

                # Filter "전체" (should return all)
                self.assertEqual(len(store.all(jlpt_filter="전체")), 1)

                # Update with "기타" and test filter
                store.update_word(row_id, jlpt="기타")
                self.assertEqual(len(store.all(jlpt_filter="기타")), 1)
                self.assertEqual(len(store.all(jlpt_filter="N1")), 0)
                self.assertEqual(len(store.search("裏切り", jlpt_filter="기타")), 1)
            finally:
                store.close()

    def test_migration_adds_jlpt_to_legacy_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE saved_words (
                  id INTEGER PRIMARY KEY,
                  lemma TEXT UNIQUE,
                  surface TEXT,
                  reading TEXT,
                  pos TEXT,
                  gloss TEXT,
                  explanation TEXT,
                  context TEXT,
                  seen_count INTEGER DEFAULT 1,
                  first_seen TEXT,
                  last_seen TEXT,
                  starred INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("INSERT INTO saved_words (lemma) VALUES ('テスト')")
            conn.commit()
            conn.close()

            store = VocabStore(db_path)
            try:
                row = store.all()[0]
                self.assertIn("jlpt", row.keys())
                self.assertEqual(row["jlpt"], "")
            finally:
                store.close()




if __name__ == "__main__":
    unittest.main()
