import sys
import unittest
from unittest.mock import MagicMock, patch
from PIL import Image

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

    @patch("llm.backend.encode_image_for_vision")
    def test_openai_compat_identical_image_uses_cache(self, mock_encode):
        from llm.backend import OpenAICompatExplainer

        mock_encode.return_value = (b"fake_bytes_openai", "image/webp")
        explainer = OpenAICompatExplainer(api_key="fake-openai-key")
        explainer._chat = MagicMock(return_value='{"sentence":"오픈AI","translation":"번역","words":[]}')

        res1 = explainer.analyze_image("dummy_image_2")
        res2 = explainer.analyze_image("dummy_image_2")

        self.assertEqual(explainer._chat.call_count, 1)
        self.assertEqual(res1.sentence, res2.sentence)

    def test_encode_image_for_vision_zero_dimension_guard(self):
        from llm.backend import encode_image_for_vision

        mock_img = MagicMock()
        mock_img.convert.return_value.size = (0, 0)
        bytes_out, mime = encode_image_for_vision(mock_img)
        self.assertEqual(bytes_out, b"")
        self.assertEqual(mime, "image/png")


if __name__ == "__main__":
    unittest.main()
