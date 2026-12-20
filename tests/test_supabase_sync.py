"""작업 6 검증: Supabase Local-First 증분 동기화, LWW 충돌 해결, 오프라인 폴백, llm_cache.db 제외."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from memory.narrative import NarrativeMemory
from review.store import Saved, VocabStore
from sync.supabase_sync import EXCLUDED_DBS, SYNCED_TABLES, SupabaseSyncManager


class _MockSupabaseClient:
    def __init__(self, fail_tables: set[str] | None = None):
        self.fail_tables = set(fail_tables or set())
        self.storage: dict[str, dict[str, dict]] = {t: {} for t in SYNCED_TABLES}
        self.upsert_calls: list[tuple[str, int, bool]] = []
        self.pull_calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return True

    def upsert(self, table: str, rows: list[dict], *, ignore_duplicates: bool = False) -> list[dict]:
        if table in self.fail_tables:
            raise ConnectionError("network offline")
        self.upsert_calls.append((table, len(rows), ignore_duplicates))
        bucket = self.storage.setdefault(table, {})
        for r in rows:
            sid = r["sync_id"]
            if ignore_duplicates and sid in bucket:
                continue
            bucket[sid] = dict(r)
        return []

    def pull(self, table: str, *, user_id: str, since_updated_at: str = "", limit: int = 500) -> list[dict]:
        if table in self.fail_tables:
            raise ConnectionError("network offline")
        self.pull_calls.append((table, since_updated_at))
        rows = [
            dict(r)
            for r in self.storage.get(table, {}).values()
            if r.get("user_id") == user_id
            and (not since_updated_at or str(r.get("updated_at") or "") > since_updated_at)
        ]
        rows.sort(key=lambda x: str(x.get("updated_at") or ""))
        return rows[:limit]


class SupabaseSyncTests(unittest.TestCase):
    def test_llm_cache_db_is_excluded(self) -> None:
        self.assertIn("llm_cache.db", EXCLUDED_DBS)
        self.assertNotIn("llm_cache", SYNCED_TABLES)
        self.assertEqual(
            set(SYNCED_TABLES),
            {"saved_words", "review_logs", "dialogue_log", "entity_states"},
        )

    def test_incremental_push_pull_and_watermarks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vocab = VocabStore(Path(td) / "vocab.db")
            mem = NarrativeMemory(Path(td) / "narrative.db")
            client = _MockSupabaseClient()
            try:
                vocab.save(Saved(lemma="猫", surface="猫", reading="ねこ", gloss="고양이"))
                vocab.log_review(1, 5, answer_time_ms=800, daily_review_count=1, daily_new_count=1)
                mem.append_turn("猫がいます。", "고양이가 있어요.")
                mem.upsert_entity_state("主人公", "호칭", "선배", turn_idx=1)

                mgr = SupabaseSyncManager(
                    vocab_store=vocab,
                    narrative_memory=mem,
                    client=client,
                    user_id="user-1",
                    enabled=True,
                )
                rep1 = mgr.sync_once()
                self.assertTrue(rep1.ok)
                self.assertEqual(rep1.pushed["saved_words"], 1)
                self.assertEqual(rep1.pushed["review_logs"], 1)
                self.assertEqual(rep1.pushed["dialogue_log"], 1)
                self.assertEqual(rep1.pushed["entity_states"], 1)

                push_wm, pull_wm = mgr.get_sync_state("saved_words")
                self.assertTrue(push_wm)
                # pull-first 순서상 첫 동기화 시점엔 원격이 비어 있어 pull_wm은 빈 문자열
                self.assertEqual(pull_wm, "")

                # 변경 없는 재동기화 시 push 0건, 방금 push한 원격 행 확인 후 pull_wm 갱신
                rep2 = mgr.sync_once()
                self.assertTrue(rep2.ok)
                self.assertEqual(rep2.pushed["saved_words"], 0)
                _, pull_wm2 = mgr.get_sync_state("saved_words")
                self.assertTrue(pull_wm2)
            finally:
                vocab.close()
                mem.close()

    def test_lww_conflict_resolution_and_soft_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vocab = VocabStore(Path(td) / "vocab.db")
            client = _MockSupabaseClient()
            try:
                vocab.save(Saved(lemma="犬", surface="犬", reading="いぬ", gloss="강아지"))
                row = vocab.all()[0]
                sync_id = row["sync_id"]
                mgr = SupabaseSyncManager(
                    vocab_store=vocab,
                    client=client,
                    user_id="user-1",
                    enabled=True,
                )
                mgr.sync_once()

                # 더 오래된 원격 레코드 → 로컬 유지
                client.storage["saved_words"][sync_id] = {
                    **dict(row),
                    "user_id": "user-1",
                    "gloss": "오래된 뜻",
                    "updated_at": "2000-01-01T00:00:00.000Z",
                    "deleted_at": None,
                }
                mgr._set_sync_state("saved_words", last_pulled_at="")
                mgr.sync_once()
                self.assertEqual(vocab.all()[0]["gloss"], "강아지")

                # 더 최신 원격 레코드(소프트 삭제 포함) → 로컬 반영
                client.storage["saved_words"][sync_id] = {
                    **dict(row),
                    "user_id": "user-1",
                    "gloss": "최신 뜻",
                    "updated_at": "2099-01-01T00:00:00.000Z",
                    "deleted_at": "2099-01-01T00:00:00.000Z",
                }
                mgr.sync_once()
                self.assertEqual(vocab.count(), 0)
            finally:
                vocab.close()

    def test_offline_and_unconfigured_fallback_never_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vocab = VocabStore(Path(td) / "vocab.db")
            try:
                # 미설정 상태
                mgr_off = SupabaseSyncManager(vocab_store=vocab, enabled=False)
                rep_off = mgr_off.sync_once()
                self.assertTrue(rep_off.ok)
                self.assertTrue(rep_off.skipped)

                # 네트워크 오류 상태
                bad_client = _MockSupabaseClient(fail_tables={"saved_words", "review_logs"})
                mgr_err = SupabaseSyncManager(
                    vocab_store=vocab,
                    client=bad_client,
                    user_id="user-1",
                    enabled=True,
                )
                rep_err = mgr_err.sync_once()
                self.assertFalse(rep_err.ok)
                self.assertIn("saved_words", rep_err.errors)
            finally:
                vocab.close()

    def test_pull_remaps_review_log_card_id_and_handles_pagination_ties(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vocab = VocabStore(Path(td) / "vocab.db")
            client = _MockSupabaseClient()
            try:
                vocab.save(Saved(lemma="山", surface="山", reading="やま", gloss="산"))
                local_word = vocab.all()[0]
                local_id = local_word["id"]
                word_sid = local_word["sync_id"]

                # 원격에서 card_id가 999(다른 디바이스 ID)지만 card_sync_id가 일치하는 review_log 주입
                client.storage["review_logs"]["rl-remote-1"] = {
                    "sync_id": "rl-remote-1",
                    "user_id": "user-1",
                    "card_id": 999,
                    "card_sync_id": word_sid,
                    "reviewed_at_ms": 1700000000000,
                    "rating": 4,
                    "elapsed_days": 1.0,
                    "scheduled_days": 3,
                    "answer_time_ms": 500,
                    "grade_time_ms": 200,
                    "daily_review_count": 1,
                    "daily_new_count": 0,
                    "sibling_group_id": "",
                    "updated_at": "2026-12-20T00:00:00+00:00",
                    "deleted_at": None,
                }
                mgr = SupabaseSyncManager(
                    vocab_store=vocab,
                    client=client,
                    user_id="user-1",
                    enabled=True,
                    batch_size=2,
                )
                rep = mgr.sync_once()
                self.assertTrue(rep.ok)
                self.assertEqual(rep.pulled["review_logs"], 1)
                logs = vocab.get_review_logs(card_id=local_id)
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0]["card_id"], local_id)
                self.assertEqual(logs[0]["card_sync_id"], word_sid)

                # 동일 updated_at을 가진 3행이 batch_size=2에서도 누락 없이 모두 push되는지 확인
                shared_ts = "2099-01-01T00:00:00.000Z"
                for i in range(3):
                    vocab.save(Saved(lemma=f"word{i}", surface=f"word{i}", gloss="뜻"))
                vocab.conn.execute(
                    "UPDATE saved_words SET updated_at = ? WHERE lemma LIKE 'word%'",
                    (shared_ts,),
                )
                vocab.conn.commit()
                rep2 = mgr.sync_once()
                self.assertTrue(rep2.ok)
                self.assertEqual(rep2.pushed["saved_words"], 3)
            finally:
                vocab.close()


if __name__ == "__main__":
    unittest.main()
