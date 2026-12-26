from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import config
from review.store import VocabStore
from review.supabase_sync import SyncResult
from tests.test_ui_fixes import _install_qt_stubs_if_needed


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
            for empty in ("   ", None):
                self.assertFalse(config.is_supabase_configured({**base, missing: empty}))

        with patch.dict("os.environ", base, clear=True):
            self.assertTrue(config.is_supabase_configured())

    def test_schema_sql_contains_table_columns_trigger_indexes_and_rls(self):
        sql = (Path(__file__).resolve().parents[1] / "supabase" / "schema.sql").read_text(
            encoding="utf-8"
        )
        for token in (
            "CREATE TABLE IF NOT EXISTS public.saved_words",
            "saved_words_user_lemma_unique UNIQUE (user_id, lemma)",
            "kanji",
            "context_translation",
            "DROP COLUMN IF EXISTS explanation",
            "DROP COLUMN IF EXISTS manual_edited",
            "DROP COLUMN IF EXISTS refine_policy_updated_at",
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
        create_block = sql.split("CREATE TABLE IF NOT EXISTS public.saved_words", 1)[1].split(");", 1)[0]
        for dropped in ("explanation", "manual_edited", "refine_policy_updated_at"):
            self.assertNotIn(dropped, create_block)


class TestReviewWindowAndMainSupabaseIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _install_qt_stubs_if_needed()
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = VocabStore(Path(temp.name) / "words.db")
        self.addCleanup(self.store.close)

    def make_window(self, manager=None):
        from review.view import ReviewWindow

        window = ReviewWindow(self.store, sync_manager=manager)
        self.addCleanup(window.close)
        return window

    def pump_until(self, check):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            self.app.processEvents()
            if check():
                return
            time.sleep(0.005)
        self.fail("Qt 동기화 완료 신호를 받지 못했습니다.")

    def test_review_window_supabase_button_runs_sync_and_reloads_on_pull(self):
        manager = Mock()
        window = self.make_window(manager)
        with patch.object(window, "reload", wraps=window.reload) as reload:
            window._btn_supabase_sync.click()
            self.assertFalse(window._btn_supabase_sync.isEnabled())
            callback = manager.sync_async.call_args.kwargs["on_done"]
            worker = threading.Thread(target=callback, args=(SyncResult(True, 2, 1),))
            worker.start()
            worker.join()
            self.pump_until(window._btn_supabase_sync.isEnabled)
            reload.assert_called_once()
        self.assertIn("받기 2", window._count.text())
        self.assertIn("보내기 1", window._count.text())

    def test_review_window_unconfigured_supabase_shows_hint(self):
        window = self.make_window()
        window._btn_supabase_sync.click()
        self.assertIn(".env", window._count.text())

    def test_successful_manual_sync_shows_rows_from_earlier_background_pull(self):
        manager = Mock()
        window = self.make_window(manager)
        self.store.apply_remote_rows([{"lemma": "鳥"}])
        window._btn_supabase_sync.click()
        manager.sync_async.call_args.kwargs["on_done"](SyncResult(True))
        self.app.processEvents()
        self.assertEqual([row["lemma"] for row in window._filtered_rows], ["鳥"])

    def test_review_window_show_event_triggers_async_sync(self):
        manager = Mock()
        window = self.make_window(manager)
        window.show()
        self.app.processEvents()
        manager.sync_async.assert_called_once()
        self.assertTrue(callable(manager.sync_async.call_args.kwargs["on_done"]))

    def test_shutdown_resources_stops_sync_manager_before_closing_vocab(self):
        from main import _shutdown_resources

        tracker = Mock()
        _shutdown_resources(
            cancel_selection_fn=None, sync_manager=tracker.sync_manager, vocab=tracker.vocab,
        )
        self.assertEqual(tracker.mock_calls, [
            call.vocab.set_change_listener(None),
            call.sync_manager.stop(flush=True, timeout_sec=3.0),
            call.vocab.close(),
        ])
