import time
import unittest
from unittest.mock import MagicMock

from llm.backend import GeminiKeyFallback


class TestGeminiKeyFallback(unittest.TestCase):
    def test_normal_call_uses_free_backend(self):
        free = MagicMock()
        paid = MagicMock()
        fb = GeminiKeyFallback(free, paid, cooldown_sec=10.0)

        fb.run(lambda b: b.test_method("arg"))
        free.test_method.assert_called_once_with("arg")
        paid.test_method.assert_not_called()

    def test_quota_error_switches_to_paid_during_cooldown(self):
        free = MagicMock()
        paid = MagicMock()
        free.test_method.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")
        paid.test_method.return_value = "paid_result"

        fb = GeminiKeyFallback(free, paid, cooldown_sec=5.0)
        res = fb.run(lambda b: b.test_method("arg"))
        self.assertEqual(res, "paid_result")
        paid.test_method.assert_called_once_with("arg")

        # Second call immediately within cooldown should directly use paid without calling free
        paid.test_method.reset_mock()
        free.test_method.reset_mock()
        res2 = fb.run(lambda b: b.test_method("arg2"))
        self.assertEqual(res2, "paid_result")
        free.test_method.assert_not_called()
        paid.test_method.assert_called_once_with("arg2")

    def test_auth_error_permanently_switches_to_paid(self):
        free = MagicMock()
        paid = MagicMock()
        free.test_method.side_effect = RuntimeError("403 API_KEY_INVALID")
        paid.test_method.return_value = "paid_ok"

        fb = GeminiKeyFallback(free, paid, cooldown_sec=0.01)
        res = fb.run(lambda b: b.test_method())
        self.assertEqual(res, "paid_ok")
        self.assertTrue(fb._free_permanently_dead)

        time.sleep(0.02)
        # Even after cooldown time has passed, free is permanently dead
        free.test_method.reset_mock()
        paid.test_method.reset_mock()
        fb.run(lambda b: b.test_method())
        free.test_method.assert_not_called()
        paid.test_method.assert_called_once()

    def test_none_paid_backend_raises_original_exception(self):
        free = MagicMock()
        free.test_method.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")
        fb = GeminiKeyFallback(free, None, cooldown_sec=10.0)

        with self.assertRaises(RuntimeError) as ctx:
            fb.run(lambda b: b.test_method())
        self.assertIn("429", str(ctx.exception))
        # Ensure it did not raise AttributeError on NoneType
        self.assertNotIn("NoneType", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
