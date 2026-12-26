import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path

from review.store import Saved, VocabStore


class TestVocabStore(unittest.TestCase):
    def test_export_csv_and_anki_tsv_v5_columns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            csv_path = Path(tmpdir) / "out.csv"
            tsv_path = Path(tmpdir) / "out.tsv"
            store = VocabStore(db_path)
            try:
                gloss = "1. 걸다, 매달다\n2. (시간·돈을) 들이다"
                inserted = store.save(
                    Saved(
                        lemma="掛ける",
                        surface="掛けた",
                        reading="かける",
                        pos="動詞",
                        gloss=gloss,
                        kanji="掛  걸 괘 · 音 カイ · 訓 か.ける",
                        context="時間を掛けた。",
                        context_translation="시간을 들였다.",
                        jlpt="N4",
                    )
                )
                self.assertTrue(inserted)
                self.assertEqual(store.export_csv(csv_path), 1)
                self.assertEqual(store.export_anki_tsv(tsv_path), 1)

                with open(csv_path, encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    rows = list(reader)

                self.assertEqual(
                    reader.fieldnames,
                    [
                        "lemma", "surface", "reading", "pos", "gloss", "kanji",
                        "context", "context_translation", "seen_count", "first_seen",
                        "last_seen", "starred", "jlpt",
                    ],
                )
                self.assertEqual(len(rows), 1)
                self.assertNotIn("explanation", rows[0])
                self.assertEqual(rows[0]["gloss"], gloss)
                self.assertEqual(rows[0]["kanji"], "掛  걸 괘 · 音 カイ · 訓 か.ける")
                self.assertEqual(rows[0]["context_translation"], "시간을 들였다.")

                lines = tsv_path.read_text(encoding="utf-8").splitlines()
                card_fields = lines[-1].split("\t")
                self.assertEqual(len(card_fields), 6)
                self.assertEqual(card_fields[0], "掛ける")
                self.assertEqual(card_fields[1], "かける")
                self.assertIn("1. 걸다, 매달다<br>2. (시간·돈을) 들이다", card_fields[2])
                self.assertIn("<small>掛  걸 괘 · 音 カイ · 訓 か.ける</small>", card_fields[2])
                self.assertIn("時間を掛けた。<br><small>시간을 들였다.</small>", card_fields[3])
                self.assertEqual(card_fields[4], "N4")
            finally:
                store.close()

    def test_crud_and_query_methods(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_crud.db"
            store = VocabStore(db_path)
            try:
                self.assertEqual(store.count(), 0)
                self.assertFalse(store.has_lemma("見る"))

                # 1. Save word with all 6 dictionary fields
                self.assertTrue(
                    store.save(
                        Saved(
                            lemma="見る",
                            surface="見た",
                            reading="みる",
                            pos="動詞",
                            gloss="보다",
                            kanji="見  볼 견",
                            context="映画を見た。",
                            context_translation="영화를 보았다.",
                            jlpt="N5",
                        )
                    )
                )
                self.assertEqual(store.count(), 1)
                self.assertTrue(store.has_lemma("見る"))
                self.assertEqual(store.get_saved_lemmas(), {"見る"})

                rows = store.all()
                row_id = rows[0]["id"]

                # 2. Update word explicitly
                store.update_word(
                    row_id,
                    reading="みたら",
                    gloss="1. 보다\n2. 살피다",
                    kanji="見  볼 견 · 音 ケン",
                    context="海を見た。",
                    context_translation="바다를 보았다.",
                    jlpt="N4",
                )
                updated_row = store.all()[0]
                self.assertEqual(updated_row["reading"], "みたら")
                self.assertEqual(updated_row["gloss"], "1. 보다\n2. 살피다")
                self.assertEqual(updated_row["kanji"], "見  볼 견 · 音 ケン")
                self.assertEqual(updated_row["context"], "海を見た。")
                self.assertEqual(updated_row["context_translation"], "바다를 보았다.")
                self.assertEqual(updated_row["jlpt"], "N4")

                # 3. Star toggle & search (including kanji and context_translation)
                store.set_star(row_id, True)
                self.assertEqual(len(store.search("海", starred_only=True)), 1)
                self.assertEqual(len(store.search("볼 견", starred_only=True)), 1)
                self.assertEqual(len(store.search("바다를 보았다", starred_only=True)), 1)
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

    def test_duplicate_active_save_is_immutable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "dup.db")
            try:
                events = []
                store.set_change_listener(lambda: events.append(1))
                self.assertTrue(
                    store.save(
                        Saved(
                            lemma="裏切る",
                            surface="裏切った",
                            reading="うらぎる",
                            pos="動詞",
                            gloss="배신하다",
                            kanji="裏  속 리 · 切  끊을 절",
                            context="彼は仲間を裏切った。",
                            context_translation="그는 동료를 배신했다.",
                            jlpt="N2",
                        )
                    )
                )
                self.assertEqual(len(events), 1)
                store.mark_rows_synced(store.get_dirty_rows())
                before = dict(store.get_by_lemma("裏切る"))
                self.assertEqual(before["dirty"], 0)

                saved_again = store.save(
                    Saved(
                        lemma="裏切る",
                        surface="裏切る",
                        reading="다른읽기",
                        pos="名詞",
                        gloss="다른 뜻",
                        kanji="다른 한자",
                        context="新しい例文。",
                        context_translation="새로운 예문 뜻.",
                        jlpt="N1",
                    )
                )
                self.assertFalse(saved_again)
                self.assertEqual(len(events), 1)
                after = dict(store.get_by_lemma("裏切る"))
                self.assertEqual(after, before)
            finally:
                store.close()

    def test_jlpt_filter_case_insensitive_and_other(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_jlpt.db")
            try:
                store.save(Saved(lemma="裏切り", surface="裏切り", reading="うらぎり", gloss="배신", jlpt="n1"))
                store.save(Saved(lemma="テスト", surface="テスト", reading="てすと", gloss="시험", jlpt=""))
                self.assertEqual(len(store.all(jlpt_filter="N1")), 1)
                self.assertEqual(len(store.all(jlpt_filter="n1")), 1)
                self.assertEqual(len(store.all(jlpt_filter="N2")), 0)
                self.assertEqual(len(store.all(jlpt_filter="전체")), 2)
                self.assertEqual([r["lemma"] for r in store.all(jlpt_filter="기타")], ["テスト"])
                self.assertEqual(len(store.search("裏切り", jlpt_filter="N1")), 1)
                self.assertEqual(len(store.search("裏切り", jlpt_filter="N2")), 0)

                row_id = store.get_by_lemma("裏切り")["id"]
                store.update_word(row_id, jlpt="기타")
                self.assertEqual(len(store.all(jlpt_filter="기타")), 2)
                self.assertEqual(len(store.all(jlpt_filter="N1")), 0)
                self.assertEqual(len(store.search("裏切り", jlpt_filter="기타")), 1)
            finally:
                store.close()

    def test_migration_v0_and_v4_to_v5_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            v0_path = Path(tmpdir) / "legacy_v0.db"
            conn = sqlite3.connect(str(v0_path))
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
            conn.execute("INSERT INTO saved_words (lemma, gloss, explanation) VALUES ('テスト', '시험', '구 설명')")
            conn.commit()
            conn.close()

            store = VocabStore(v0_path)
            try:
                cols = {r["name"] for r in store.conn.execute("PRAGMA table_info(saved_words)")}
                self.assertEqual(store.conn.execute("PRAGMA user_version").fetchone()[0], 5)
                self.assertIn("kanji", cols)
                self.assertIn("context_translation", cols)
                self.assertIn("jlpt", cols)
                for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
                    self.assertNotIn(dropped, cols)
                row = store.get_by_lemma("テスト")
                self.assertIsNotNone(row)
                self.assertEqual(row["gloss"], "시험")
                self.assertEqual(row["kanji"], "")
                self.assertEqual(row["context_translation"], "")
                self.assertEqual(row["jlpt"], "")
            finally:
                store.close()

            v4_path = Path(tmpdir) / "legacy_v4.db"
            conn = sqlite3.connect(str(v4_path))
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
                  starred INTEGER DEFAULT 0,
                  srs_due TEXT,
                  srs_interval INTEGER DEFAULT 0,
                  srs_ease REAL DEFAULT 2.5,
                  srs_reps INTEGER DEFAULT 0,
                  srs_lapses INTEGER DEFAULT 0,
                  jlpt TEXT DEFAULT '',
                  manual_edited INTEGER DEFAULT 0,
                  refine_policy_updated_at TEXT,
                  updated_at TEXT,
                  srs_updated_at TEXT,
                  starred_updated_at TEXT,
                  meta_updated_at TEXT,
                  deleted_at TEXT,
                  reset_at TEXT,
                  last_pushed_revision INTEGER,
                  dirty INTEGER DEFAULT 1
                )
                """
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, gloss, explanation, manual_edited, refine_policy_updated_at, dirty) "
                "VALUES ('約束', '약속', '수동 설명', 1, '2026-12-20T09:00:00Z', 1)"
            )
            conn.execute("PRAGMA user_version = 4")
            conn.commit()
            conn.close()

            for _ in range(2):
                reopened = VocabStore(v4_path)
                try:
                    cols = {r["name"] for r in reopened.conn.execute("PRAGMA table_info(saved_words)")}
                    self.assertEqual(reopened.conn.execute("PRAGMA user_version").fetchone()[0], 5)
                    self.assertIn("kanji", cols)
                    self.assertIn("context_translation", cols)
                    for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
                        self.assertNotIn(dropped, cols)
                    row = reopened.get_by_lemma("約束")
                    self.assertIsNotNone(row)
                    self.assertEqual(row["gloss"], "약속")
                    self.assertEqual(row["dirty"], 1)
                finally:
                    reopened.close()
