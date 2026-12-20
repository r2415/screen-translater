"""SQLite v3 마이그레이션, Soft Delete, 도메인 타임스탬프 및 동기화 훅 단위 테스트."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from review.store import Saved, VocabStore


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
                self.assertEqual(version, 3)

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
                self.assertTrue(unreviewed["updated_at"].endswith("Z"))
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
            finally:
                store.close()

            # v0 및 v1 DB는 v2의 manual_edited=1 백필과 v3 백필을 모두 적용해야 한다.
            for legacy_ver in (0, 1):
                legacy_path = Path(tmpdir) / f"legacy_v{legacy_ver}.db"
                _create_legacy_v1_db(legacy_path, legacy_ver)
                legacy_store = VocabStore(legacy_path)
                try:
                    ver = legacy_store.conn.execute("PRAGMA user_version").fetchone()[0]
                    self.assertEqual(ver, 3)
                    row = legacy_store.get_by_lemma("約束")
                    self.assertIsNotNone(row)
                    assert row is not None
                    self.assertEqual(row["manual_edited"], 1)
                    self.assertTrue(row["updated_at"].endswith("Z"))
                    self.assertEqual(row["meta_updated_at"], row["updated_at"])
                    self.assertEqual(row["dirty"], 1)
                    self.assertIsNone(row["deleted_at"])
                    self.assertIsNone(row["reset_at"])
                finally:
                    legacy_store.close()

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
                self.assertEqual(store.get_study_stats("2026-12-31")["total"], 0)
                self.assertEqual(store.get_study_stats("2026-12-31")["due"], 0)

                dirty = store.get_dirty_rows()
                self.assertEqual(len(dirty), 1)
                deleted_row = dirty[0]
                self.assertIsNotNone(deleted_row["deleted_at"])
                deleted_ts = deleted_row["deleted_at"]
                updated_ts = deleted_row["updated_at"]

                # 삭제된 행에 대한 수정/별표/SRS/정제는 무시되며 부활시키지 않는다.
                store.update_word(row_id, reading="changed", explanation="변경됨", jlpt="N1")
                store.set_star(row_id, True)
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
                self.assertEqual(after["starred"], 0)
                self.assertEqual(after["srs_reps"], 0)
                self.assertIsNone(after["srs_due"])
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


if __name__ == "__main__":
    unittest.main()
