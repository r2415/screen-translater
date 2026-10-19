import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock google.genai if not installed in this environment
mock_google = MagicMock()
mock_genai = MagicMock()
mock_google.genai = mock_genai

class TestImageHashCache(unittest.TestCase):
    @patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai})
    @patch("llm.backend.encode_image_for_vision")
    def test_identical_image_uses_cache(self, mock_encode):
        from llm.backend import GeminiExplainer

        mock_encode.return_value = (b"fake_image_bytes_xyz", "image/webp")
        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(return_value='{"sentence":"테스트","translation":"테스트","words":[]}')
        
        res1 = explainer.analyze_image("dummy_image_1")
        res2 = explainer.analyze_image("dummy_image_1")
        
        self.assertEqual(explainer._gen.call_count, 1)
        self.assertEqual(res1.sentence, res2.sentence)

if __name__ == "__main__":
    unittest.main()
