"""SQLite 마이그레이션, Soft Delete, 도메인 타임스탬프 및 동기화 훅 단위 테스트."""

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
                (lemma, surface, reading, explanation, first_seen, last_seen,
                 starred, srs_due, srs_reps, srs_lapses, manual_edited)
            VALUES ('猫', '猫', 'ねこ', '고양이', '2026-12-01T10:00:00', '2026-12-02T11:00:00',
                    0, NULL, 0, 0, 0)
            """
        )
        conn.execute(
            """
            INSERT INTO saved_words
                (lemma, surface, reading, explanation, first_seen, last_seen,
                 starred, srs_due, srs_interval, srs_reps, srs_lapses, manual_edited)
            VALUES ('犬', '犬', 'いぬ', '개', '2026-12-01T12:00:00', '2026-12-03T13:00:00',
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
            "INSERT INTO saved_words (lemma, surface, explanation, first_seen, last_seen, manual_edited) "
            "VALUES ('約束', '約束', '수동 메모', '2026-12-01T10:00:00', '2026-12-01T10:00:00', 0)"
        )
        conn.execute(f"PRAGMA user_version = {user_version}")
        conn.commit()
    finally:
        conn.close()


class TestSupabaseStoreV3(unittest.TestCase):
    def test_v2_to_v3_migration_backfills_timestamps_dirty_and_preserves_manual_edited(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            v2_path = Path(tmpdir) / "v2.db"
            _create_v2_db(v2_path)
            store = VocabStore(v2_path)
            try:
                version = store.conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(version, 4)

                tables = {
                    r["name"]
                    for r in store.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("sync_meta", tables)

                unreviewed = store.get_by_lemma("猫")
                self.assertIsNotNone(unreviewed)
                assert unreviewed is not None
                self.assertEqual(unreviewed["updated_at"], local_iso_to_utc("2026-12-02T11:00:00"))
                self.assertEqual(unreviewed["meta_updated_at"], unreviewed["updated_at"])
                self.assertEqual(unreviewed["dirty"], 1)
                self.assertIsNone(unreviewed["deleted_at"])
                self.assertIsNone(unreviewed["reset_at"])
                self.assertIsNone(unreviewed["srs_updated_at"])
                self.assertIsNone(unreviewed["starred_updated_at"])
                self.assertEqual(unreviewed["manual_edited"], 0)

                reviewed = store.get_by_lemma("犬")
                self.assertIsNotNone(reviewed)
                assert reviewed is not None
                self.assertTrue(reviewed["updated_at"].endswith("Z"))
                self.assertEqual(reviewed["meta_updated_at"], reviewed["updated_at"])
                self.assertEqual(reviewed["srs_updated_at"], reviewed["updated_at"])
                self.assertEqual(reviewed["starred_updated_at"], reviewed["updated_at"])
                self.assertEqual(reviewed["dirty"], 1)
                self.assertIsNone(reviewed["deleted_at"])
                self.assertIsNone(reviewed["reset_at"])
                self.assertEqual(reviewed["manual_edited"], 1)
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

            # v0는 기존 설명을 보호하고, v1은 기존 편집 플래그를 보존한다.
            for legacy_ver in (0, 1):
                legacy_path = Path(tmpdir) / f"legacy_v{legacy_ver}.db"
                _create_legacy_v1_db(legacy_path, legacy_ver)
                legacy_store = VocabStore(legacy_path)
                try:
                    ver = legacy_store.conn.execute("PRAGMA user_version").fetchone()[0]
                    self.assertEqual(ver, 4)
                    row = legacy_store.get_by_lemma("約束")
                    self.assertIsNotNone(row)
                    assert row is not None
                    self.assertEqual(row["manual_edited"], 1 if legacy_ver == 0 else 0)
                    self.assertTrue(row["updated_at"].endswith("Z"))
                    self.assertEqual(row["meta_updated_at"], row["updated_at"])
                    self.assertEqual(row["dirty"], 1)
                    self.assertIsNone(row["deleted_at"])
                    self.assertIsNone(row["reset_at"])
                finally:
                    legacy_store.close()

    def test_v3_upgrade_preserves_manual_explanation_and_pending_changes(self) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "v3.db"
            store = VocabStore(path)
            try:
                store.save(Saved(lemma="鳥", surface="鳥"))
                row_id = store.get_by_lemma("鳥")["id"]
                store.update_word(row_id, explanation="수동 설명")
                store.set_star(row_id, True)
                store.conn.execute("ALTER TABLE saved_words DROP COLUMN refine_policy_updated_at")
                store.conn.execute("PRAGMA user_version = 3")
                store.conn.commit()
                expected = dict(store.get_by_lemma("鳥"), refine_policy_updated_at=None)
            finally:
                store.close()
            for _ in range(2):
                reopened = VocabStore(path)
                try:
                    version = reopened.conn.execute("PRAGMA user_version").fetchone()[0]
                    self.assertEqual(version, 4)
                    self.assertEqual(dict(reopened.get_by_lemma("鳥")), expected)
                    self.assertEqual(len(reopened.get_dirty_rows()), 1)
                finally:
                    reopened.close()
            app.processEvents()

    def test_soft_delete_hides_from_all_active_queries_and_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "soft_delete.db")
            try:
                store.save(
                    Saved(
                        lemma="裏切り",
                        surface="裏切り",
                        reading="うらぎり",
                        pos="名詞",
                        gloss="betrayal",
                        explanation="배신",
                        context="裏切りは許さない。",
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
                self.assertEqual(store.get_unrefined_words(), [])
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

                # 삭제된 행에 대한 수정/별표/SRS/정제는 무시되며 부활시키지 않는다.
                store.update_word(row_id, reading="changed", explanation="변경됨", jlpt="N1")
                store.set_star(row_id, False)
                store.update_srs(row_id, due="2027-01-01", interval=6, ease=2.6, reps=1, lapses=0)
                store.update_refined(row_id, jlpt="N1", explanation="[핵심] 변경")
                self.assertFalse(
                    store.update_refined_by_lemma("裏切り", jlpt="N1", explanation="[핵심] 변경")
                )
                self.assertFalse(
                    store.update_refined_if_unchanged(orig, jlpt="N1", explanation="[핵심] 변경")
                )

                after = store.get_dirty_rows()[0]
                self.assertEqual(after["deleted_at"], deleted_ts)
                self.assertEqual(after["updated_at"], updated_ts)
                self.assertEqual(after["reading"], "うらぎり")
                self.assertEqual(after["explanation"], "배신")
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
                store.save(
                    Saved(
                        lemma="約束",
                        surface="約束",
                        reading="やくそく",
                        pos="名詞",
                        gloss="promise",
                        explanation="초기 뜻",
                        context="古い例。",
                        jlpt="N3",
                    )
                )
                row_id = store.get_by_lemma("約束")["id"]
                store.set_star(row_id, True)
                store.update_word(row_id, explanation="수동 메모")
                store.update_srs(row_id, due="2027-01-10", interval=10, ease=2.7, reps=3, lapses=1)
                store.delete(row_id)

                store.save(
                    Saved(
                        lemma="約束",
                        surface="約束した",
                        reading="やくそくした",
                        pos="動詞",
                        gloss="new promise",
                        explanation="새 뜻",
                        context="새 예문",
                        jlpt="",
                    )
                )

                row = store.get_by_lemma("約束")
                self.assertIsNotNone(row)
                assert row is not None
                self.assertIsNone(row["deleted_at"])
                self.assertIsNotNone(row["reset_at"])
                self.assertTrue(row["reset_at"].endswith("Z"))
                self.assertEqual(row["reset_at"], row["updated_at"])
                self.assertEqual(row["meta_updated_at"], row["updated_at"])
                self.assertEqual(row["seen_count"], 1)
                self.assertEqual(row["starred"], 0)
                self.assertIsNone(row["starred_updated_at"])
                self.assertEqual(row["manual_edited"], 0)
                self.assertIsNone(row["srs_due"])
                self.assertEqual(row["srs_interval"], 0)
                self.assertEqual(row["srs_ease"], 2.5)
                self.assertEqual(row["srs_reps"], 0)
                self.assertEqual(row["srs_lapses"], 0)
                self.assertIsNone(row["srs_updated_at"])
                self.assertEqual(row["surface"], "約束した")
                self.assertEqual(row["reading"], "やくそくした")
                self.assertEqual(row["pos"], "動詞")
                self.assertEqual(row["gloss"], "new promise")
                self.assertEqual(row["explanation"], "새 뜻")
                self.assertEqual(row["context"], "새 예문")
                self.assertEqual(row["jlpt"], "")
                self.assertEqual(row["dirty"], 1)
            finally:
                store.close()

    def test_domain_timestamps_isolated_on_resave_vs_edit_vs_star_vs_srs(self) -> None:
        timestamps = iter(
            [
                "2026-12-20T09:00:01.000Z",  # initial save
                "2026-12-20T09:00:02.000Z",  # context-only resave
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
                    store.save(
                        Saved(
                            lemma="猫",
                            surface="猫",
                            reading="ねこ",
                            pos="名詞",
                            gloss="cat",
                            explanation="고양이",
                            context="猫がいる。",
                            jlpt="N5",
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

                    # 새 예문만 추가한 재저장: updated_at/dirty만 갱신, 도메인 타임스탬프 유지
                    store.save(
                        Saved(
                            lemma="猫",
                            surface="猫",
                            reading="ねこ",
                            pos="名詞",
                            gloss="cat",
                            explanation="고양이",
                            context="黒い猫だ。",
                            jlpt="N5",
                        )
                    )
                    r1 = store.get_by_lemma("猫")
                    assert r1 is not None
                    self.assertEqual(r1["updated_at"], "2026-12-20T09:00:02.000Z")
                    self.assertEqual(r1["dirty"], 1)
                    self.assertEqual(r1["meta_updated_at"], "2026-12-20T09:00:01.000Z")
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

                    # update_word(reading=...): meta_updated_at만 갱신
                    store.update_word(row_id, reading="ぬこ")
                    r4 = store.get_by_lemma("猫")
                    assert r4 is not None
                    self.assertEqual(r4["updated_at"], "2026-12-20T09:00:05.000Z")
                    self.assertEqual(r4["meta_updated_at"], "2026-12-20T09:00:05.000Z")
                    self.assertEqual(r4["srs_updated_at"], "2026-12-20T09:00:04.000Z")
                    self.assertEqual(r4["starred_updated_at"], "2026-12-20T09:00:03.000Z")

                    # update_word(context=...): updated_at만 갱신, meta_updated_at 유지
                    store.update_word(row_id, context="白い猫だ。")
                    r5 = store.get_by_lemma("猫")
                    assert r5 is not None
                    self.assertEqual(r5["updated_at"], "2026-12-20T09:00:06.000Z")
                    self.assertEqual(r5["meta_updated_at"], "2026-12-20T09:00:05.000Z")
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
                    # 동일 스레드에서 공개 조회 호출 가능해야 함
                    observed_counts.append(store.count())
                    # 다른 스레드에서 _lock 비블로킹 획득 성공해야 락 밖 호출임이 보장됨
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
                store.save(Saved(lemma="鳥", surface="鳥", reading="とり", explanation="새"))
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
                    store.save(Saved(lemma="水", surface="水", reading="みず", explanation="물"))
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

                    # 푸시 전송 도중 발생한 로컬 편집을 시뮬레이션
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
    def test_save_updates_meta_timestamp_when_filling_missing_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "words.db")
            try:
                stamps = ["2026-12-20T09:00:00Z", "2026-12-20T09:00:01Z"]
                with patch("review.store._now_utc", side_effect=stamps):
                    store.save(Saved(lemma="鳥", surface="鳥"))
                    store.save(Saved(lemma="鳥", surface="鳥", reading="とり"))
                row = store.get_by_lemma("鳥")
                self.assertEqual((row["reading"], row["meta_updated_at"]), ("とり", stamps[1]))
            finally:
                store.close()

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
                remote_new = {
                    "lemma": "桜",
                    "surface": "桜",
                    "reading": "さくら",
                    "pos": "名詞",
                    "gloss": "cherry blossom",
                    "explanation": "벚꽃",
                    "context": "桜が咲く。",
                    "seen_count": 2,
                    "first_seen": first_utc,
                    "last_seen": last_utc,
                    "starred": True,
                    "srs_due": "2026-12-28",
                    "srs_interval": 4,
                    "srs_ease": 2.6,
                    "srs_reps": 2,
                    "srs_lapses": 0,
                    "jlpt": "N4",
                    "manual_edited": False,
                    "updated_at": "2026-12-20T02:30:00.000Z",
                    "srs_updated_at": "2026-12-20T02:30:00.000Z",
                    "starred_updated_at": "2026-12-20T02:30:00.000Z",
                    "meta_updated_at": "2026-12-20T02:30:00.000Z",
                    "deleted_at": None,
                    "reset_at": None,
                }
                res_insert = store.apply_remote_rows([remote_new])
                self.assertEqual(
                    res_insert,
                    {"inserted": 1, "updated": 0, "merged": 0, "unchanged": 0},
                )
                row = store.get_by_lemma("桜")
                self.assertIsNotNone(row)
                assert row is not None
                self.assertEqual(row["dirty"], 0)
                self.assertEqual(row["starred"], 1)
                self.assertEqual(row["manual_edited"], 0)
                self.assertEqual(row["first_seen"], utc_iso_to_local(first_utc))
                self.assertEqual(row["last_seen"], utc_iso_to_local(last_utc))
                self.assertEqual(row["srs_due"], "2026-12-28")
                self.assertEqual(row["jlpt"], "N4")

                # 동일 원격 행 재적용 → unchanged, DB 쓰기 없음
                res_same = store.apply_remote_rows([remote_new])
                self.assertEqual(
                    res_same,
                    {"inserted": 0, "updated": 0, "merged": 0, "unchanged": 1},
                )

                # clean local(dirty=0) 행은 원격 값으로 덮어쓰고 dirty=0 유지
                remote_upd = dict(remote_new)
                remote_upd["reading"] = "サクラ"
                remote_upd["starred"] = False
                remote_upd["manual_edited"] = True
                remote_upd["explanation"] = "수동 수정된 벚꽃"
                remote_upd["last_seen"] = local_iso_to_utc("2026-12-20T15:00:00")
                remote_upd["updated_at"] = "2026-12-20T06:00:00.000Z"
                remote_upd["starred_updated_at"] = "2026-12-20T06:00:00.000Z"
                remote_upd["meta_updated_at"] = "2026-12-20T06:00:00.000Z"

                res_upd = store.apply_remote_rows([remote_upd])
                self.assertEqual(
                    res_upd,
                    {"inserted": 0, "updated": 1, "merged": 0, "unchanged": 0},
                )
                row2 = store.get_by_lemma("桜")
                self.assertIsNotNone(row2)
                assert row2 is not None
                self.assertEqual(row2["dirty"], 0)
                self.assertEqual(row2["reading"], "サクラ")
                self.assertEqual(row2["starred"], 0)
                self.assertEqual(row2["manual_edited"], 1)
                self.assertEqual(row2["explanation"], "수동 수정된 벚꽃")
                self.assertEqual(row2["last_seen"], "2026-12-20T15:00:00")

                # pull 반영은 변경 리스너(디바운스 push 트리거)를 호출하지 않아야 한다.
                self.assertEqual(listener_calls, [])
            finally:
                store.close()

    def test_merge_preserves_remote_srs_on_pc_resave(self) -> None:
        from review.store import local_iso_to_utc, merge_word_rows, utc_iso_to_local

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"
        early_local = "2026-12-20T10:00:00"
        mid_utc = "2026-12-20T05:00:00+00:00"
        late_local = "2026-12-20T18:00:00"

        local = {
            "lemma": "食べる",
            "surface": "食べた",
            "reading": "たべる",
            "pos": "動詞",
            "gloss": "eat",
            "explanation": "먹다",
            "context": "L1\nL2",
            "seen_count": 2,
            "first_seen": early_local,
            "last_seen": late_local,
            "starred": 0,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "N5",
            "manual_edited": 0,
            "updated_at": t3,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": t1,
            "deleted_at": None,
            "reset_at": None,
        }
        remote = {
            "lemma": "食べる",
            "surface": "食べる",
            "reading": "たべる",
            "pos": "動詞",
            "gloss": "eat",
            "explanation": "먹다",
            "context": "L1\nR2",
            "seen_count": 1,
            "first_seen": local_iso_to_utc("2026-12-20T09:00:00"),
            "last_seen": mid_utc,
            "starred": False,
            "srs_due": "2026-12-30",
            "srs_interval": 10,
            "srs_ease": 2.65,
            "srs_reps": 3,
            "srs_lapses": 1,
            "jlpt": "N5",
            "manual_edited": False,
            "updated_at": t2,
            "srs_updated_at": t2,
            "starred_updated_at": None,
            "meta_updated_at": t1,
            "deleted_at": None,
            "reset_at": None,
        }

        merged = merge_word_rows(local, remote)
        self.assertEqual(merged["srs_reps"], 3)
        self.assertEqual(merged["srs_due"], "2026-12-30")
        self.assertEqual(merged["srs_interval"], 10)
        self.assertEqual(merged["srs_ease"], 2.65)
        self.assertEqual(merged["srs_lapses"], 1)
        self.assertEqual(merged["srs_updated_at"], t2)
        self.assertEqual(merged["seen_count"], 2)
        self.assertEqual(merged["context"], "L1\nL2\nR2")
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
        self.assertEqual(merged["manual_edited"], 0)

        # apply_remote_rows에서도 dirty=1을 유지하며 병합되어야 한다.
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
                        gloss="eat",
                        explanation="먹다",
                        context="L1",
                        jlpt="N5",
                    )
                )
                store.save(
                    Saved(
                        lemma="食べる",
                        surface="食べた",
                        reading="たべる",
                        pos="動詞",
                        gloss="eat",
                        explanation="먹다",
                        context="L2",
                        jlpt="N5",
                    )
                )
                store.conn.execute(
                    "UPDATE saved_words SET updated_at = ?, meta_updated_at = ? "
                    "WHERE lemma = '食べる'",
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
                self.assertEqual(saved["seen_count"], 2)
                self.assertEqual(saved["context"].splitlines(), ["L1", "L2", "R2"])
                self.assertEqual(listener_calls, [])
            finally:
                store.close()

    def test_merge_preserves_remote_star_and_meta_on_pc_resave(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"

        local = {
            "lemma": "走る",
            "surface": "走る",
            "reading": "old",
            "pos": "動詞",
            "gloss": "run",
            "explanation": "달리다",
            "context": "L1",
            "seen_count": 2,
            "first_seen": "2026-12-20T12:00:00",
            "last_seen": "2026-12-20T13:00:00",
            "starred": 0,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "",
            "manual_edited": 0,
            "updated_at": t3,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": t1,
            "deleted_at": None,
            "reset_at": None,
        }
        remote = {
            "lemma": "走る",
            "surface": "走る",
            "reading": "new",
            "pos": "動詞",
            "gloss": "run",
            "explanation": "달리다",
            "context": "R1",
            "seen_count": 1,
            "first_seen": "2026-12-20T03:00:00+00:00",
            "last_seen": "2026-12-20T03:30:00+00:00",
            "starred": True,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "N2",
            "manual_edited": False,
            "updated_at": t2,
            "srs_updated_at": None,
            "starred_updated_at": t2,
            "meta_updated_at": t2,
            "deleted_at": None,
            "reset_at": None,
        }

        merged = merge_word_rows(local, remote)
        self.assertEqual(merged["starred"], 1)
        self.assertEqual(merged["starred_updated_at"], t2)
        self.assertEqual(merged["reading"], "new")
        self.assertEqual(merged["jlpt"], "N2")
        self.assertEqual(merged["meta_updated_at"], t2)
        self.assertEqual(merged["updated_at"], t3)

    def test_merge_manual_edited_and_structured_explanation_protection(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"

        base = {
            "lemma": "約束",
            "surface": "約束",
            "reading": "やくそく",
            "pos": "名詞",
            "gloss": "promise",
            "explanation": "",
            "context": "",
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
            "manual_edited": 0,
            "updated_at": t1,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": t1,
            "deleted_at": None,
            "reset_at": None,
        }

        # (a) 한쪽만 manual_edited=1이면 meta_updated_at과 무관하게 보존
        local_manual = dict(
            base, manual_edited=1, explanation="수동 메모", meta_updated_at=t1, updated_at=t1
        )
        remote_ai = dict(
            base,
            manual_edited=0,
            explanation="[핵심] AI 설명",
            meta_updated_at=t2,
            updated_at=t2,
        )
        m_a1 = merge_word_rows(local_manual, remote_ai)
        self.assertEqual(m_a1["manual_edited"], 1)
        self.assertEqual(m_a1["explanation"], "수동 메모")

        m_a2 = merge_word_rows(remote_ai, local_manual)
        self.assertEqual(m_a2["manual_edited"], 1)
        self.assertEqual(m_a2["explanation"], "수동 메모")

        # (b) 양쪽 모두 manual_edited=1이면 최신 meta_updated_at 채택 (의도적 빈 설명 유지)
        local_manual_old = dict(
            base, manual_edited=1, explanation="예전 수동", meta_updated_at=t1, updated_at=t1
        )
        remote_manual_new_empty = dict(
            base, manual_edited=1, explanation="", meta_updated_at=t2, updated_at=t2
        )
        m_b = merge_word_rows(local_manual_old, remote_manual_new_empty)
        self.assertEqual(m_b["manual_edited"], 1)
        self.assertEqual(m_b["explanation"], "")

        # (c) 양쪽 모두 manual_edited=0이면 구조화 설명 우선
        local_unstruct_new = dict(
            base, manual_edited=0, explanation="비구조화", meta_updated_at=t2, updated_at=t2
        )
        remote_struct_old = dict(
            base,
            manual_edited=0,
            explanation="[문맥] 구조화 설명",
            meta_updated_at=t1,
            updated_at=t1,
        )
        m_c1 = merge_word_rows(local_unstruct_new, remote_struct_old)
        self.assertEqual(m_c1["manual_edited"], 0)
        self.assertEqual(m_c1["explanation"], "[문맥] 구조화 설명")

        # 둘 다 구조화이면 최신 meta_updated_at 채택
        local_struct_old = dict(
            base,
            manual_edited=0,
            explanation="[핵심] 옛날",
            meta_updated_at=t1,
            updated_at=t1,
        )
        remote_struct_new = dict(
            base,
            manual_edited=0,
            explanation="[한자] 최신",
            meta_updated_at=t2,
            updated_at=t2,
        )
        m_c2 = merge_word_rows(local_struct_old, remote_struct_new)
        self.assertEqual(m_c2["manual_edited"], 0)
        self.assertEqual(m_c2["explanation"], "[한자] 최신")

    def test_merge_uses_latest_user_choice_instead_of_latest_ai_or_metadata_write(self) -> None:
        from review.store import merge_word_rows

        stamps = [f"2026-12-20T09:00:0{second}Z" for second in range(1, 5)]
        manual = {
            "lemma": "鳥", "explanation": "", "manual_edited": 1,
            "meta_updated_at": stamps[3], "updated_at": stamps[3],
        }
        allowed = {
            "lemma": "鳥", "explanation": "수동 설명", "manual_edited": 0,
            "refine_policy_updated_at": stamps[1], "meta_updated_at": stamps[1],
            "updated_at": stamps[1],
        }
        refined = dict(allowed, explanation="[핵심] AI 정제", meta_updated_at=stamps[3])
        ordinary_ai = dict(refined, refine_policy_updated_at=None)
        for protected, automatic, expected in (
            (manual, allowed, allowed),
            (dict(manual, refine_policy_updated_at=stamps[0]), allowed, allowed),
            (dict(manual, refine_policy_updated_at=stamps[1]), refined, manual),
            (dict(manual, refine_policy_updated_at=stamps[2]), refined, manual),
            (manual, ordinary_ai, manual),
            (dict(manual, refine_policy_updated_at=stamps[0]), ordinary_ai, manual),
        ):
            for local, remote in ((protected, automatic), (automatic, protected)):
                with self.subTest(protected=protected, automatic=automatic):
                    merged = merge_word_rows(local, remote)
                    self.assertEqual(merged["manual_edited"], expected["manual_edited"])
                    self.assertEqual(merged["explanation"], expected["explanation"])
                    winning_row = protected if expected["manual_edited"] else automatic
                    self.assertEqual(merged["refine_policy_updated_at"], winning_row.get("refine_policy_updated_at"))

    def test_merge_delete_vs_active_and_reset_at_generation_dominance(self) -> None:
        from review.store import merge_word_rows

        t1 = "2026-12-20T09:00:01.000Z"
        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"
        t4 = "2026-12-20T09:00:04.000Z"

        # (a) 더 최신 원격 soft-delete가 로컬 활성 dirty 행을 삭제한다.
        local_active = {
            "lemma": "裏切り",
            "surface": "裏切り",
            "reading": "うらぎり",
            "pos": "名詞",
            "gloss": "betrayal",
            "explanation": "배신",
            "context": "active",
            "seen_count": 2,
            "first_seen": "2026-12-20T10:00:00",
            "last_seen": "2026-12-20T11:00:00",
            "starred": 1,
            "srs_due": "2026-12-30",
            "srs_interval": 5,
            "srs_ease": 2.5,
            "srs_reps": 2,
            "srs_lapses": 0,
            "jlpt": "N2",
            "manual_edited": 1,
            "updated_at": t1,
            "srs_updated_at": t1,
            "starred_updated_at": t1,
            "meta_updated_at": t1,
            "deleted_at": None,
            "reset_at": None,
        }
        remote_deleted = dict(local_active, deleted_at=t2, updated_at=t2)
        m_del = merge_word_rows(local_active, remote_deleted)
        self.assertEqual(m_del["deleted_at"], t2)
        self.assertEqual(m_del["updated_at"], t2)

        # (b) 로컬 오프라인 삭제→재저장(reset_at=T3)이 이전 세대 원격 활성 행(updated_at=T2)을 지배한다.
        local_resurrected = {
            "lemma": "約束",
            "surface": "約束",
            "reading": "やくそく",
            "pos": "名詞",
            "gloss": "new promise",
            "explanation": "새 뜻",
            "context": "fresh",
            "seen_count": 1,
            "first_seen": "2026-12-20T12:00:00",
            "last_seen": "2026-12-20T12:00:00",
            "starred": 0,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "",
            "manual_edited": 0,
            "updated_at": t3,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": t3,
            "deleted_at": None,
            "reset_at": t3,
        }
        remote_stale = {
            "lemma": "約束",
            "surface": "約束",
            "reading": "やくそく",
            "pos": "名詞",
            "gloss": "old promise",
            "explanation": "옛 수동 메모",
            "context": "stale",
            "seen_count": 7,
            "first_seen": "2026-12-01T00:00:00+00:00",
            "last_seen": "2026-12-19T00:00:00+00:00",
            "starred": True,
            "srs_due": "2027-01-20",
            "srs_interval": 20,
            "srs_ease": 2.8,
            "srs_reps": 5,
            "srs_lapses": 1,
            "jlpt": "N3",
            "manual_edited": True,
            "updated_at": t2,
            "srs_updated_at": t2,
            "starred_updated_at": t2,
            "meta_updated_at": t2,
            "deleted_at": None,
            "reset_at": None,
        }
        m_gen = merge_word_rows(local_resurrected, remote_stale)
        self.assertIsNone(m_gen["deleted_at"])
        self.assertEqual(m_gen["reset_at"], t3)
        self.assertEqual(m_gen["updated_at"], t3)
        self.assertEqual(m_gen["seen_count"], 1)
        self.assertEqual(m_gen["srs_reps"], 0)
        self.assertIsNone(m_gen["srs_due"])
        self.assertIsNone(m_gen["srs_updated_at"])
        self.assertEqual(m_gen["starred"], 0)
        self.assertEqual(m_gen["manual_edited"], 0)
        self.assertEqual(m_gen["context"], "fresh")
        self.assertEqual(m_gen["explanation"], "새 뜻")
        self.assertEqual(m_gen["jlpt"], "")

        # (c) 원격 부활 이후 후속 수정(updated_at=T4 > reset_at=T3)이면 필드별 병합 수행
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

        local_newer_empty = {
            "lemma": "食べる",
            "surface": "食べる",
            "reading": "",
            "pos": "動詞",
            "gloss": "",
            "explanation": "먹다",
            "context": "",
            "seen_count": 1,
            "first_seen": "2026-12-20T10:00:00",
            "last_seen": "2026-12-20T10:00:00",
            "starred": 0,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "N5",
            "manual_edited": 0,
            "updated_at": t2,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": t2,
            "deleted_at": None,
            "reset_at": None,
        }
        remote_older_filled = dict(
            local_newer_empty,
            reading="たべる",
            gloss="eat",
            jlpt="N4",
            updated_at=t1,
            meta_updated_at=t1,
        )

        merged = merge_word_rows(local_newer_empty, remote_older_filled)
        self.assertEqual(merged["reading"], "たべる")
        self.assertEqual(merged["gloss"], "eat")
        self.assertEqual(merged["jlpt"], "N5")
        self.assertEqual(merged["meta_updated_at"], t2)

    def test_merge_meta_updated_at_none_loses_to_explicit_meta_timestamp(self) -> None:
        from review.store import merge_word_rows

        t2 = "2026-12-20T09:00:02.000Z"
        t3 = "2026-12-20T09:00:03.000Z"

        local_no_meta_ts = {
            "lemma": "飲む",
            "surface": "飲む",
            "reading": "stale_reading",
            "pos": "動詞",
            "gloss": "old gloss",
            "explanation": "비구조화 옛 설명",
            "context": "L1",
            "seen_count": 2,
            "first_seen": "2026-12-20T10:00:00",
            "last_seen": "2026-12-20T12:00:00",
            "starred": 0,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "N5",
            "manual_edited": 0,
            "updated_at": t3,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": None,
            "deleted_at": None,
            "reset_at": None,
        }
        remote_with_meta_ts = dict(
            local_no_meta_ts,
            reading="のむ",
            gloss="drink",
            explanation="새 설명",
            jlpt="N4",
            updated_at=t2,
            meta_updated_at=t2,
        )

        merged = merge_word_rows(local_no_meta_ts, remote_with_meta_ts)
        self.assertEqual(merged["reading"], "のむ")
        self.assertEqual(merged["gloss"], "drink")
        self.assertEqual(merged["jlpt"], "N4")
        self.assertEqual(merged["explanation"], "새 설명")
        self.assertEqual(merged["meta_updated_at"], t2)
        self.assertEqual(merged["updated_at"], t3)

        # 양쪽 모두 meta_updated_at=None이면 updated_at 비교로 폴백하고 meta_updated_at=None 유지
        remote_also_none = dict(
            remote_with_meta_ts,
            meta_updated_at=None,
            updated_at=t2,
        )
        merged_both_none = merge_word_rows(local_no_meta_ts, remote_also_none)
        self.assertEqual(merged_both_none["reading"], "stale_reading")
        self.assertIsNone(merged_both_none["meta_updated_at"])

    def test_merge_reset_at_strictly_newer_generation_dominates_even_when_other_updated_at_newer(
        self,
    ) -> None:
        from review.store import merge_word_rows

        t3 = "2026-12-20T09:00:03.000Z"
        t4 = "2026-12-20T09:00:04.000Z"

        local_resurrected = {
            "lemma": "約束",
            "surface": "約束",
            "reading": "やくそく",
            "pos": "名詞",
            "gloss": "new promise",
            "explanation": "새 뜻",
            "context": "fresh",
            "seen_count": 1,
            "first_seen": "2026-12-20T12:00:00",
            "last_seen": "2026-12-20T12:00:00",
            "starred": 0,
            "srs_due": None,
            "srs_interval": 0,
            "srs_ease": 2.5,
            "srs_reps": 0,
            "srs_lapses": 0,
            "jlpt": "",
            "manual_edited": 0,
            "updated_at": t3,
            "srs_updated_at": None,
            "starred_updated_at": None,
            "meta_updated_at": t3,
            "deleted_at": None,
            "reset_at": t3,
        }
        remote_older_gen_newer_upd = {
            "lemma": "約束",
            "surface": "約束",
            "reading": "やくそく",
            "pos": "名詞",
            "gloss": "old promise",
            "explanation": "옛 설명",
            "context": "stale",
            "seen_count": 7,
            "first_seen": "2026-12-01T00:00:00+00:00",
            "last_seen": "2026-12-19T00:00:00+00:00",
            "starred": 1,
            "srs_due": "2027-01-20",
            "srs_interval": 20,
            "srs_ease": 2.8,
            "srs_reps": 5,
            "srs_lapses": 1,
            "jlpt": "N3",
            "manual_edited": 1,
            "updated_at": t4,
            "srs_updated_at": t4,
            "starred_updated_at": t4,
            "meta_updated_at": t4,
            "deleted_at": None,
            "reset_at": None,
        }

        merged = merge_word_rows(local_resurrected, remote_older_gen_newer_upd)
        self.assertEqual(merged["reset_at"], t3)
        self.assertEqual(merged["updated_at"], t3)
        self.assertEqual(merged["context"], "fresh")
        self.assertEqual(merged["srs_reps"], 0)
        self.assertIsNone(merged["srs_due"])
        self.assertEqual(merged["starred"], 0)
        self.assertEqual(merged["manual_edited"], 0)
        self.assertEqual(merged["seen_count"], 1)
        self.assertEqual(merged["explanation"], "새 뜻")
        self.assertEqual(merged["jlpt"], "")


if __name__ == "__main__":
    unittest.main()
