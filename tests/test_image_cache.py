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

        explainer._chat.return_value = '{"sentence":"오픈AI2","translation":"새번역","words":[]}'
        res3 = explainer.analyze_image("dummy_image_2", bypass_cache=True)
        self.assertEqual(explainer._chat.call_count, 2)
        self.assertEqual(res3.sentence, "오픈AI2")
        self.assertEqual(res3.translation, "새번역")

    @patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai})
    @patch("llm.backend.encode_image_for_vision")
    def test_gemini_bypass_cache_forces_fresh_analysis_and_overwrites_cache(self, mock_encode):
        from llm.backend import GeminiExplainer

        mock_encode.return_value = (b"same_bytes", "image/webp")
        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(
            side_effect=[
                '{"sentence":"문장1","translation":"번역1","words":[]}',
                '{"sentence":"문장2","translation":"번역2","words":[]}',
            ]
        )

        r1 = explainer.analyze_image("img")
        r2 = explainer.analyze_image("img", bypass_cache=True)
        r3 = explainer.analyze_image("img")

        self.assertEqual(explainer._gen.call_count, 2)
        self.assertEqual(r1.translation, "번역1")
        self.assertEqual(r2.translation, "번역2")
        self.assertEqual(r3.translation, "번역2")

    @patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai})
    @patch("llm.backend.encode_image_for_vision")
    def test_analyze_text_and_fallback_forward_bypass_cache(self, mock_encode):
        from llm.backend import GeminiExplainer, GeminiFallbackExplainer

        mock_encode.return_value = (b"fb_bytes", "image/webp")
        free = GeminiExplainer(api_key="free-k")
        paid = GeminiExplainer(api_key="paid-k")
        free._gen = MagicMock(
            side_effect=[
                '{"sentence":"猫","translation":"고양이1","words":[]}',
                '{"sentence":"猫","translation":"고양이2","words":[]}',
            ]
        )
        free._call_text_llm = MagicMock(
            side_effect=[
                '{"sentence":"犬","translation":"개1","words":[]}',
                '{"sentence":"犬","translation":"개2","words":[]}',
            ]
        )
        fb = GeminiFallbackExplainer(free, paid)

        s1 = fb.analyze_image_stream("img")
        s2 = fb.analyze_image_stream("img", bypass_cache=True)
        self.assertEqual(s1.translation, "고양이1")
        self.assertEqual(s2.translation, "고양이2")
        self.assertEqual(free._gen.call_count, 2)

        t1 = fb.analyze_text("犬")
        t2 = fb.analyze_text("犬", bypass_cache=True)
        self.assertEqual(t1.translation, "개1")
        self.assertEqual(t2.translation, "개2")
        self.assertEqual(free._call_text_llm.call_count, 2)

    def test_encode_image_for_vision_zero_dimension_guard(self):
        from llm.backend import encode_image_for_vision

        mock_img = MagicMock()
        mock_img.convert.return_value.size = (0, 0)
        bytes_out, mime = encode_image_for_vision(mock_img)
        self.assertEqual(bytes_out, b"")
        self.assertEqual(mime, "image/png")


if __name__ == "__main__":
    unittest.main()
