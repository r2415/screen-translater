"""작업 1 검증: SQLite FTS5 + Bi-Temporal 서사 메모리 및 문맥 기반 캐시 키 분리."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from llm.backend import _CachedTextExplainer
from memory.narrative import NarrativeContext, NarrativeMemory


class _DummyExplainer(_CachedTextExplainer):
    def __init__(self):
        super().__init__()
        self.calls: list[str] = []

    def _call_text_llm(self, prompt: str, json_mode: bool = False) -> str:
        self.calls.append(prompt)
        return f"번역#{len(self.calls)}"


class NarrativeMemoryTests(unittest.TestCase):
    def test_fts5_append_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = NarrativeMemory(Path(td) / "narrative.db", default_game_title="vn_test")
            try:
                t1 = mem.append_turn("おはようございます、先輩。", "안녕하세요, 선배.", speaker_id="アリス")
                t2 = mem.append_turn("今日は図書館へ行きましょう。", "오늘은 도서관에 갑시다.", speaker_id="アリス")
                t3 = mem.append_turn("いいよ。", "좋아.", speaker_id="主人公")
                self.assertEqual([t1, t2, t3], [1, 2, 3])

                recent = mem.get_recent_turns(limit=2)
                self.assertEqual([r["turn_idx"] for r in recent], [2, 3])

                hits = mem.search_dialogue("図書館")
                self.assertTrue(hits)
                self.assertIn("図書館", hits[0]["source_text"])
            finally:
                mem.close()

    def test_bitemporal_entity_state_closes_old_and_returns_latest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = NarrativeMemory(Path(td) / "narrative.db", default_game_title="vn_test")
            try:
                mem.append_turn("はじめまして、先輩。", "처음 뵙겠습니다, 선배.", speaker_id="アリス")
                mem.upsert_entity_state("アリス", "어투", "존댓말", target_entity="主人公", turn_idx=1)
                mem.upsert_entity_state("アリス", "호칭", "선배", target_entity="主人公", turn_idx=1)

                # 관계 변화: 턴 50에서 반말 및 이름 호칭으로 전환
                mem.upsert_entity_state("アリス", "어투", "반말", target_entity="主人公", turn_idx=50)
                mem.upsert_entity_state("アリス", "호칭", "너", target_entity="主人公", turn_idx=50)

                active = mem.get_active_entity_states(entity_names=["アリス"])
                active_map = {r["attribute"]: r["value"] for r in active}
                self.assertEqual(active_map, {"어투": "반말", "호칭": "너"})

                history = mem.get_entity_history("アリス", attribute="어투")
                self.assertEqual(len(history), 2)
                self.assertEqual(history[0]["value"], "존댓말")
                self.assertEqual(history[0]["valid_to_turn"], 50)
                self.assertEqual(history[1]["value"], "반말")
                self.assertIsNone(history[1]["valid_to_turn"])

                ctx = mem.build_prompt_context("アリス、これ見て", speaker_id="アリス", window_turns=5)
                self.assertIn("반말", ctx.formatted_prompt)
                self.assertNotIn("존댓말", ctx.formatted_prompt)
                self.assertTrue(ctx.context_signature)
            finally:
                mem.close()

    def test_context_signature_separates_cache_keys_for_short_lines(self) -> None:
        exp = _DummyExplainer()
        ctx_polite = NarrativeContext(
            context_signature="sig_polite_1",
            formatted_prompt="[인물·호칭·어투]\n- アリス 어투: 존댓말",
        )
        ctx_casual = NarrativeContext(
            context_signature="sig_casual_2",
            formatted_prompt="[인물·호칭·어투]\n- アリス 어투: 반말",
        )

        tr1 = exp.translate("いいよ", narrative_context=ctx_polite)
        tr1_cached = exp.translate("いいよ", narrative_context=ctx_polite)
        tr2 = exp.translate("いいよ", narrative_context=ctx_casual)

        self.assertEqual(tr1, tr1_cached)
        self.assertNotEqual(tr1, tr2)
        self.assertEqual(len(exp.calls), 2)
        self.assertIn("존댓말", exp.calls[0])
        self.assertIn("반말", exp.calls[1])

    def test_async_relation_refresh_hook(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = NarrativeMemory(Path(td) / "narrative.db")
            done = threading.Event()
            try:
                mem.append_turn("ねえ、アリス。", "저기, 앨리스.", speaker_id="主人公")
                started = mem.schedule_relation_refresh(
                    lambda turns, states: [
                        {
                            "entity_name": "主人公",
                            "target_entity": "アリス",
                            "attribute": "호칭",
                            "value": "앨리스",
                        }
                    ],
                    force=True,
                    callback=lambda _n: done.set(),
                )
                self.assertTrue(started)
                self.assertTrue(done.wait(timeout=3.0))
                active = mem.get_active_entity_states(entity_names=["主人公"])
                self.assertEqual(active[0]["value"], "앨리스")
            finally:
                mem.close()

    def test_targeted_honoring_excluded_from_glossary_and_closes_all_active_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = NarrativeMemory(Path(td) / "narrative.db")
            try:
                mem.upsert_entity_state("アリス", "호칭", "선배", target_entity="主人公", turn_idx=1)
                mem.upsert_entity_state("生徒会", "용어", "학생회", turn_idx=1)
                ctx = mem.build_prompt_context("アリスが生徒会へ行く。")
                self.assertNotIn("アリス", ctx.glossary)
                self.assertEqual(ctx.glossary.get("生徒会"), "학생회")

                # 동기화로 생긴 중복 활성 행을 모두 닫는지 검증
                mem.conn.execute(
                    """
                    INSERT INTO entity_states
                        (sync_id, game_title, entity_name, target_entity, attribute, value,
                         valid_from_turn, valid_to_turn, created_at, updated_at, deleted_at)
                    VALUES ('dup-1', 'default', 'アリス', '主人公', '호칭', '오빠', 2, NULL,
                            '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z', NULL)
                    """
                )
                mem.conn.commit()
                mem.upsert_entity_state("アリス", "호칭", "선배님", target_entity="主人公", turn_idx=3)
                active = mem.get_active_entity_states(entity_names=["アリス"])
                self.assertEqual(len(active), 1)
                self.assertEqual(active[0]["value"], "선배님")
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
