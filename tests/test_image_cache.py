import unittest
from unittest.mock import MagicMock, patch


class TestImageHashCache(unittest.TestCase):
    @patch("llm.backend.encode_image_for_vision")
    def test_openai_identical_image_uses_cache(self, mock_encode):
        from llm.backend import OpenAIExplainer

        mock_encode.return_value = (b"fake_bytes_openai", "image/webp")
        explainer = OpenAIExplainer(api_key="fake-openai-key")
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
