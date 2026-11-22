import sys
import unittest
from unittest.mock import MagicMock, patch

# Test file for Step 1 of Task 2
from config import DEFAULT_GEMINI_MODEL, DEFAULT_GEMINI_REFINE_MODEL
from llm.backend import (
    Explainer,
    GeminiExplainer,
    GeminiFallbackExplainer,
    OpenAICompatExplainer,
    RefinedEntry,
    parse_refine_json,
)

mock_google = MagicMock()
mock_genai = MagicMock()
mock_google.genai = mock_genai


class TestLlmRefine(unittest.TestCase):
    def test_parse_refine_json(self):
        raw = '''{
            "裏切り": {
                "jlpt": "N1",
                "meaning": "배신, 배반",
                "nuance": "동료를 버림",
                "kanji": "裏(속 리) · 切(끊을 절)"
            }
        }'''
        res = parse_refine_json(raw)
        self.assertIn("裏切り", res)
        entry = res["裏切り"]
        self.assertEqual(entry.jlpt, "N1")
        self.assertEqual(entry.meaning, "배신, 배반")
        self.assertEqual(entry.nuance, "동료를 버림")
        self.assertEqual(entry.kanji, "裏(속 리) · 切(끊을 절)")
        self.assertIn("[핵심] 배신, 배반", entry.formatted_explanation)
        self.assertIn("[문맥] 동료를 버림", entry.formatted_explanation)
        self.assertIn("[한자] 裏(속 리) · 切(끊을 절)", entry.formatted_explanation)

    def test_parse_refine_json_partial_fields(self):
        raw = '''```json
        {
            "猫": {
                "jlpt": "N5",
                "meaning": "고양이",
                "nuance": "",
                "kanji": ""
            }
        }
        ```'''
        res = parse_refine_json(raw)
        self.assertIn("猫", res)
        entry = res["猫"]
        self.assertEqual(entry.jlpt, "N5")
        self.assertEqual(entry.meaning, "고양이")
        self.assertEqual(entry.formatted_explanation, "[핵심] 고양이")

    def test_parse_refine_json_invalid(self):
        self.assertEqual(parse_refine_json("not json"), {})
        self.assertEqual(parse_refine_json(""), {})

    def test_explainer_base_refine_words_batch_default(self):
        class DummyExplainer(Explainer):
            def explain(self, word: str, sentence: str) -> str:
                return ""
            def translate(self, sentence: str) -> str:
                return ""

        dummy = DummyExplainer()
        self.assertEqual(dummy.refine_words_batch([("言葉", "文脈")]), {})

    @patch.dict("sys.modules", {"google": mock_google, "google.genai": mock_genai})
    def test_gemini_refine_words_batch(self):
        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(return_value='''{
            "走る": {
                "jlpt": "N5",
                "meaning": "달리다",
                "nuance": "빠른 속도로 이동",
                "kanji": "走(달릴 주)"
            }
        }''')
        res = explainer.refine_words_batch([("走る", "公園を走る")])
        self.assertIn("走る", res)
        self.assertEqual(res["走る"].jlpt, "N5")
        self.assertEqual(res["走る"].meaning, "달리다")
        self.assertEqual(explainer._model, DEFAULT_GEMINI_MODEL)
        self.assertEqual(explainer._refine_model, DEFAULT_GEMINI_REFINE_MODEL)
        self.assertEqual(explainer._gen.call_args.kwargs.get("model"), DEFAULT_GEMINI_REFINE_MODEL)

    def test_openai_compat_refine_words_batch(self):
        explainer = OpenAICompatExplainer(api_key="fake-key", refine_model="gpt-5.4-mini")
        explainer._chat = MagicMock(return_value='''{
            "約束": {
                "jlpt": "N4",
                "meaning": "약속",
                "nuance": "서로 지키기로 함",
                "kanji": "約(맺을 약) · 束(묶을 속)"
            }
        }''')
        res = explainer.refine_words_batch([("約束", "約束を守る")])
        self.assertIn("約束", res)
        self.assertEqual(res["約束"].jlpt, "N4")
        self.assertEqual(res["約束"].meaning, "약속")
        self.assertEqual(explainer._chat.call_args.kwargs.get("model"), "gpt-5.4-mini")

    def test_gemini_fallback_refine_words_batch(self):
        free = MagicMock()
        paid = MagicMock()
        free.refine_words_batch.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")
        paid.refine_words_batch.return_value = {
            "花": RefinedEntry(jlpt="N5", meaning="꽃")
        }
        fb = GeminiFallbackExplainer(free, paid, cooldown_sec=5.0)
        res = fb.refine_words_batch([("花", "花が咲く")])
        self.assertIn("花", res)
        self.assertEqual(res["花"].meaning, "꽃")
        paid.refine_words_batch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
