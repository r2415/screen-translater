import sys
import unittest
from unittest.mock import MagicMock, patch
from morph.tokenizer import Morpheme

mock_google = MagicMock()
mock_genai = MagicMock()
mock_google.genai = mock_genai

class TestBatchPrefetch(unittest.TestCase):
    @patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai})
    def test_prefetch_populates_text_cache(self):
        from llm.backend import GeminiExplainer

        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(return_value='{"君": "너 (친근한 호칭)", "好きだ": "좋아하다 (호감 표현)"}')
        words = [
            Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞"),
            Morpheme(surface="好きだった", lemma="好きだ", reading="すきだった", pos="形容動詞"),
        ]
        results = explainer.prefetch_explanations("君が好きだった", words)
        self.assertEqual(len(results), 2)
        # Verify text cache populated for both lemma and surface
        cached = explainer._text_cache.get("exp:君|君が好きだった")
        self.assertEqual(cached, "너 (친근한 호칭)")
        cached_verb = explainer._text_cache.get("exp:好きだ|君が好きだった")
        self.assertEqual(cached_verb, "좋아하다 (호감 표현)")

        # Verify get_cached_explanation method
        self.assertEqual(explainer.get_cached_explanation("君", "君が好きだった"), "너 (친근한 호칭)")
        self.assertEqual(explainer.get_cached_explanation("好きだ", "君が好きだった"), "좋아하다 (호감 표현)")
        self.assertIsNone(explainer.get_cached_explanation("미존재", "君が好きだった"))

    @patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai})
    def test_prefetch_filters_particles_and_punctuation(self):
        from llm.backend import GeminiExplainer

        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(return_value='{"本": "책"}')
        words = [
            Morpheme(surface="本", lemma="本", reading="ほん", pos="名詞"),
            Morpheme(surface="が", lemma="が", reading="が", pos="助詞"),
            Morpheme(surface="の", lemma="の", reading="の", pos="助詞"),
            Morpheme(surface="。", lemma="。", reading="*", pos="補助記号", is_punct=True),
        ]
        results = explainer.prefetch_explanations("本がの。", words)
        self.assertEqual(len(results), 1)
        self.assertIn("本", results)
        prompt_called = explainer._gen.call_args[0][0]
        words_line = [line for line in prompt_called.splitlines() if line.startswith("단어 목록:")][0]
        self.assertEqual(words_line, "단어 목록: 本")

if __name__ == "__main__":
    unittest.main()
