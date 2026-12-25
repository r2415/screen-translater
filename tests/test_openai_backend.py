"""First-class OpenAI (GPT-6 Luna default) backend contract tests."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import config


class TestOpenAIConfigHelpers(unittest.TestCase):
    def test_config_openai_helpers_and_defaults(self):
        self.assertEqual(config.DEFAULT_OPENAI_MODEL, "gpt-6-luna")
        self.assertEqual(config.DEFAULT_OPENAI_TIMEOUT_MS, 30000)
        self.assertEqual(config.LUNA_FALLBACK_MODEL, "gpt-6-luna")

        self.assertEqual(config.get_openai_api_key({"OPENAI_API_KEY": " sk-x "}), "sk-x")
        self.assertEqual(config.get_openai_api_key({"OPENAI_API_KEY": "   "}), "")
        self.assertEqual(config.get_openai_api_key({}), "")

        self.assertEqual(config.get_openai_model({"OPENAI_MODEL": " gpt-6-mini "}), "gpt-6-mini")
        self.assertEqual(config.get_openai_model({"OPENAI_MODEL": "  "}), "gpt-6-luna")
        self.assertEqual(config.get_openai_model({}), "gpt-6-luna")

        self.assertEqual(config.get_openai_timeout_ms({"OPENAI_TIMEOUT_MS": "12000"}), 12000)
        self.assertEqual(
            config.get_openai_timeout_ms({"GEMINI_VISION_TIMEOUT_MS": "5000"}),
            30000,
        )
        for bad in ("", "  ", "abc", "0", "-500"):
            with self.subTest(raw=bad):
                self.assertEqual(config.get_openai_timeout_ms({"OPENAI_TIMEOUT_MS": bad}), 30000)

        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": " env-key ",
                "OPENAI_MODEL": " env-model ",
                "OPENAI_TIMEOUT_MS": "45000",
            },
        ):
            self.assertEqual(config.get_openai_api_key(), "env-key")
            self.assertEqual(config.get_openai_model(), "env-model")
            self.assertEqual(config.get_openai_timeout_ms(), 45000)
