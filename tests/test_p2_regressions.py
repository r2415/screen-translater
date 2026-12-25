from __future__ import annotations

import sqlite3
import threading
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest
from PySide6.QtWidgets import QApplication

from review.store import Saved, VocabStore
from review.view import ReviewWindow


@pytest.fixture
def review_window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    store = VocabStore(tmp_path / "words.db")
    explainer = Mock()
    window = ReviewWindow(store, explainer)

    def finish():
        if window._refine_thread is not None:
            window._refine_thread.join(2)
        app.processEvents()

    try:
        yield window, store, explainer, finish
    finally:
        window.stop_refine()
        finish()
        window.close()
        store.close()


def test_auth_failure_blocks_auto_refine_until_explicit_retry(review_window):
    window, store, explainer, finish = review_window
    for i in range(25):
        store.save(Saved(lemma=f"単語{i}", surface=f"単語{i}"))
    explainer.refine_words_batch.side_effect = HTTPError("", 401, "Unauthorized", None, None)
    window.show()
    finish()
    window.close()
    window.show()
    finish()
    assert explainer.refine_words_batch.call_count == 1
    window._btn_refine.click()
    finish()
    assert explainer.refine_words_batch.call_count == 2


def test_resaved_word_with_same_id_is_eligible_for_auto_refine(review_window):
    window, store, explainer, finish = review_window
    store.save(Saved(lemma="鳥", surface="鳥"))
    before = store.get_by_lemma("鳥")
    explainer.refine_words_batch.return_value = {}
    window.start_auto_refine()
    finish()
    assert not window.has_unrefined_words(include_failed=False)
    store.delete(before["id"])
    store.save(Saved(lemma="鳥", surface="鳥"))
    assert store.get_by_lemma("鳥")["id"] == before["id"]
    assert window.has_unrefined_words(include_failed=False)


def test_dictionary_recovers_after_startup_database_lock(tmp_path):
    from dictionary.lookup import Dictionary

    path = tmp_path / "jamdict.db"
    lock = sqlite3.connect(path)
    jam = Mock(db_file=path, ready=True)
    dictionary = Dictionary(jam)
    try:
        lock.execute("CREATE TABLE character (literal TEXT)")
        lock.execute("BEGIN EXCLUSIVE")
        assert dictionary.kanji_info("鳥")["on"] == []
        lock.rollback()
        jam.get_char.return_value = Mock(
            literal="鳥", rm_groups=[Mock(on_readings=[Mock(value="チョウ")], kun_readings=[], readings=[])],
        )
        assert dictionary.kanji_info("鳥")["on"] == ["チョウ"]
    finally:
        lock.close()


def test_ocr_cancelled_during_local_model_load_skips_inference():
    from ocr.fallback import OcrWithFallback

    primary = Mock()
    primary.ocr.return_value = ""
    fallback = Mock()
    cancelled = False

    def load():
        nonlocal cancelled
        cancelled = True
        return fallback

    engine = OcrWithFallback(primary, load)
    engine.ocr(object(), is_cancelled=lambda: cancelled)
    fallback.ocr.assert_not_called()


def test_installer_rejects_character_only_database(tmp_path):
    from tools.setup_jamdict_db import verify_jamdict_db

    path = tmp_path / "jamdict.db"
    conn = sqlite3.connect(path)
    try:
        conn.executescript("CREATE TABLE character (literal TEXT); INSERT INTO character VALUES ('a');")
        assert not verify_jamdict_db(path)
        conn.executescript("""
            CREATE TABLE Entry (idseq INTEGER); INSERT INTO Entry VALUES (1);
            CREATE TABLE Kana (idseq INTEGER, text TEXT); INSERT INTO Kana VALUES (1, 'a');
            CREATE TABLE Sense (id INTEGER, idseq INTEGER); INSERT INTO Sense VALUES (2, 1);
            CREATE TABLE SenseGloss (sid INTEGER, text TEXT); INSERT INTO SenseGloss VALUES (3, 'a');
        """)
        assert not verify_jamdict_db(path)
        with conn:
            conn.execute("INSERT INTO SenseGloss VALUES (2, 'a')")
        assert verify_jamdict_db(path)
    finally:
        conn.close()


def test_openai_stream_http_400_propagates_without_nonstreaming_fallback(monkeypatch):
    from PIL import Image

    from llm import backend

    explainer = backend.OpenAIExplainer("test-key")
    fallback = Mock(side_effect=AssertionError("must not fall back"))
    request = Mock(side_effect=HTTPError("", 400, "Bad Request", None, None))
    monkeypatch.setattr(explainer, "analyze_image", fallback)
    monkeypatch.setattr(backend, "_open_openai_request", request)
    with pytest.raises(HTTPError) as exc_info:
        explainer.analyze_image_stream(Image.new("RGB", (10, 10)), on_partial=Mock())
    assert exc_info.value.code == 400
    request.assert_called_once()
    fallback.assert_not_called()


def test_legacy_one_shot_can_be_explicitly_enabled_for_batch_refine(tmp_path, review_window):
    from review.view import WordEditDialog

    path = tmp_path / "legacy.db"
    original = VocabStore(path)
    try:
        original.save(Saved(lemma="鳥", surface="鳥", explanation="새", jlpt="N5"))
        original.save(Saved(lemma="空", surface="空", explanation=""))
        original.conn.execute("PRAGMA user_version = 0")
        original.conn.commit()
    finally:
        original.close()
    store = VocabStore(path)
    try:
        assert store.get_unrefined_words() == []
        dialog = WordEditDialog(store, store.get_by_lemma("鳥"))
        try:
            dialog._btn_allow_ai_refine.click()
            assert store.get_unrefined_words() == []
            dialog._btn_save.click()
            assert [row["lemma"] for row in store.get_unrefined_words()] == ["鳥"]
            assert store.get_by_lemma("鳥")["explanation"] == "새"
            assert store.get_by_lemma("空")["manual_edited"] == 1
        finally:
            dialog.close()
    finally:
        store.close()


@pytest.mark.parametrize("explanation", ["", "메모", "[핵심] 메모"])
def test_manual_refine_permission_applies_with_edits_only_on_save(review_window, explanation):
    from review.view import WordEditDialog

    _, store, _, _ = review_window
    store.save(Saved(lemma="鳥", gloss="bird"))
    row_id = store.get_by_lemma("鳥")["id"]
    store.update_word(row_id, explanation=explanation)
    store.mark_rows_synced(store.get_dirty_rows())
    assert not store.get_dirty_rows()
    for save in (False, True):
        original = store.get_by_lemma("鳥")
        dialog = WordEditDialog(store, original)
        try:
            dialog._reading_edit.setText("とり")
            dialog._btn_allow_ai_refine.click()
            assert dict(store.get_by_lemma("鳥")) == dict(original)
            if save:
                dialog._btn_save.click()
            else:
                dialog._btn_cancel.click()
            QApplication.processEvents()
            row = store.get_by_lemma("鳥")
            if save:
                assert row["reading"] == "とり"
                assert row["explanation"] == explanation
                assert row["manual_edited"] == 0
                assert row["refine_policy_updated_at"] != original["refine_policy_updated_at"]
                assert row["dirty"] == 1
            else:
                assert dict(row) == dict(original)
        finally:
            dialog.close()
            QApplication.processEvents()


def test_reading_only_edit_preserves_existing_explanation_policy(review_window):
    from review.view import WordEditDialog

    _, store, _, _ = review_window
    store.save(Saved(lemma="鳥", gloss="bird"))
    row_id = store.get_by_lemma("鳥")["id"]
    store.update_word(row_id, explanation="수동 설명")
    original = store.get_by_lemma("鳥")
    dialog = WordEditDialog(store, original)
    try:
        dialog._reading_edit.setText("とり")
        dialog._btn_save.click()
        QApplication.processEvents()
        row = store.get_by_lemma("鳥")
        assert row["reading"] == "とり"
        assert row["explanation"] == original["explanation"]
        assert row["manual_edited"] == original["manual_edited"]
        assert row["refine_policy_updated_at"] == original["refine_policy_updated_at"]
    finally:
        dialog.close()
        QApplication.processEvents()


def test_watch_captures_under_overlapping_overlay_and_restores_it(review_window):
    from PySide6.QtCore import QRect

    from main import Bridge, CaptureCoordinator
    from ui.overlay import Overlay

    overlay = Overlay()
    target = QRect(20, 20, 150, 80)
    overlay._last_anchor_rect = target
    overlay.setGeometry(target)
    overlay.show()
    captured = Mock(side_effect=lambda rect: (overlay.isVisible(), rect))

    def capture(rect):
        visible, _ = captured(rect)
        assert not visible

    coordinator = CaptureCoordinator(overlay, Mock(), None, Bridge(), capture_rect_fn=capture)
    try:
        overlay.toggle_auto_watch(True)
        assert not coordinator.poll_watch_region()
        captured.assert_called_once_with(target)
        assert overlay.isVisible()
        assert coordinator.auto_watch_enabled
    finally:
        overlay.close()


def test_batch_refine_timeout_stops_remaining_chunks_and_reports_it(review_window, monkeypatch):
    from llm.backend import OpenAIExplainer

    window, store, _, finish = review_window
    explainer = OpenAIExplainer("test-key")
    request = Mock(side_effect=TimeoutError("request timed out"))
    monkeypatch.setattr(explainer, "_call_text_llm", request)
    window._explainer = explainer
    for i in range(25):
        store.save(Saved(lemma=str(i), surface=str(i)))
    window.start_auto_refine()
    finish()
    assert request.call_count == 1
    assert "timed out" in window._refine_status.text()


def test_invalid_hotkey_fallback_does_not_override_valid_configuration():
    from main import _build_safe_hotkeys

    capture, quit_app = Mock(), Mock()
    hotkeys = _build_safe_hotkeys([
        ("QUIT_HOTKEY", "broken++", "<alt>+x", quit_app),
        ("CAPTURE_HOTKEY", "x+<alt>", "<alt>+c", capture),
    ])
    assert hotkeys == {"x+<alt>": capture}


def test_windows_tts_replaces_previous_process_without_console(monkeypatch):
    from review import study

    started, stopped, finished = (threading.Event() for _ in range(3))
    first, second = Mock(), Mock()
    first.poll.return_value = None
    first.terminate.side_effect = stopped.set
    second.communicate.side_effect = lambda *args, **kwargs: finished.set()

    def wait_for_stop(*args, **kwargs):
        started.set()
        stopped.wait(2)

    first.communicate.side_effect = wait_for_stop
    popen = Mock(side_effect=[first, second])
    monkeypatch.setattr(study.subprocess, "Popen", popen)
    monkeypatch.setattr(study.sys, "platform", "win32")
    assert study.speak_japanese("古い")
    assert started.wait(1)
    assert study.speak_japanese("新しい")
    assert finished.wait(1)
    first.terminate.assert_called_once()
    assert popen.call_args.kwargs["creationflags"] == study.subprocess.CREATE_NO_WINDOW


def test_empty_vision_image_never_reaches_openai(monkeypatch):
    from PIL import Image

    from llm import backend
    from ocr import vision

    request = Mock(side_effect=AssertionError("image must not be sent"))
    monkeypatch.setattr(backend, "_open_openai_request", request)
    monkeypatch.setattr(vision, "post_openai_chat", request)
    image = Image.new("RGB", (0, 10))
    client = backend.OpenAIExplainer("test-key")
    assert client.analyze_image(image) == backend.SceneAnalysis()
    assert client.analyze_image_stream(image, on_partial=Mock()) == backend.SceneAnalysis()
    assert vision.OpenAIVisionOcr("test-key").ocr(image) == ""
    request.assert_not_called()


def test_overlay_does_not_start_refine_while_detail_is_in_flight(review_window, monkeypatch):
    from ui.overlay import Overlay

    _, store, explainer, _ = review_window
    saved = Saved(lemma="鳥", surface="鳥", context="鳥が飛ぶ")
    store.save(saved)
    overlay = Overlay(explainer=explainer, vocab=store)
    worker = Mock()
    monkeypatch.setattr("ui.overlay.threading.Thread", worker)
    try:
        overlay._inflight_keys.add(f"{saved.lemma}|{saved.context}")
        overlay._maybe_auto_refine_saved(saved)
        worker.assert_not_called()
    finally:
        overlay.close()


def test_chip_mouse_drag_selects_range_once(review_window, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from morph.tokenizer import Morpheme
    from ui.overlay import Overlay

    overlay = Overlay()
    opened = Mock()
    monkeypatch.setattr(overlay, "_open_detail_for_morph", opened)
    try:
        overlay.show_result(
            "青い鳥",
            [Morpheme("青い", "青い", "あおい", "形容詞"), Morpheme("鳥", "鳥", "とり", "名詞")],
            None,
        )
        QApplication.processEvents()
        first, last = overlay._chips
        finish = first.mapFromGlobal(last.mapToGlobal(last.rect().center()))
        QTest.mousePress(first, Qt.MouseButton.LeftButton, pos=first.rect().center())
        QTest.mouseMove(first, pos=finish)
        QTest.mouseRelease(first, Qt.MouseButton.LeftButton, pos=finish)
        opened.assert_called_once()
        assert opened.call_args.args[0].surface == "青い鳥"
    finally:
        overlay.close()


def test_overlay_detail_cache_evicts_old_entries(review_window):
    from ui.overlay import Overlay

    overlay = Overlay()
    try:
        for i in range(257):
            overlay._on_llm_done(str(i), "뜻", True)
        assert overlay._llm_cache.get("0") is None
        assert overlay._llm_cache.get("256") == "뜻"
    finally:
        overlay.close()
