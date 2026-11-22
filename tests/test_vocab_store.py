import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_save_rejects_empty_lemma_and_falls_back_to_surface(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_empty_lemma.db")
            try:
                with self.assertRaises(ValueError):
                    store.save(Saved(lemma="   ", surface="   "))

                store.save(Saved(lemma="  ", surface=" 食べる ", jlpt="n5"))
                rows = store.all()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["lemma"], "食べる")
                self.assertEqual(rows[0]["surface"], "食べる")
                self.assertEqual(rows[0]["jlpt"], "N5")
                self.assertTrue(store.has_lemma("  食べる  "))
            finally:
                store.close()

    def test_save_does_not_overwrite_structured_explanation_with_brief_one(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_preserve_exp.db")
            try:
                structured = "[핵심] 달리다\n[문맥] 빠르게 이동함"
                store.save(Saved(lemma="走る", surface="走る", explanation=structured, jlpt="N5"))
                store.save(Saved(lemma="走る", surface="走った", explanation="달리다", context="道を走った。"))

                rows = store.all()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["explanation"], structured)
                self.assertEqual(rows[0]["seen_count"], 2)
            finally:
                store.close()

    def test_manual_update_word_prevents_unrefined_overwrite(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_manual_update.db")
            try:
                store.save(Saved(lemma="試す", surface="試す", explanation="초기 뜻"))
                row_id = store.all()[0]["id"]

                store.update_word(row_id, explanation="사용자가 직접 수정한 설명")
                self.assertEqual(store.get_unrefined_words(), [])
                self.assertEqual(store.all()[0]["jlpt"], "기타")

                store.update_word(row_id, jlpt="n2")
                self.assertEqual(store.all()[0]["jlpt"], "N2")
            finally:
                store.close()

    def test_update_refined_preserves_existing_explanation_when_empty_or_none(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_refined_empty.db")
            try:
                store.save(Saved(lemma="守る", surface="守る", explanation="지키다"))
                row_id = store.all()[0]["id"]

                store.update_refined(row_id, jlpt="n3", explanation="   ")
                row = store.all()[0]
                self.assertEqual(row["jlpt"], "N3")
                self.assertEqual(row["explanation"], "지키다")

                updated = store.update_refined_by_lemma("守る", jlpt="n2", explanation="")
                self.assertTrue(updated)
                row = store.all()[0]
                self.assertEqual(row["jlpt"], "N2")
                self.assertEqual(row["explanation"], "지키다")
            finally:
                store.close()

    def test_sync_ankiconnect_scopes_find_notes_to_front_field(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_anki_scope.db")
            try:
                store.save(Saved(lemma="見る", surface="見た", reading="みた", explanation="보다"))
                find_queries: list[str] = []

                def _fake_urlopen(req, timeout=5.0):
                    body = json.loads(req.data.decode("utf-8"))
                    action = body["action"]
                    params = body["params"]
                    if action == "createDeck":
                        resp = {"result": 1, "error": None}
                    elif action == "addNotes":
                        resp = {"result": [None], "error": None}
                    elif action == "findNotes":
                        find_queries.append(params["query"])
                        resp = {"result": [999], "error": None}
                    elif action == "updateNoteFields":
                        resp = {"result": None, "error": None}
                    else:
                        resp = {"result": None, "error": None}

                    class _Resp:
                        def __enter__(self):
                            return self

                        def __exit__(self, *args):
                            return False

                        def read(self):
                            return json.dumps(resp).encode("utf-8")

                    return _Resp()

                with patch("review.store.urllib.request.urlopen", side_effect=_fake_urlopen):
                    summary = store.sync_ankiconnect(deck_name='JP"Deck')

                self.assertEqual(summary, {"added": 0, "updated": 1, "failed": 0})
                self.assertEqual(len(find_queries), 1)
                self.assertIn('front:"', find_queries[0])
                self.assertIn('deck:"JP\\"Deck"', find_queries[0])
            finally:
                store.close()

    def test_schema_creates_indexes_after_migration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fresh_path = Path(tmpdir) / "fresh.db"
            legacy_path = Path(tmpdir) / "legacy.db"
            conn = sqlite3.connect(str(legacy_path))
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
            conn.commit()
            conn.close()

            expected = {
                "idx_saved_words_srs_due",
                "idx_saved_words_last_seen",
                "idx_saved_words_jlpt",
            }
            for db_path in (fresh_path, legacy_path):
                store = VocabStore(db_path)
                try:
                    idx_names = {
                        r["name"]
                        for r in store.conn.execute("PRAGMA index_list(saved_words)")
                    }
                    self.assertTrue(expected.issubset(idx_names), idx_names)
                finally:
                    store.close()

    def test_search_escapes_like_wildcards(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_wildcard.db")
            try:
                store.save(Saved(lemma="100%", surface="100%", explanation="백 퍼센트"))
                store.save(Saved(lemma="200", surface="200", explanation="이백"))

                pct_rows = store.search("%")
                self.assertEqual([r["lemma"] for r in pct_rows], ["100%"])
                self.assertEqual(store.search("_"), [])
            finally:
                store.close()

    def test_update_srs_normalizes_timestamp_due_date(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_due_norm.db")
            try:
                store.save(Saved(lemma="時", surface="時", explanation="시간"))
                row_id = store.all()[0]["id"]
                store.update_srs(
                    row_id,
                    due="2026-06-03T15:30:00",
                    interval=1,
                    ease=2.5,
                    reps=1,
                    lapses=0,
                )
                self.assertEqual(store.due_count("2026-06-03"), 1)
                self.assertEqual(len(store.due_cards(now="2026-06-03")), 1)
            finally:
                store.close()

    def test_context_manager_closes_connection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_ctx_mgr.db"
            with VocabStore(db_path) as store:
                self.assertEqual(store.count(), 0)
            with self.assertRaises(sqlite3.ProgrammingError):
                store.conn.execute("SELECT 1")

    def test_export_csv_escapes_formula_injection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_csv_inj.db")
            csv_path = Path(tmpdir) / "inj.csv"
            try:
                store.save(
                    Saved(
                        lemma="=CMD()",
                        surface="=CMD()",
                        gloss="+SUM(1,2)",
                        explanation="-1+1",
                        context="@evil",
                    )
                )
                store.export_csv(csv_path)
                with open(csv_path, encoding="utf-8-sig", newline="") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["lemma"], "'=CMD()")
                self.assertEqual(rows[0]["surface"], "'=CMD()")
                self.assertEqual(rows[0]["gloss"], "'+SUM(1,2)")
                self.assertEqual(rows[0]["explanation"], "'-1+1")
                self.assertEqual(rows[0]["context"], "'@evil")
            finally:
                store.close()

    def test_all_order_by_srs_due_puts_nulls_first_and_ties_by_last_seen(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_order_due.db")
            try:
                store.save(Saved(lemma="due_set", surface="due_set"))
                due_id = store.all()[0]["id"]
                store.update_srs(due_id, due="2026-06-10", interval=6, ease=2.5, reps=1, lapses=0)

                store.save(Saved(lemma="null_older", surface="null_older"))
                store.save(Saved(lemma="null_newer", surface="null_newer"))
                store.conn.execute(
                    "UPDATE saved_words SET last_seen = '2026-06-01T10:00:00' WHERE lemma = 'null_older'"
                )
                store.conn.execute(
                    "UPDATE saved_words SET last_seen = '2026-06-02T10:00:00' WHERE lemma = 'null_newer'"
                )
                store.conn.commit()

                ordered = [r["lemma"] for r in store.all(order="srs_due ASC")]
                self.assertEqual(ordered, ["null_newer", "null_older", "due_set"])
            finally:
                store.close()

    def test_one_shot_word_with_jlpt_but_brief_explanation_is_unrefined(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_oneshot_unrefined.db")
            try:
                store.save(
                    Saved(
                        lemma="裏切る",
                        surface="裏切る",
                        reading="うらぎる",
                        explanation="배신하다",
                        jlpt="N1",
                    )
                )
                unrefined = store.get_unrefined_words()
                self.assertEqual([r["lemma"] for r in unrefined], ["裏切る"])

                store.update_refined(unrefined[0]["id"], jlpt="N1", explanation="[핵심] 배신하다")
                self.assertEqual(store.get_unrefined_words(), [])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
