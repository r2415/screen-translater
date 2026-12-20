"""작업 2 검증: PLaMo 3 Translate 어댑터, Index-Translate 역할 격리, 품질 게이트 에스컬레이션."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from llm.backend import (
    HeuristicQualityGate,
    HybridTranslationExplainer,
    IndexTranslateLocalExplainer,
    PLaMoLocalExplainer,
)
from memory.narrative import NarrativeContext


class LocalTranslationRoutingTests(unittest.TestCase):
    def test_plamo_payload_includes_context_glossary_and_tone(self) -> None:
        plamo = PLaMoLocalExplainer(
            base_url="http://127.0.0.1:8080/v1",
            model="plamo-3-translate-2b",
            tone_mode="polite",
        )
        ctx = NarrativeContext(
            recent_turns=[
                {"speaker_id": "アリス", "source_text": "先輩、おはようございます。", "translated_text": "선배, 안녕하세요."},
            ],
            glossary={"先輩": "선배", "生徒会": "학생회"},
            context_signature="abc123",
            formatted_prompt="",
        )
        payload = plamo.build_plamo_payload("今日は生徒会に行きます。", narrative_context=ctx)
        self.assertEqual(payload["model"], "plamo-3-translate-2b")
        content = payload["messages"][0]["content"]
        self.assertIn("tone=polite", content)
        self.assertIn("glossary:", content)
        self.assertIn("生徒会 => 학생회", content)
        self.assertIn("context:", content)
        self.assertIn("先輩、おはようございます。", content)
        self.assertEqual(payload["plamo_metadata"]["tone"], "polite")
        self.assertEqual(payload["plamo_metadata"]["glossary"]["先輩"], "선배")

    def test_index_translate_isolates_explain_detail_and_refine(self) -> None:
        general = MagicMock()
        general.explain_detail.return_value = "[핵심] 배신\n[문맥] 동료를 저버림"
        general.refine_words_batch.return_value = {"裏切り": MagicMock(jlpt="N1")}

        idx = IndexTranslateLocalExplainer(
            base_url="http://127.0.0.1:8080/v1",
            model="index-translate-9b",
            general_explainer=general,
        )
        idx._call_text_llm = MagicMock(side_effect=AssertionError("Index-Translate must not handle explain/refine!"))

        det = idx.explain_detail("裏切り", "彼の裏切りは許せない。")
        ref = idx.refine_words_batch([("裏切り", "彼の裏切りは許せない。")])

        self.assertIn("[핵심]", det)
        self.assertIn("裏切り", ref)
        general.explain_detail.assert_called_once()
        general.refine_words_batch.assert_called_once()
        idx._call_text_llm.assert_not_called()

    def test_quality_gate_heuristics_and_hybrid_escalation(self) -> None:
        gate = HeuristicQualityGate(max_kana_ratio=0.25, short_source_len=3)

        # 정상 번역 통과
        ok_res = gate.evaluate("私はアリスと学校へ行きました。", "나는 アリス와 학교에 갔습니다.", proper_nouns=["アリス"])
        self.assertTrue(ok_res.passed)

        # 일본어 잔류 초과
        jp_res = gate.evaluate("今日はとてもいい天気ですね。", "今日はとてもいい날씨네요.")
        self.assertFalse(jp_res.passed)
        self.assertTrue(any(r.startswith("japanese_residual") for r in jp_res.reasons))

        # 반복 루프 감지
        rep_res = gate.evaluate("待って。", "잠깐잠깐잠깐잠깐잠깐잠깐")
        self.assertFalse(rep_res.passed)
        self.assertIn("repetition_loop", rep_res.reasons)

        # 3자 이하 단문 에스컬레이션
        short_res = gate.evaluate("いいよ。", "좋아.")
        self.assertFalse(short_res.passed)
        self.assertTrue(any(r.startswith("short_context_dependent") for r in short_res.reasons))

        # 고유명사 누락 감지
        noun_res = gate.evaluate("アリスが笑った。", "그녀가 웃었다.", proper_nouns=["アリス"])
        self.assertFalse(noun_res.passed)
        self.assertIn("missing_proper_noun:アリス", noun_res.reasons)

        # HybridTranslationExplainer 실제 에스컬레이션 검증
        local = MagicMock()
        local.translate.return_value = "좋아."
        cloud = MagicMock()
        cloud.translate.return_value = "괜찮아, 그렇게 해도 돼."
        hybrid = HybridTranslationExplainer(local, cloud, quality_gate=gate)

        out = hybrid.translate("いいよ")
        self.assertEqual(out, "괜찮아, 그렇게 해도 돼.")
        self.assertTrue(hybrid.last_escalated)
        cloud.translate.assert_called_once()

    def test_hybrid_cache_isolation_and_glossary_pairs(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "llm_cache.db"

            class _FakeCloud:
                def __init__(self) -> None:
                    self.calls = 0
                    self._cache: dict[str, str] = {}

                def enable_persistent_cache(self, _path):
                    return None

                def translate(self, sentence: str, *, narrative_context=None, bypass_cache: bool = False) -> str:
                    self.calls += 1
                    return "앨리스가 웃었다."

            plamo = PLaMoLocalExplainer(base_url="http://127.0.0.1:8080/v1", model="plamo-3-translate-2b")
            plamo._post_plamo = MagicMock(return_value="그녀가 웃었다.")  # type: ignore[method-assign]
            cloud = _FakeCloud()
            gate = HeuristicQualityGate(short_source_len=0)
            hybrid = HybridTranslationExplainer(plamo, cloud, quality_gate=gate)
            hybrid.enable_persistent_cache(db_path)

            ctx = NarrativeContext(glossary={"アリス": "앨리스"})
            out = hybrid.translate("アリスが笑った。", narrative_context=ctx)
            self.assertEqual(out, "앨리스가 웃었다.")
            self.assertTrue(hybrid.last_escalated)
            self.assertIn("missing_proper_noun:アリス->앨리스", hybrid.last_escalation_reasons)
            self.assertEqual(cloud.calls, 1)

            # 올바른 한국어 고유명사는 통과해야 함
            ok_pair = gate.evaluate("アリスが笑った。", "앨리스가 웃었다.", proper_nouns=[("アリス", "앨리스")])
            self.assertTrue(ok_pair.passed)


if __name__ == "__main__":
    unittest.main()
