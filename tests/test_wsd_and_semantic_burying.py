"""작업 3 검증: ruri-v3-30m WSD 다의어 승격, Semantic Burying, ONNX 부재 안전 폴백 및 스레드 상한."""

from __future__ import annotations

import unittest
from pathlib import Path

from dictionary.lookup import apply_wsd_to_morphs
from dictionary.wsd import RuriEmbeddingBackend, WordSenseDisambiguator
from morph.tokenizer import Morpheme
from review.study import apply_semantic_burying


def _fake_embed(text: str) -> list[float]:
    if any(k in text for k in ("銀行", "お金", "은행", "금융")):
        return [1.0, 0.0, 0.0]
    if any(k in text for k in ("川", "泳ぐ", "river", "강가")):
        return [0.0, 1.0, 0.0]
    if any(k in text for k in ("嬉しい", "楽しい", "happy", "기쁘다", "즐겁다")):
        return [0.0, 0.0, 1.0]
    if any(k in text for k in ("走る", "달리다")):
        return [0.5, 0.5, 0.0]
    return [0.1, 0.1, 0.1]


class _FakeDict:
    def lookup_word_senses(self, lemma: str, surface: str = "", max_senses: int = 8) -> list[str]:
        if lemma == "bank":
            return ["강가 (river bank)", "은행 (금융 기관)"]
        return []


class WsdAndSemanticBuryingTests(unittest.TestCase):
    def test_wsd_promotes_contextual_sense(self) -> None:
        backend = RuriEmbeddingBackend(embed_fn=_fake_embed)
        wsd = WordSenseDisambiguator(backend)

        result = wsd.disambiguate(
            "bank",
            ["강가 (river bank)", "은행 (금융 기관)"],
            "銀行でお金を引き出す。",
        )
        self.assertIsNotNone(result)
        idx, sense, score = result  # type: ignore[misc]
        self.assertEqual(idx, 1)
        self.assertEqual(sense, "은행 (금융 기관)")
        self.assertGreater(score, 0.9)

        morph = Morpheme(surface="bank", lemma="bank", reading="bank", pos="名詞", meaning="")
        picked = apply_wsd_to_morphs([morph], "銀行でお金を引き出す。", _FakeDict(), wsd)
        self.assertEqual(picked["bank"], "은행 (금융 기관)")
        self.assertEqual(morph.meaning, "은행 (금융 기관)")

    def test_semantic_burying_splits_synonyms_over_threshold(self) -> None:
        backend = RuriEmbeddingBackend(embed_fn=_fake_embed)
        cards = [
            {"id": 1, "lemma": "嬉しい", "explanation": "기쁘다"},
            {"id": 2, "lemma": "楽しい", "explanation": "즐겁다"},
            {"id": 3, "lemma": "走る", "explanation": "달리다"},
        ]
        kept, buried = apply_semantic_burying(
            cards,
            embedder=backend,
            threshold=0.75,
            enabled=True,
        )
        self.assertEqual([c["id"] for c in kept], [1, 3])
        self.assertEqual([c["id"] for c in buried], [2])

    def test_missing_onnx_model_falls_back_safely_and_caps_threads(self) -> None:
        backend = RuriEmbeddingBackend(
            model_path=Path("/nonexistent/ruri-v3-30m.onnx"),
            intra_op_threads=16,  # 상한 4로 클램프되어야 함
            enabled=True,
        )
        self.assertEqual(backend.intra_op_threads, 4)
        self.assertFalse(backend.available())
        self.assertIsNone(backend.encode("テスト"))

        cards = [{"id": 1, "lemma": "嬉しい"}, {"id": 2, "lemma": "楽しい"}]
        kept, buried = apply_semantic_burying(cards, embedder=backend, threshold=0.75, enabled=True)
        self.assertEqual(len(kept), 2)
        self.assertEqual(buried, [])

    def test_disambiguate_preserves_original_index_and_updates_duplicates(self) -> None:
        backend = RuriEmbeddingBackend(embed_fn=_fake_embed)
        wsd = WordSenseDisambiguator(backend)

        result = wsd.disambiguate(
            "bank",
            ["", "강가 (river bank)", "  ", "은행 (금융 기관)"],
            "銀行でお金を引き出す。",
        )
        self.assertIsNotNone(result)
        idx, sense, _score = result  # type: ignore[misc]
        self.assertEqual(idx, 3)
        self.assertEqual(sense, "은행 (금융 기관)")

        m1 = Morpheme(surface="bank", lemma="bank", reading="bank", pos="名詞", meaning="")
        m2 = Morpheme(surface="bank", lemma="bank", reading="bank", pos="名詞", meaning="")
        apply_wsd_to_morphs([m1, m2], "銀行でお金を引き出す。", _FakeDict(), wsd)
        self.assertEqual(m1.meaning, "은행 (금융 기관)")
        self.assertEqual(m2.meaning, "은행 (금융 기관)")
        self.assertEqual(m1.wsd_sense, "은행 (금융 기관)")
        self.assertEqual(m2.wsd_sense, "은행 (금융 기관)")


if __name__ == "__main__":
    unittest.main()
