"""SQLite v5 마이그레이션, 중복 불변, Soft Delete, 도메인 타임스탬프 및 동기화 훅 단위 테스트."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from review.store import Saved, VocabStore, local_iso_to_utc


def _create_v2_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            """
            CREATE TABLE saved_words (
              id            INTEGER PRIMARY KEY,
              lemma         TEXT UNIQUE,
              surface       TEXT,
              reading       TEXT,
              pos           TEXT,
              gloss         TEXT,
              explanation   TEXT,
              context       TEXT,
              seen_count    INTEGER DEFAULT 1,
              first_seen    TEXT,
              last_seen     TEXT,
              starred       INTEGER DEFAULT 0,
              srs_due       TEXT,
              srs_interval  INTEGER DEFAULT 0,
              srs_ease      REAL DEFAULT 2.5,
              srs_reps      INTEGER DEFAULT 0,
              srs_lapses    INTEGER DEFAULT 0,
              jlpt          TEXT DEFAULT '',
              manual_edited INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            INSERT INTO saved_words
                (lemma, surface, reading, gloss, explanation, first_seen, last_seen,
                 starred, srs_due, srs_reps, srs_lapses, manual_edited)
            VALUES ('猫', '猫', 'ねこ', '고양이', '구 설명', '2026-12-01T10:00:00', '2026-12-02T11:00:00',
                    0, NULL, 0, 0, 0)
            """
        )
        conn.execute(
            """
            INSERT INTO saved_words
                (lemma, surface, reading, gloss, explanation, first_seen, last_seen,
                 starred, srs_due, srs_interval, srs_reps, srs_lapses, manual_edited)
            VALUES ('犬', '犬', 'いぬ', '개', '구 설명2', '2026-12-01T12:00:00', '2026-12-03T13:00:00',
                    1, '2026-12-25', 6, 2, 0, 1)
            """
        )
        conn.execute("PRAGMA user_version = 2")
        conn.execute(
            "INSERT INTO saved_words (lemma, last_seen, srs_lapses) "
            "VALUES ('鳥', '2026-12-03T13:00:00', 4)"
        )
        conn.commit()
    finally:
        conn.close()


def _create_legacy_v1_db(path: Path, user_version: int) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            """
            CREATE TABLE saved_words (
              id            INTEGER PRIMARY KEY,
              lemma         TEXT UNIQUE,
              surface       TEXT,
              reading       TEXT,
              pos           TEXT,
              gloss         TEXT,
              explanation   TEXT,
              context       TEXT,
              seen_count    INTEGER DEFAULT 1,
              first_seen    TEXT,
              last_seen     TEXT,
              starred       INTEGER DEFAULT 0,
              srs_due       TEXT,
              srs_interval  INTEGER DEFAULT 0,
              srs_ease      REAL DEFAULT 2.5,
              srs_reps      INTEGER DEFAULT 0,
              srs_lapses    INTEGER DEFAULT 0,
              jlpt          TEXT DEFAULT '',
              manual_edited INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            "INSERT INTO saved_words (lemma, surface, gloss, explanation, first_seen, last_seen, manual_edited) "
            "VALUES ('約束', '約束', '약속', '수동 메모', '2026-12-01T10:00:00', '2026-12-01T10:00:00', 0)"
        )
        conn.execute(f"PRAGMA user_version = {user_version}")
        conn.commit()
    finally:
        conn.close()


def _base_row(**overrides) -> dict:
    row = {
        "lemma": "約束",
        "surface": "約束",
        "reading": "やくそく",
        "pos": "名詞",
        "gloss": "약속",
        "kanji": "",
        "context": "",
        "context_translation": "",
        "seen_count": 1,
        "first_seen": "2026-12-20T10:00:00",
        "last_seen": "2026-12-20T10:00:00",
        "starred": 0,
        "srs_due": None,
        "srs_interval": 0,
        "srs_ease": 2.5,
        "srs_reps": 0,
        "srs_lapses": 0,
        "jlpt": "N3",
        "updated_at": "2026-12-20T09:00:01.000Z",
        "srs_updated_at": None,
        "starred_updated_at": None,
        "meta_updated_at": "2026-12-20T09:00:01.000Z",
        "deleted_at": None,
        "reset_at": None,
    }
    row.update(overrides)
    return row


class TestSupabaseStoreV5(unittest.TestCase):
    def test_v0_v1_v2_to_v5_migration_backfills_timestamps_drops_legacy_cols(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            v2_path = Path(tmpdir) / "v2.db"
            _create_v2_db(v2_path)
            store = VocabStore(v2_path)
            try:
                version = store.conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(version, 5)
                cols = {r["name"] for r in store.conn.execute("PRAGMA table_info(saved_words)")}
                self.assertIn("kanji", cols)
                self.assertIn("context_translation", cols)
                for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
                    self.assertNotIn(dropped, cols)

                tables = {
                    r["name"]
                    for r in store.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("sync_meta", tables)

                unreviewed = store.get_by_lemma("猫")
                assert unreviewed is not None
                self.assertEqual(unreviewed["gloss"], "고양이")
                self.assertEqual(unreviewed["kanji"], "")
                self.assertEqual(unreviewed["context_translation"], "")
                self.assertEqual(unreviewed["updated_at"], local_iso_to_utc("2026-12-02T11:00:00"))
                self.assertEqual(unreviewed["meta_updated_at"], unreviewed["updated_at"])
                self.assertEqual(unreviewed["dirty"], 1)
                self.assertIsNone(unreviewed["deleted_at"])
                self.assertIsNone(unreviewed["reset_at"])
                self.assertIsNone(unreviewed["srs_updated_at"])
                self.assertIsNone(unreviewed["starred_updated_at"])

                reviewed = store.get_by_lemma("犬")
                assert reviewed is not None
                self.assertTrue(reviewed["updated_at"].endswith("Z"))
                self.assertEqual(reviewed["meta_updated_at"], reviewed["updated_at"])
                self.assertEqual(reviewed["srs_updated_at"], reviewed["updated_at"])
                self.assertEqual(reviewed["starred_updated_at"], reviewed["updated_at"])
                self.assertEqual(reviewed["dirty"], 1)
                lapses_only = store.get_by_lemma("鳥")
                self.assertEqual(lapses_only["srs_updated_at"], local_iso_to_utc("2026-12-03T13:00:00"))

                store.delete(unreviewed["id"])
                tombstone = next(dict(row) for row in store.get_dirty_rows() if row["lemma"] == "猫")
            finally:
                store.close()

            reopened = VocabStore(v2_path)
            try:
                reopened_row = next(row for row in reopened.get_dirty_rows() if row["lemma"] == "猫")
                self.assertEqual(dict(reopened_row), tombstone)
            finally:
                reopened.close()

            for legacy_ver in (0, 1):
                legacy_path = Path(tmpdir) / f"legacy_v{legacy_ver}.db"
                _create_legacy_v1_db(legacy_path, legacy_ver)
                legacy_store = VocabStore(legacy_path)
                try:
                    self.assertEqual(legacy_store.conn.execute("PRAGMA user_version").fetchone()[0], 5)
                    cols = {r["name"] for r in legacy_store.conn.execute("PRAGMA table_info(saved_words)")}
                    for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
                        self.assertNotIn(dropped, cols)
                    row = legacy_store.get_by_lemma("約束")
                    assert row is not None
                    self.assertEqual(row["gloss"], "약속")
                    self.assertTrue(row["updated_at"].endswith("Z"))
                    self.assertEqual(row["meta_updated_at"], row["updated_at"])
                    self.assertEqual(row["dirty"], 1)
                    self.assertIsNone(row["deleted_at"])
                    self.assertIsNone(row["reset_at"])
                finally:
                    legacy_store.close()

    def test_v3_and_v4_upgrade_drops_legacy_columns_and_preserves_pending_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "v4.db"
            conn = sqlite3.connect(str(path))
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
                "INSERT INTO saved_words (lemma, surface, gloss, explanation, context, starred, "
                "manual_edited, refine_policy_updated_at, updated_at, starred_updated_at, "
                "meta_updated_at, dirty) "
                "VALUES ('鳥', '鳥', '새', '수동 설명', '鳥が飛ぶ。', 1, 1, "
                "'2026-12-20T09:00:01Z', '2026-12-20T09:00:02Z', '2026-12-20T09:00:02Z', "
                "'2026-12-20T09:00:01Z', 1)"
            )
            conn.execute("PRAGMA user_version = 4")
            conn.commit()
            conn.close()

            for _ in range(2):
                reopened = VocabStore(path)
                try:
                    version = reopened.conn.execute("PRAGMA user_version").fetchone()[0]
                    self.assertEqual(version, 5)
                    cols = {r["name"] for r in reopened.conn.execute("PRAGMA table_info(saved_words)")}
                    self.assertIn("kanji", cols)
                    self.assertIn("context_translation", cols)
                    for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
                        self.assertNotIn(dropped, cols)
                    row = reopened.get_by_lemma("鳥")
                    assert row is not None
                    self.assertEqual(row["gloss"], "새")
                    self.assertEqual(row["context"], "鳥が飛ぶ。")
                    self.assertEqual(row["starred"], 1)
                    self.assertEqual(row["kanji"], "")
                    self.assertEqual(row["context_translation"], "")
                    self.assertEqual(len(reopened.get_dirty_rows()), 1)
                finally:
                    reopened.close()

    def test_soft_delete_hides_from_all_active_queries_and_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "soft_delete.db")
            try:
                self.assertTrue(
                    store.save(
                        Saved(
                            lemma="裏切り",
                            surface="裏切り",
                            reading="うらぎり",
                            pos="名詞",
                            gloss="배신",
                            kanji="裏  속 리 · 切  끊을 절",
                            context="裏切りは許さない。",
                            context_translation="배신은 용서하지 않는다.",
                        )
                    )
                )
                orig = store.get_by_lemma("裏切り")
                assert orig is not None
                row_id = orig["id"]

                store.set_star(row_id, True)
                store.update_srs(row_id, "2027-01-31", 30, 2.5, 5, 4)
                store.delete(row_id)

                self.assertEqual(store.count(), 0)
                self.assertEqual(store.all(), [])
                self.assertEqual(store.search("裏切り"), [])
                self.assertFalse(store.has_lemma("裏切り"))
                self.assertEqual(store.get_saved_lemmas(), set())
                self.assertIsNone(store.get_by_id(row_id))
                self.assertIsNone(store.get_by_lemma("裏切り"))
                self.assertEqual(store.due_count("2026-12-31"), 0)
                self.assertEqual(store.due_cards(now="2026-12-31"), [])
                self.assertEqual(
                    store.get_study_stats("2026-12-31"),
                    {"total": 0, "due": 0, "starred": 0, "leeches": 0, "mastered": 0},
                )

                dirty = store.get_dirty_rows()
                self.assertEqual(len(dirty), 1)
                deleted_row = dirty[0]
                self.assertIsNotNone(deleted_row["deleted_at"])
                deleted_ts = deleted_row["deleted_at"]
                updated_ts = deleted_row["updated_at"]

                # 삭제된 행에 대한 수정/별표/SRS는 무시되며 부활시키지 않는다.
                store.update_word(
                    row_id,
                    reading="changed",
                    gloss="변경됨",
                    kanji="변경",
                    context="변경 예문",
                    context_translation="변경 번역",
                    jlpt="N1",
                )
                store.set_star(row_id, False)
                store.update_srs(row_id, due="2027-01-01", interval=6, ease=2.6, reps=1, lapses=0)

                after = store.get_dirty_rows()[0]
                self.assertEqual(after["deleted_at"], deleted_ts)
                self.assertEqual(after["updated_at"], updated_ts)
                self.assertEqual(after["reading"], "うらぎり")
                self.assertEqual(after["gloss"], "배신")
                self.assertEqual(after["kanji"], "裏  속 리 · 切  끊을 절")
                self.assertEqual(after["context_translation"], "배신은 용서하지 않는다.")
                self.assertEqual(after["starred"], deleted_row["starred"])
                self.assertEqual(after["srs_reps"], deleted_row["srs_reps"])
                self.assertEqual(after["srs_due"], deleted_row["srs_due"])
                self.assertEqual(store.count(), 0)
            finally:
                store.close()

    def test_resurrection_on_resave_resets_state_and_sets_reset_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "resurrect.db")
            try:
                self.assertTrue(
                    store.save(
                        Saved(
                            lemma="約束",
                            surface="約束",
                            reading="やくそく",
                            pos="名詞",
                            gloss="약속",
                            kanji="約  맺을 약 · 束  묶을 속",
                            context="古い例。",
                            context_translation="오래된 예.",
                            jlpt="N3",
                        )
                    )
                )
                row_id = store.get_by_lemma("約束")["id"]
                store.set_star(row_id, True)
                store.update_word(row_id, gloss="수정된 약속")
                store.update_srs(row_id, due="2027-01-10", interval=10, ease=2.7, reps=3, lapses=1)
                store.delete(row_id)

                self.assertTrue(
                    store.save(
                        Saved(
                            lemma="約束",
                            surface="約束した",
                            reading="やくそくする",
                            pos="動詞",
                            gloss="새 약속",
                            kanji="約  맺을 약",
                            context="새 예문",
                            context_translation="새 예문 뜻",
                            jlpt="N4",
                        )
                    )
                )

                row = store.get_by_lemma("約束")
                assert row is not None
                self.assertIsNone(row["deleted_at"])
                self.assertIsNotNone(row["reset_at"])
                self.assertTrue(row["reset_at"].endswith("Z"))
                self.assertEqual(row["reset_at"], row["updated_at"])
                self.assertEqual(row["meta_updated_at"], row["updated_at"])
                self.assertEqual(row["seen_count"], 1)
                self.assertEqual(row["starred"], 0)
                self.assertIsNone(row["starred_updated_at"])
                self.assertIsNone(row["srs_due"])
                self.assertEqual(row["srs_interval"], 0)
                self.assertEqual(row["srs_ease"], 2.5)
                self.assertEqual(row["srs_reps"], 0)
                self.assertEqual(row["srs_lapses"], 0)
                self.assertIsNone(row["srs_updated_at"])
                self.assertEqual(row["surface"], "約束した")
                self.assertEqual(row["reading"], "やくそくする")
                self.assertEqual(row["pos"], "動詞")
                self.assertEqual(row["gloss"], "새 약속")
                self.assertEqual(row["kanji"], "約  맺을 약")
                self.assertEqual(row["context"], "새 예문")
                self.assertEqual(row["context_translation"], "새 예문 뜻")
                self.assertEqual(row["jlpt"], "N4")
                self.assertEqual(row["dirty"], 1)
            finally:
                store.close()

    def test_domain_timestamps_isolated_on_resave_vs_edit_vs_star_vs_srs(self) -> None:
        timestamps = iter(
            [
                "2026-12-20T09:00:01.000Z",  # initial save
                "2026-12-20T09:00:02.000Z",  # duplicate save (unused; no-op)
                "2026-12-20T09:00:03.000Z",  # set_star
                "2026-12-20T09:00:04.000Z",  # update_srs
                "2026-12-20T09:00:05.000Z",  # update_word(reading=...)
                "2026-12-20T09:00:06.000Z",  # update_word(context=...)
            ]
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "domains.db")
            try:
                with patch("review.store._now_utc", side_effect=lambda: next(timestamps)):
                    self.assertTrue(
                        store.save(
                            Saved(
                                lemma="猫",
                                surface="猫",
                                reading="ねこ",
                                pos="名詞",
                                gloss="고양이",
                                kanji="猫  고양이 묘",
                                context="猫がいる。",
                                context_translation="고양이가 있다.",
                                jlpt="N5",
                            )
                        )
                    )
                    r0 = store.get_by_lemma("猫")
                    assert r0 is not None
                    row_id = r0["id"]
                    self.assertEqual(r0["updated_at"], "2026-12-20T09:00:01.000Z")
                    self.assertEqual(r0["meta_updated_at"], "2026-12-20T09:00:01.000Z")
                    self.assertIsNone(r0["srs_updated_at"])
                    self.assertIsNone(r0["starred_updated_at"])

                    snap = (
                        r0["lemma"],
                        r0["updated_at"],
                        r0["srs_updated_at"],
                        r0["starred_updated_at"],
                        r0["meta_updated_at"],
                        r0["reset_at"],
                    )
                    self.assertEqual(store.mark_rows_synced([snap]), 1)
                    self.assertEqual(store.get_by_lemma("猫")["dirty"], 0)

                    # 중복 활성 save()는 완전 No-op (updated_at, dirty, context 전부 불변)
                    self.assertFalse(
                        store.save(
                            Saved(
                                lemma="猫",
                                surface="猫",
                                reading="ぬこ",
                                pos="名詞",
                                gloss="다른 뜻",
                                context="黒い猫だ。",
                                context_translation="검은 고양이다.",
                                jlpt="N1",
                            )
                        )
                    )
                    r1 = store.get_by_lemma("猫")
                    assert r1 is not None
                    self.assertEqual(r1["updated_at"], "2026-12-20T09:00:01.000Z")
                    self.assertEqual(r1["dirty"], 0)
                    self.assertEqual(r1["meta_updated_at"], "2026-12-20T09:00:01.000Z")
                    self.assertEqual(r1["context"], "猫がいる。")
                    self.assertEqual(r1["context_translation"], "고양이가 있다.")
                    self.assertIsNone(r1["srs_updated_at"])
                    self.assertIsNone(r1["starred_updated_at"])

                    # set_star: starred_updated_at만 갱신
                    store.set_star(row_id, True)
                    r2 = store.get_by_lemma("猫")
                    assert r2 is not None
                    self.assertEqual(r2["updated_at"], "2026-12-20T09:00:03.000Z")
                    self.assertEqual(r2["starred_updated_at"], "2026-12-20T09:00:03.000Z")
                    self.assertEqual(r2["meta_updated_at"], "2026-12-20T09:00:01.000Z")
                    self.assertIsNone(r2["srs_updated_at"])

                    # update_srs: srs_updated_at만 갱신
                    store.update_srs(
                        row_id, due="2026-12-25", interval=1, ease=2.5, reps=1, lapses=0
                    )
                    r3 = store.get_by_lemma("猫")
                    assert r3 is not None
                    self.assertEqual(r3["updated_at"], "2026-12-20T09:00:04.000Z")
                    self.assertEqual(r3["srs_updated_at"], "2026-12-20T09:00:04.000Z")
                    self.assertEqual(r3["starred_updated_at"], "2026-12-20T09:00:03.000Z")
                    self.assertEqual(r3["meta_updated_at"], "2026-12-20T09:00:01.000Z")

                    # update_word(reading=...): meta_updated_at 갱신
                    store.update_word(row_id, reading="ぬこ")
                    r4 = store.get_by_lemma("猫")
                    assert r4 is not None
                    self.assertEqual(r4["updated_at"], "2026-12-20T09:00:05.000Z")
                    self.assertEqual(r4["meta_updated_at"], "2026-12-20T09:00:05.000Z")
                    self.assertEqual(r4["srs_updated_at"], "2026-12-20T09:00:04.000Z")
                    self.assertEqual(r4["starred_updated_at"], "2026-12-20T09:00:03.000Z")

                    # update_word(context=...): updated_at과 meta_updated_at 갱신
                    store.update_word(row_id, context="白い猫だ。", context_translation="흰 고양이다.")
                    r5 = store.get_by_lemma("猫")
                    assert r5 is not None
                    self.assertEqual(r5["updated_at"], "2026-12-20T09:00:06.000Z")
                    self.assertEqual(r5["meta_updated_at"], "2026-12-20T09:00:06.000Z")
                    self.assertEqual(r5["context"], "白い猫だ。")
                    self.assertEqual(r5["context_translation"], "흰 고양이다.")
                    self.assertEqual(r5["srs_updated_at"], "2026-12-20T09:00:04.000Z")
                    self.assertEqual(r5["starred_updated_at"], "2026-12-20T09:00:03.000Z")
            finally:
                store.close()

    def test_change_listener_fires_outside_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "listener.db")
            try:
                observed_counts: list[int] = []
                lock_acquired_in_other_thread: list[bool] = []

                def _listener() -> None:
                    observed_counts.append(store.count())
                    acquired: list[bool] = []

                    def _probe() -> None:
                        got = store._lock.acquire(blocking=False)
                        acquired.append(got)
                        if got:
                            store._lock.release()

                    t = threading.Thread(target=_probe)
                    t.start()
                    t.join(timeout=2.0)
                    lock_acquired_in_other_thread.append(bool(acquired and acquired[0]))

                store.set_change_listener(_listener)
                store.save(Saved(lemma="鳥", surface="鳥", reading="とり", gloss="새"))
                row_id = store.get_by_lemma("鳥")["id"]
                store.set_star(row_id, True)
                store.update_srs(row_id, due="2026-12-25", interval=1, ease=2.5, reps=1, lapses=0)
                store.delete(row_id)

                self.assertEqual(observed_counts, [1, 1, 1, 0])
                self.assertEqual(lock_acquired_in_other_thread, [True, True, True, True])
            finally:
                store.close()

    def test_mark_rows_synced_preserves_dirty_on_concurrent_edit(self) -> None:
        timestamps = iter(
            [
                "2026-12-20T09:00:01.000Z",
                "2026-12-20T09:00:02.000Z",
            ]
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "dirty_race.db")
            try:
                with patch("review.store._now_utc", side_effect=lambda: next(timestamps)):
                    store.save(Saved(lemma="水", surface="水", reading="みず", gloss="물"))
                    r0 = store.get_by_lemma("水")
                    assert r0 is not None
                    snapshot = (
                        r0["lemma"],
                        r0["updated_at"],
                        r0["srs_updated_at"],
                        r0["starred_updated_at"],
                        r0["meta_updated_at"],
                        r0["reset_at"],
                    )

                    store.set_star(r0["id"], True)

                    self.assertEqual(store.mark_rows_synced([snapshot]), 0)
                    self.assertEqual(store.get_by_lemma("水")["dirty"], 1)

                    r1 = store.get_by_lemma("水")
                    assert r1 is not None
                    fresh = (
                        r1["lemma"],
                        r1["updated_at"],
                        r1["srs_updated_at"],
                        r1["starred_updated_at"],
                        r1["meta_updated_at"],
                        r1["reset_at"],
                    )
                    self.assertEqual(store.mark_rows_synced([fresh]), 1)
                    self.assertEqual(store.get_by_lemma("水")["dirty"], 0)
            finally:
                store.close()

    def test_sync_meta_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "meta.db"
            store = VocabStore(db_path)
            try:
                self.assertIsNone(store.get_sync_meta("last_pulled_at"))
                store.set_sync_meta("last_pulled_at", "2026-12-20T09:10:00.123Z")
                store.set_sync_meta("last_synced_user_id", "user-123")
                self.assertEqual(
                    store.get_sync_meta("last_pulled_at"), "2026-12-20T09:10:00.123Z"
                )
                self.assertEqual(store.get_sync_meta("last_synced_user_id"), "user-123")
            finally:
                store.close()

            store2 = VocabStore(db_path)
            try:
                self.assertEqual(
                    store2.get_sync_meta("last_pulled_at"), "2026-12-20T09:10:00.123Z"
                )
                self.assertEqual(store2.get_sync_meta("last_synced_user_id"), "user-123")
                store2.set_sync_meta("last_pulled_at", None)
                self.assertIsNone(store2.get_sync_meta("last_pulled_at"))
            finally:
                store2.close()

    def test_timestamp_helpers_roundtrip(self) -> None:
        from review.store import local_iso_to_utc, utc_iso_to_local

        self.assertIsNone(local_iso_to_utc(None))
        self.assertIsNone(local_iso_to_utc(""))
        self.assertEqual(utc_iso_to_local(None), "")
        self.assertEqual(utc_iso_to_local(""), "")

        utc_val = local_iso_to_utc("2026-12-20T18:30:45")
        self.assertIsNotNone(utc_val)
        assert utc_val is not None
        self.assertTrue(utc_val.endswith("Z"))
        self.assertEqual(utc_iso_to_local(utc_val), "2026-12-20T18:30:45")
        precise = "2026-12-20T18:30:45.123456"
        self.assertEqual(utc_iso_to_local(local_iso_to_utc(precise)), precise)


class TestSupabaseMergeAndApply(unittest.TestCase):
    def test_apply_skips_blank_lemma_and_rolls_back_invalid_batch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "words.db")
            try:
                self.assertEqual(store.apply_remote_rows([{"lemma": "  "}])["inserted"], 0)
                with self.assertRaises(ValueError):
                    store.apply_remote_rows([{"lemma": "鳥"}, {"lemma": "犬", "seen_count": "invalid"}])
                self.assertEqual(store.count(), 0)
            finally:
                store.close()

    def test_merge_preserves_delete_when_active_row_has_same_timestamp(self):
        from review.store import merge_word_rows

        stamp = "2026-12-20T09:00:00.123Z"
        active = {"lemma": "約束", "updated_at": stamp, "reset_at": stamp}
        deleted = {**active, "deleted_at": stamp}
        self.assertEqual(merge_word_rows(deleted, active)["deleted_at"], stamp)
        self.assertEqual(merge_word_rows(active, deleted)["deleted_at"], stamp)

    def test_merge_preserves_lapses_only_when_srs_timestamps_are_missing(self):
        from review.store import merge_word_rows

        newer = {"lemma": "約束", "updated_at": "2026-12-20T09:00:01Z"}
        reviewed = {"lemma": "約束", "updated_at": "2026-12-20T09:00:00Z", "srs_lapses": 4}
        self.assertEqual(merge_word_rows(newer, reviewed)["srs_lapses"], 4)

    def test_apply_remote_inserts_new_and_overwrites_clean_local_with_dirty_zero(self) -> None:
        from review.store import local_iso_to_utc, utc_iso_to_local

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "apply.db")
            try:
                listener_calls: list[int] = []
                store.set_change_listener(lambda: listener_calls.append(1))

                first_utc = "2026-12-20T01:00:00+00:00"
                last_utc = "2026-12-20T02:30:00Z"
                remote_new = _base_row(
                    lemma="桜",
                    surface="桜",
                    reading="さくら",
                    pos="名詞",
                    gloss="벚꽃",
                    kanji="桜  벚나무 앵",
                    context="桜が咲く。",
                    context_translation="벚꽃이 핀다.",
                    seen_count=2,
                    first_seen=first_utc,
                    last_seen=last_utc,
                    starred=True,
                    srs_due="2026-12-28",
                    srs_interval=4,
                    srs_ease=2.6,
                    srs_reps=2,
                    srs_lapses=0,
                    jlpt="N4",
                    updated_at="2026-12-20T02:30:00.000Z",
                    srs_updated_at="2026-12-20T02:30:00.000Z",
                    starred_updated_at="2026-12-20T02:30:00.000Z",
                    meta_updated_at="2026-12-20T02:30:00.000Z",
                )
                res_insert = store.apply_remote_rows([remote_new])
                self.assertEqual(
                    res_insert,
                    {"inserted": 1, "updated": 0, "merged": 0, "unchanged": 0},
                )
                row = store.get_by_lemma("桜")
                assert row is not None
                self.assertEqual(row["dirty"], 0)
                self.assertEqual(row["starred"], 1)
                self.assertEqual(row["kanji"], "桜  벚나무 앵")
                self.assertEqual(row["context_translation"], "벚꽃이 핀다.")
                self.assertEqual(row["first_seen"], utc_iso_to_local(first_utc))
                self.assertEqual(row["last_seen"], utc_iso_to_local(last_utc))
                self.assertEqual(row["srs_due"], "2026-12-28")
                self.assertEqual(row["jlpt"], "N4")

                res_same = store.apply_remote_rows([remote_new])
                self.assertEqual(
                    res_same,
                    {"inserted": 0, "updated": 0, "merged": 0, "unchanged": 1},
                )

                remote_upd = dict(
                    remote_new,
                    reading="サクラ",
                    starred=False,
                    gloss="수동 수정된 벚꽃",
                    kanji="桜  벚나무 앵 · 音 オウ",
                    context="夜桜を見た。",
                    context_translation="밤벚꽃을 보았다.",
                    last_seen=local_iso_to_utc("2026-12-20T15:00:00"),
                    updated_at="2026-12-20T06:00:00.000Z",
                    starred_updated_at="2026-12-20T06:00:00.000Z",
                    meta_updated_at="2026-12-20T06:00:00.000Z",
                )
                res_upd = store.apply_remote_rows([remote_upd])
                self.assertEqual(
                    res_upd,
                    {"inserted": 0, "updated": 1, "merged": 0, "unchanged": 0},
                )
                row2 = store.get_by_lemma("桜")
                assert row2 is not None
                self.assertEqual(row2["dirty"], 0)
                self.assertEqual(row2["reading"], "サクラ")
                self.assertEqual(row2["starred"], 0)
                self.assertEqual(row2["gloss"], "수동 수정된 벚꽃")
                self.assertEqual(row2["kanji"], "桜  벚나무 앵 · 音 オウ")
                self.assertEqual(row2["context"], "夜桜を見た。")
                self.assertEqual(row2["context_translation"], "밤벚꽃을 보았다.")
                self.assertEqual(row2["last_seen"], "2026-12-20T15:00:00")
                self.assertEqual(listener_calls, [])
            finally:
                store.close()

    def test_merge_atomic_context_pair_never_concatenates_or_mismatches(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"

        # 1) 서로 다른 예문은 이어 붙이지 않고 meta_newer 쌍을 원자 채택한다.
        older = _base_row(
            context="古い文。", context_translation="옛 문장.", meta_updated_at=t1, updated_at=t1,
        )
        newer = _base_row(
            context="新しい文。", context_translation="새 문장.", meta_updated_at=t2, updated_at=t2,
        )
        merged = merge_word_rows(older, newer)
        self.assertEqual((merged["context"], merged["context_translation"]), ("新しい文。", "새 문장."))

        # 2) meta_newer 예문 번역이 비어 있어도 문장이 다르면 older 번역을 섞지 않는다.
        newer_no_tr = _base_row(
            context="新しい文。", context_translation="", meta_updated_at=t2, updated_at=t2,
        )
        merged_mismatch = merge_word_rows(older, newer_no_tr)
        self.assertEqual((merged_mismatch["context"], merged_mismatch["context_translation"]), ("新しい文。", ""))

        # 3) 같은 문장이면 older의 번역으로 보완한다.
        newer_same_no_tr = _base_row(
            context="古い文。", context_translation="", meta_updated_at=t2, updated_at=t2,
        )
        merged_same = merge_word_rows(older, newer_same_no_tr)
        self.assertEqual((merged_same["context"], merged_same["context_translation"]), ("古い文。", "옛 문장."))

        # 4) meta_newer 예문이 비어 있으면 older 쌍 전체로 보완한다.
        newer_empty_ctx = _base_row(
            context="", context_translation="", meta_updated_at=t2, updated_at=t2,
        )
        merged_fill = merge_word_rows(older, newer_empty_ctx)
        self.assertEqual((merged_fill["context"], merged_fill["context_translation"]), ("古い文。", "옛 문장."))

        # 5) 양쪽 예문이 모두 비어 있으면 비어 있지 않은 context_translation 유지.
        both_empty_older = _base_row(
            context="", context_translation="번역만 있음", meta_updated_at=t1, updated_at=t1,
        )
        both_empty_newer = _base_row(
            context="", context_translation="", meta_updated_at=t2, updated_at=t2,
        )
        merged_both_empty = merge_word_rows(both_empty_older, both_empty_newer)
        self.assertEqual(
            (merged_both_empty["context"], merged_both_empty["context_translation"]),
            ("", "번역만 있음"),
        )

    def test_merge_preserves_remote_srs_on_pc_update(self) -> None:
        from review.store import local_iso_to_utc, merge_word_rows, utc_iso_to_local

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"
        early_local = "2026-12-20T10:00:00"
        mid_utc = "2026-12-20T05:00:00+00:00"
        late_local = "2026-12-20T18:00:00"

        local = _base_row(
            lemma="食べる",
            surface="食べた",
            reading="たべる",
            pos="動詞",
            gloss="먹다",
            kanji="食  밥 식",
            context="L1",
            context_translation="L1 번역",
            seen_count=2,
            first_seen=early_local,
            last_seen=late_local,
            jlpt="N5",
            updated_at=t3,
            meta_updated_at=t1,
        )
        remote = _base_row(
            lemma="食べる",
            surface="食べる",
            reading="たべる",
            pos="動詞",
            gloss="먹다",
            kanji="食  밥 식",
            context="R1",
            context_translation="R1 번역",
            seen_count=1,
            first_seen=local_iso_to_utc("2026-12-20T09:00:00"),
            last_seen=mid_utc,
            srs_due="2026-12-30",
            srs_interval=10,
            srs_ease=2.65,
            srs_reps=3,
            srs_lapses=1,
            jlpt="N5",
            updated_at=t2,
            srs_updated_at=t2,
            meta_updated_at=t1,
        )

        merged = merge_word_rows(local, remote)
        self.assertEqual(merged["srs_reps"], 3)
        self.assertEqual(merged["srs_due"], "2026-12-30")
        self.assertEqual(merged["srs_interval"], 10)
        self.assertEqual(merged["srs_ease"], 2.65)
        self.assertEqual(merged["srs_lapses"], 1)
        self.assertEqual(merged["srs_updated_at"], t2)
        self.assertEqual(merged["seen_count"], 2)
        self.assertEqual((merged["context"], merged["context_translation"]), ("L1", "L1 번역"))
        self.assertEqual(merged["updated_at"], t3)
        self.assertEqual(merged["first_seen"], "2026-12-20T09:00:00")
        self.assertEqual(
            merged["last_seen"],
            max(
                [late_local, utc_iso_to_local(mid_utc)],
                key=lambda s: local_iso_to_utc(s) or "",
            ),
        )
        self.assertEqual(merged["starred"], 0)

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "merge_srs.db")
            try:
                listener_calls: list[int] = []
                store.set_change_listener(lambda: listener_calls.append(1))
                store.save(
                    Saved(
                        lemma="食べる",
                        surface="食べた",
                        reading="たべる",
                        pos="動詞",
                        gloss="먹다",
                        kanji="食  밥 식",
                        context="L1",
                        context_translation="L1 번역",
                        jlpt="N5",
                    )
                )
                store.conn.execute(
                    "UPDATE saved_words SET updated_at = ?, meta_updated_at = ? WHERE lemma = '食べる'",
                    (t3, t1),
                )
                store.conn.commit()
                listener_calls.clear()

                res = store.apply_remote_rows([remote])
                self.assertEqual(
                    res,
                    {"inserted": 0, "updated": 0, "merged": 1, "unchanged": 0},
                )
                saved = store.get_by_lemma("食べる")
                assert saved is not None
                self.assertEqual(saved["dirty"], 1)
                self.assertEqual(saved["srs_reps"], 3)
                self.assertEqual(saved["srs_due"], "2026-12-30")
                self.assertEqual(saved["srs_updated_at"], t2)
                self.assertEqual((saved["context"], saved["context_translation"]), ("L1", "L1 번역"))
                self.assertEqual(listener_calls, [])
            finally:
                store.close()

    def test_merge_preserves_remote_star_and_meta_on_pc_update(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"

        local = _base_row(
            lemma="走る", surface="走る", reading="old", pos="動詞", gloss="달리다",
            context="L1", context_translation="L1 번역", jlpt="", updated_at=t3, meta_updated_at=t1,
        )
        remote = _base_row(
            lemma="走る", surface="走る", reading="new", pos="動詞", gloss="달리다",
            kanji="走  달릴 주", context="R1", context_translation="R1 번역",
            starred=True, jlpt="N2", updated_at=t2, starred_updated_at=t2, meta_updated_at=t2,
        )

        merged = merge_word_rows(local, remote)
        self.assertEqual(merged["starred"], 1)
        self.assertEqual(merged["starred_updated_at"], t2)
        self.assertEqual(merged["reading"], "new")
        self.assertEqual(merged["kanji"], "走  달릴 주")
        self.assertEqual(merged["jlpt"], "N2")
        self.assertEqual((merged["context"], merged["context_translation"]), ("R1", "R1 번역"))
        self.assertEqual(merged["meta_updated_at"], t2)
        self.assertEqual(merged["updated_at"], t3)

    def test_merge_delete_vs_active_and_reset_at_generation_dominance(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"
        t4 = "2026-12-20T09:00:04.000Z"

        local_active = _base_row(
            lemma="裏切り", surface="裏切り", reading="うらぎり", gloss="배신",
            context="active", seen_count=2, starred=1, srs_due="2026-12-30",
            srs_interval=5, srs_reps=2, jlpt="N2", updated_at=t1, srs_updated_at=t1,
            starred_updated_at=t1, meta_updated_at=t1,
        )
        remote_deleted = dict(local_active, deleted_at=t2, updated_at=t2)
        m_del = merge_word_rows(local_active, remote_deleted)
        self.assertEqual(m_del["deleted_at"], t2)
        self.assertEqual(m_del["updated_at"], t2)

        local_resurrected = _base_row(
            lemma="約束", gloss="새 약속", context="fresh", context_translation="새 번역",
            jlpt="", updated_at=t3, meta_updated_at=t3, reset_at=t3,
        )
        remote_stale = _base_row(
            lemma="約束", gloss="옛 약속", context="stale", context_translation="옛 번역",
            seen_count=7, starred=True, srs_due="2027-01-20", srs_interval=20, srs_ease=2.8,
            srs_reps=5, srs_lapses=1, jlpt="N3", updated_at=t2, srs_updated_at=t2,
            starred_updated_at=t2, meta_updated_at=t2, reset_at=None,
        )
        m_gen = merge_word_rows(local_resurrected, remote_stale)
        self.assertIsNone(m_gen["deleted_at"])
        self.assertEqual(m_gen["reset_at"], t3)
        self.assertEqual(m_gen["updated_at"], t3)
        self.assertEqual(m_gen["seen_count"], 1)
        self.assertEqual(m_gen["srs_reps"], 0)
        self.assertIsNone(m_gen["srs_due"])
        self.assertIsNone(m_gen["srs_updated_at"])
        self.assertEqual(m_gen["starred"], 0)
        self.assertEqual((m_gen["context"], m_gen["context_translation"]), ("fresh", "새 번역"))
        self.assertEqual(m_gen["gloss"], "새 약속")
        self.assertEqual(m_gen["jlpt"], "")

        remote_post_reset = dict(
            local_resurrected,
            srs_reps=1,
            srs_due="2026-12-25",
            srs_updated_at=t4,
            updated_at=t4,
            reset_at=t3,
        )
        m_post = merge_word_rows(local_resurrected, remote_post_reset)
        self.assertEqual(m_post["srs_reps"], 1)
        self.assertEqual(m_post["srs_due"], "2026-12-25")
        self.assertEqual(m_post["reset_at"], t3)
        self.assertEqual(m_post["updated_at"], t4)

    def test_merge_fills_empty_meta_fields_from_older_side(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"

        local_newer_empty = _base_row(
            lemma="食べる", surface="食べる", reading="", pos="動詞", gloss="", kanji="",
            jlpt="N5", updated_at=t2, meta_updated_at=t2,
        )
        remote_older_filled = dict(
            local_newer_empty,
            reading="たべる",
            gloss="먹다",
            kanji="食  밥 식",
            jlpt="N4",
            updated_at=t1,
            meta_updated_at=t1,
        )

        merged = merge_word_rows(local_newer_empty, remote_older_filled)
        self.assertEqual(merged["reading"], "たべる")
        self.assertEqual(merged["gloss"], "먹다")
        self.assertEqual(merged["kanji"], "食  밥 식")
        self.assertEqual(merged["jlpt"], "N5")
        self.assertEqual(merged["meta_updated_at"], t2)

    def test_merge_meta_updated_at_none_loses_to_explicit_meta_timestamp(self) -> None:
        from review.store import merge_word_rows

        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"

        local_no_meta_ts = _base_row(
            lemma="飲む", surface="飲む", reading="stale_reading", pos="動詞",
            gloss="old gloss", kanji="", context="L1", context_translation="L1 번역",
            jlpt="N5", updated_at=t3, meta_updated_at=None,
        )
        remote_with_meta_ts = dict(
            local_no_meta_ts,
            reading="のむ",
            gloss="마시다",
            kanji="飲  마실 음",
            context="R1",
            context_translation="R1 번역",
            jlpt="N4",
            updated_at=t2,
            meta_updated_at=t2,
        )

        merged = merge_word_rows(local_no_meta_ts, remote_with_meta_ts)
        self.assertEqual(merged["reading"], "のむ")
        self.assertEqual(merged["gloss"], "마시다")
        self.assertEqual(merged["kanji"], "飲  마실 음")
        self.assertEqual((merged["context"], merged["context_translation"]), ("R1", "R1 번역"))
        self.assertEqual(merged["jlpt"], "N4")
        self.assertEqual(merged["meta_updated_at"], t2)
        self.assertEqual(merged["updated_at"], t3)

        remote_also_none = dict(remote_with_meta_ts, meta_updated_at=None, updated_at=t2)
        merged_both_none = merge_word_rows(local_no_meta_ts, remote_also_none)
        self.assertEqual(merged_both_none["reading"], "stale_reading")
        self.assertIsNone(merged_both_none["meta_updated_at"])

    def test_merge_reset_at_strictly_newer_generation_dominates_even_when_other_updated_at_newer(
        self,
    ) -> None:
        from review.store import merge_word_rows

        t3 = "2026-12-20T09:00:03.000Z"
        t4 = "2026-12-20T09:00:04.000Z"

        local_resurrected = _base_row(
            lemma="約束", gloss="새 약속", context="fresh", context_translation="새 번역",
            jlpt="", updated_at=t3, meta_updated_at=t3, reset_at=t3,
        )
        remote_older_gen_newer_upd = _base_row(
            lemma="約束", gloss="옛 약속", context="stale", context_translation="옛 번역",
            seen_count=7, starred=1, srs_due="2027-01-20", srs_interval=20, srs_ease=2.8,
            srs_reps=5, srs_lapses=1, jlpt="N3", updated_at=t4, srs_updated_at=t4,
            starred_updated_at=t4, meta_updated_at=t4, reset_at=None,
        )

        merged = merge_word_rows(local_resurrected, remote_older_gen_newer_upd)
        self.assertEqual(merged["reset_at"], t3)
        self.assertEqual(merged["updated_at"], t3)
        self.assertEqual((merged["context"], merged["context_translation"]), ("fresh", "새 번역"))
        self.assertEqual(merged["srs_reps"], 0)
        self.assertIsNone(merged["srs_due"])
        self.assertEqual(merged["starred"], 0)
        self.assertEqual(merged["seen_count"], 1)
        self.assertEqual(merged["gloss"], "새 약속")
        self.assertEqual(merged["jlpt"], "")


if __name__ == "__main__":
    unittest.main()
