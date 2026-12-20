from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import config


class TestSupabaseConfigAndSchema(unittest.TestCase):
    def test_supabase_config_attributes_present(self):
        self.assertIsInstance(config.SUPABASE_URL, str)
        self.assertIsInstance(config.SUPABASE_ANON_KEY, str)
        self.assertIsInstance(config.SUPABASE_EMAIL, str)
        self.assertIsInstance(config.SUPABASE_PASSWORD, str)
        self.assertIsInstance(config.SUPABASE_SYNC_ENABLED, bool)
        self.assertIsInstance(config.SUPABASE_SYNC_DEBOUNCE_SEC, float)
        self.assertIsInstance(config.SUPABASE_TIMEOUT_SEC, float)

    def test_is_supabase_configured_requires_all_four_and_enabled(self):
        base = {
            "SUPABASE_URL": "https://demo.supabase.co",
            "SUPABASE_ANON_KEY": "anon-key",
            "SUPABASE_EMAIL": "me@example.com",
            "SUPABASE_PASSWORD": "secret",
        }
        self.assertTrue(config.is_supabase_configured(base))
        for disabled in ("false", "FALSE", "0", "no", "off"):
            self.assertFalse(
                config.is_supabase_configured({**base, "SUPABASE_SYNC_ENABLED": disabled}),
                msg=f"disabled={disabled}",
            )
        self.assertTrue(config.is_supabase_configured({**base, "SUPABASE_SYNC_ENABLED": ""}))
        for missing in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_EMAIL", "SUPABASE_PASSWORD"):
            env = dict(base)
            env[missing] = "   "
            self.assertFalse(config.is_supabase_configured(env), msg=f"missing={missing}")

        with patch.dict("os.environ", base, clear=True):
            self.assertTrue(config.is_supabase_configured())

    def test_schema_sql_contains_table_columns_trigger_indexes_and_rls(self):
        sql = Path("supabase/schema.sql").read_text(encoding="utf-8")
        for token in (
            "CREATE TABLE IF NOT EXISTS public.saved_words",
            "saved_words_user_lemma_unique UNIQUE (user_id, lemma)",
            "srs_updated_at",
            "starred_updated_at",
            "meta_updated_at",
            "deleted_at",
            "reset_at",
            "server_updated_at",
            "clock_timestamp()",
            "ENABLE ROW LEVEL SECURITY",
            "auth.uid() = user_id",
            "idx_saved_words_user_server_updated",
            "idx_saved_words_user_active",
            "idx_saved_words_user_due",
        ):
            self.assertIn(token, sql)
