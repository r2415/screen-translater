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

if __name__ == "__main__":
    unittest.main()
