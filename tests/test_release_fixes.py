"""최종 릴리즈 전 결함 수정 회귀 테스트 (P0 / P1)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

from dictionary.lookup import Dictionary
from morph.tokenizer import Morpheme
from ui.overlay import Overlay


class ChipDragReplacementTests(unittest.TestCase):
    def test_show_result_cancels_drag_before_replacing_chips(self) -> None:
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        app = QApplication.instance() or QApplication([])
        rect = QRect(100, 100, 240, 80)
        original = [Morpheme(word, word, "", "noun") for word in ("alpha", "beta")]
        replacement = [Morpheme(word, word, "", "noun") for word in ("gamma", "delta")]

        for count in (1, 2):
            with self.subTest(replacement_count=count):
                overlay = Overlay()
                try:
                    overlay._open_detail_for_morph = MagicMock()
                    overlay.show_result("alpha beta", original, rect)
                    app.processEvents()
                    old_chip = overlay._chips[1]
                    QTest.mousePress(old_chip, Qt.MouseButton.LeftButton)
                    self.assertTrue(overlay._drag_selecting)
                    self.assertEqual(overlay._drag_anchor_idx, 1)

                    overlay.show_result("gamma delta" if count == 2 else "gamma", replacement[:count], rect)
                    drag_state = (overlay._drag_selecting, overlay._drag_anchor_idx)
                    outside = QPoint(-1000, -1000)
                    old_chip.dragged.emit(outside)
                    old_chip.released.emit(outside)
                    overlay._open_detail_for_morph.assert_not_called()
                    self.assertEqual(overlay._selected_idx, -1)
                    self.assertEqual(drag_state, (False, -1))
                    self.assertFalse(overlay._drag_selecting)
                    self.assertEqual(overlay._drag_anchor_idx, -1)

                    app.processEvents()
                    first = overlay._chips[0]
                    QTest.mouseClick(first, Qt.MouseButton.LeftButton)
                    overlay._open_detail_for_morph.assert_called_once_with(replacement[0])
                    self.assertEqual(overlay._selected_idx, 0)

                    if count == 2:
                        overlay._open_detail_for_morph.reset_mock()
                        second = overlay._chips[1]
                        QTest.mousePress(second, Qt.MouseButton.LeftButton)
                        first_center = first.mapToGlobal(first.rect().center())
                        second.dragged.emit(first_center)
                        second.released.emit(first_center)
                        overlay._open_detail_for_morph.assert_called_once()
                        phrase = overlay._open_detail_for_morph.call_args.args[0]
                        self.assertEqual(phrase.surface, "gammadelta")
                        self.assertFalse(overlay._drag_selecting)
                finally:
                    overlay.close()
                    overlay.deleteLater()
                    app.processEvents()


class AutoRefineCompletionTests(unittest.TestCase):
    def test_other_context_requests_detail_while_auto_refine_is_pending(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        morph = Morpheme("word", "word", "", "noun")
        rect = QRect(100, 100, 240, 80)
        first, second = "first sentence", "second sentence"
        detail_key = f"word|{second}"
        for result in ("", "[핵심] First explanation"):
            with self.subTest(result=result):
                vocab = MagicMock()
                vocab.get_by_lemma.return_value = {
                    "manual_edited": 0, "explanation": "", "jlpt": "",
                }
                overlay = Overlay(explainer=MagicMock(), vocab=vocab)
                try:
                    with patch("ui.overlay.threading.Thread") as thread:
                        saved = SimpleNamespace(lemma="word", context=first)
                        overlay._maybe_auto_refine_saved(saved)
                        self.assertEqual(thread.call_count, 1)
                        self.assertEqual(thread.call_args.kwargs["target"], overlay._auto_refine_worker)

                        overlay.show_result(first, [morph], rect)
                        overlay._on_chip_clicked(morph)
                        app.processEvents()
                        self.assertIn("AI 정제 진행 중", overlay._d_llm.text())
                        self.assertEqual(thread.call_count, 1)

                        overlay.show_result(second, [morph], rect)
                        overlay._on_chip_clicked(morph)
                        overlay._on_chip_clicked(morph)
                        app.processEvents()
                        self.assertEqual(thread.call_count, 2)
                        self.assertEqual(thread.call_args.kwargs["target"], overlay._llm_worker)
                        self.assertEqual(thread.call_args.kwargs["args"], (detail_key, "word", second))
                        loading_text = overlay._d_llm.text()
                        self.assertIn("문맥 설명 생성 중", loading_text)

                        overlay._refine_sig.done.emit("word", first, "N5" if result else "", result)
                        app.processEvents()
                        self.assertEqual(overlay._d_llm.text(), loading_text)

                        overlay._llm_sig.done.emit(detail_key, "Second explanation", True)
                        app.processEvents()
                        self.assertEqual(overlay._d_llm.text(), "Second explanation")
                finally:
                    overlay.close()
                    app.processEvents()

    def test_empty_result_only_renders_for_matching_context(self) -> None:
        from types import SimpleNamespace

        app = getattr(QApplication, "instance", lambda: None)() or QApplication([])
        overlay = Overlay()
        try:
            overlay._current_saved = SimpleNamespace(
                lemma="word", context="current sentence", explanation="Saved explanation",
            )
            overlay._refining_contexts["word"] = "previous sentence"
            overlay._panel.isVisible = MagicMock(return_value=True)
            overlay._render_detail_text = MagicMock()
            app.processEvents()

            overlay._on_auto_refine_done("word", "previous sentence", "", "")

            self.assertNotIn("word", overlay._refining_contexts)
            overlay._render_detail_text.assert_not_called()

            overlay._refining_contexts["word"] = "current sentence"
            overlay._on_auto_refine_done("word", "previous sentence", "", "")
            self.assertEqual(overlay._refining_contexts["word"], "current sentence")

            overlay._on_auto_refine_done("word", "current sentence", "", "")
            self.assertNotIn("word", overlay._refining_contexts)
            overlay._render_detail_text.assert_called_once_with(
                "Saved explanation", overlay._active_kanji_fallback,
            )
        finally:
            overlay.close()
            app.processEvents()


class P0ReleaseFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_p0_1_dictionary_without_jamdict_db_still_returns_korean_huneum(self) -> None:
        from jamdict import Jamdict

        missing_jam = Jamdict(db_file="C:/nonexistent/jamdict.db", auto_config=False)
        d = Dictionary(jam=missing_jam)
        self.assertFalse(d.available())
        self.assertTrue(d.has_hanja_kr())
        info = d.kanji_info("裏")
        self.assertIsNotNone(info)
        self.assertEqual(info["kr_huneum"], "속 리")
        self.assertEqual(d.lookup_word("裏切り"), "")

        # jamdict 조회 중 런타임 예외가 나도 내장 한국어 훈음은 버리지 않고 반환
        broken_jam = MagicMock()
        broken_jam.db_file = ":memory:"
        broken_jam.ready = True
        broken_jam.get_char.side_effect = RuntimeError("db locked")
        d2 = Dictionary(jam=broken_jam)
        self.assertTrue(d2.available())
        info2 = d2.kanji_info("裏")
        self.assertIsNotNone(info2)
        self.assertEqual(info2["kr_huneum"], "속 리")

    def test_p0_2_auto_watch_prevents_self_capture_and_disables_on_close(self) -> None:
        from unittest.mock import patch

        from main import Bridge, CaptureCoordinator

        img = Image.new("RGB", (240, 80), (20, 24, 34))
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 15, 220, 35], fill=(240, 240, 240))
        draw.rectangle([10, 45, 180, 65], fill=(200, 210, 230))

        rect = QRect(100, 100, 240, 80)
        ov = Overlay()
        ov.show_result(
            "テスト",
            [Morpheme(surface="テスト", lemma="テスト", reading="てすと", pos="名詞")],
            rect,
            translation="테스트",
        )
        capture_calls = 0

        def _fake_capture(target):
            nonlocal capture_calls
            self.assertFalse(ov.isVisible() and ov.geometry().intersects(target))
            capture_calls += 1
            return img, target

        coord = CaptureCoordinator(
            ov, MagicMock(), None, Bridge(), capture_rect_fn=_fake_capture
        )
        # 1) 직전 캡처 직후 자동 감시 켜면 동일 프레임 중복 캡처 스킵
        with patch("main.threading.Thread"), patch("main.QApplication.processEvents"):
            coord._start_analysis(img, rect)
            coord.busy = False
            ov.move(100, 300)  # 겹치지 않는 위치
            ov.toggle_auto_watch(True)
            self.assertTrue(coord.auto_watch_enabled)
            self.assertFalse(coord.poll_watch_region())

        # 2) 오버레이가 감시 영역과 겹쳐도 잠시 숨겨 자기 자신을 캡처하지 않음
        ov.setGeometry(QRect(90, 90, 300, 120))
        coord._last_watch_dhash = None
        before = capture_calls
        with patch("main.threading.Thread"):
            self.assertTrue(coord.poll_watch_region())
        self.assertEqual(capture_calls, before + 1)

        # 3) 오버레이 닫기 시 자동 감시 자동 해제
        ov._on_close_clicked()
        self.assertFalse(ov._auto_watch)
        self.assertFalse(coord.auto_watch_enabled)
        ov.close()

    def test_p0_3_shutdown_cancels_region_selector_and_cleans_resources(self) -> None:
        from PySide6.QtCore import QTimer

        from capture import region_select
        from main import _shutdown_resources

        sel = region_select.RegionSelector()
        region_select._active_selector = sel
        watch_timer = MagicMock()
        listener = MagicMock()
        tray = MagicMock()
        overlay = MagicMock()
        review_win = MagicMock()
        review_win._session = MagicMock()
        vocab = MagicMock()
        explainer = MagicMock()

        def _trigger_shutdown() -> None:
            _shutdown_resources(
                cancel_selection_fn=region_select.cancel_active_selection,
                watch_timer=watch_timer,
                listener=listener,
                tray=tray,
                overlay=overlay,
                review_window=review_win,
                vocab=vocab,
                explainer=explainer,
            )

        QTimer.singleShot(30, _trigger_shutdown)
        try:
            res = sel.get_selection()
        finally:
            region_select._active_selector = None

        self.assertIsNone(res)
        watch_timer.stop.assert_called_once()
        listener.stop.assert_called_once()
        tray.hide.assert_called_once()
        overlay._on_close_clicked.assert_called_once()
        review_win.stop_refine.assert_called_once()
        review_win._session.close.assert_called_once()
        review_win.close.assert_called_once()
        vocab.close.assert_called_once()
        explainer.close.assert_called_once()

    def test_p0_4_resave_preserves_manual_edit_and_structured_explanation(self) -> None:
        from review.store import Saved, VocabStore

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                store.save(
                    Saved(
                        lemma="約束",
                        surface="約束",
                        reading="やくそく",
                        explanation="약속",
                        context="約束を守る。",
                    )
                )
                row_id = store.get_by_lemma("約束")["id"]
                # 1) 사용자가 수동으로 편집한 설명은 재저장 시 덮어쓰지 않음
                store.update_word(row_id, explanation="내 메모: 중요한 약속")
                store.save(
                    Saved(
                        lemma="約束",
                        surface="約束",
                        reading="やくそく",
                        explanation="[핵심] 새 LLM 설명",
                        context="新しい約束だ。",
                    )
                )
                after = store.get_by_lemma("約束")
                self.assertEqual(after["explanation"], "내 메모: 중요한 약속")
                self.assertEqual(after["seen_count"], 2)
                self.assertIn("新しい約束だ。", after["context"])

                # 2) 구조화 정제된 설명은 비구조화 1줄 요약으로 강등되지 않음
                store.save(
                    Saved(
                        lemma="裏切り",
                        surface="裏切り",
                        reading="うらぎり",
                        explanation="[핵심] 배신\n[문맥] 동료를 버림",
                        jlpt="N1",
                    )
                )
                store.save(
                    Saved(
                        lemma="裏切り",
                        surface="裏切り",
                        reading="うらぎり",
                        explanation="배신",
                    )
                )
                after2 = store.get_by_lemma("裏切り")
                self.assertEqual(after2["explanation"], "[핵심] 배신\n[문맥] 동료를 버림")
            finally:
                store.close()

    def test_p0_5_jlpt_other_filter_includes_empty_and_unrefined_includes_unstructured(self) -> None:
        from review.store import Saved, VocabStore

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                store.save(Saved(lemma="猫", surface="猫", reading="ねこ", explanation="고양이"))
                store.save(Saved(lemma="犬", surface="犬", reading="いぬ", explanation="개", jlpt="N5"))
                store.save(
                    Saved(
                        lemma="鳥",
                        surface="鳥",
                        reading="とり",
                        explanation="[핵심] 새",
                        jlpt="N5",
                    )
                )
                # 1) 기타 탭은 빈 jlpt(미정제) 카드도 포함해야 함
                other_all = store.all(jlpt_filter="기타")
                self.assertEqual([r["lemma"] for r in other_all], ["猫"])
                other_search = store.search("고양이", jlpt_filter="기타")
                self.assertEqual([r["lemma"] for r in other_search], ["猫"])

                # 2) JLPT는 있지만 비구조화 1줄 설명인 '犬'도 미정제 목록에 포함, 구조화 완료 '鳥'는 제외
                unrefined_lemmas = {r["lemma"] for r in store.get_unrefined_words()}
                self.assertEqual(unrefined_lemmas, {"猫", "犬"})

                # 3) 수동 편집된 단어는 미정제 목록에서 제외
                dog_id = store.get_by_lemma("犬")["id"]
                store.update_word(dog_id, explanation="강아지 (내 메모)")
                unrefined_after = {r["lemma"] for r in store.get_unrefined_words()}
                self.assertEqual(unrefined_after, {"猫"})
            finally:
                store.close()


class P1ReleaseFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_p1_1_cancellation_stops_stream_and_blocks_paid_fallback_and_cascading_timeout(self) -> None:
        import sys
        import types
        from unittest.mock import patch

        from llm.backend import GeminiExplainer, GeminiFallbackExplainer

        # 1) 스트리밍 중 취소 시 루프 즉시 중단 + analyze_image 폴백 미호출
        cancelled = {"v": False}
        chunks_yielded = []
        stream_closed = {"v": False}

        class _Chunk:
            def __init__(self, text: str):
                self.text = text

        class _FakeStream:
            def __iter__(self):
                chunks_yielded.append(1)
                yield _Chunk('{"sentence":"最初"')
                cancelled["v"] = True
                chunks_yielded.append(2)
                yield _Chunk(',"translation":"처음"}')
                chunks_yielded.append(3)
                yield _Chunk("should-not-read")

            def close(self):
                stream_closed["v"] = True

        google_mod = types.ModuleType("google")
        genai_mod = types.ModuleType("google.genai")
        types_mod = types.ModuleType("google.genai.types")
        types_mod.HttpOptions = lambda **kw: kw
        types_mod.GenerateContentConfig = lambda **kw: kw
        types_mod.Part = types.SimpleNamespace(from_bytes=lambda **kw: kw)
        gen_calls = {"n": 0}

        class _Models:
            def generate_content(self, **_kw):
                gen_calls["n"] += 1
                raise TimeoutError("timed out")

            def generate_content_stream(self, **_kw):
                return _FakeStream()

        genai_mod.Client = lambda **_kw: types.SimpleNamespace(models=_Models())
        genai_mod.types = types_mod
        google_mod.genai = genai_mod

        img = Image.new("RGB", (32, 32), "white")
        with patch.dict(
            sys.modules,
            {"google": google_mod, "google.genai": genai_mod, "google.genai.types": types_mod},
        ):
            expl = GeminiExplainer(api_key="free-key", model="m")
            scene = expl.analyze_image_stream(img, is_cancelled=lambda: cancelled["v"])
            self.assertEqual(scene.sentence, "")
            self.assertTrue(stream_closed["v"])
            self.assertEqual(gen_calls["n"], 0)
            self.assertEqual(chunks_yielded, [1, 2])

            # 2) 타임아웃 시 json_mode=False 로 연쇄 2차 재호출하지 않음
            with self.assertRaises(TimeoutError):
                expl.analyze_image(img)
            self.assertEqual(gen_calls["n"], 1)

        # 3) 무료키 실패 시점에 이미 취소되었으면 유료키로 전환하지 않음
        free = MagicMock()
        paid = MagicMock()
        cancel_flag = {"v": False}

        def _fail_after_cancel(*_args, **_kwargs):
            cancel_flag["v"] = True
            raise RuntimeError("429 RESOURCE_EXHAUSTED")

        free.analyze_image_stream.side_effect = _fail_after_cancel
        fb = GeminiFallbackExplainer(free, paid)
        with self.assertRaises(RuntimeError):
            fb.analyze_image_stream(img, is_cancelled=lambda: cancel_flag["v"])
        paid.analyze_image_stream.assert_not_called()

    def test_p1_2_invalid_hotkeys_and_blank_vision_timeout_fallback_safely(self) -> None:
        import sys
        import types
        from unittest.mock import patch

        from main import _build_safe_hotkeys
        from ocr.vision import GeminiVisionOcr

        cb1, cb2, cb3, cb4, esc = (lambda: 1, lambda: 2, lambda: 3, lambda: 4, lambda: 5)
        hotkeys = _build_safe_hotkeys(
            [
                ("CAPTURE_HOTKEY", "", "<alt>+c", cb1),
                ("RECAPTURE_HOTKEY", "invalid++key", "<alt>+r", cb2),
                ("REVIEW_HOTKEY", "<alt>+v", "<alt>+v", cb3),
                ("QUIT_HOTKEY", "<alt>+x", "<alt>+x", cb4),
            ],
            escape_cb=esc,
        )
        self.assertIn("<alt>+c", hotkeys)
        self.assertIn("<alt>+r", hotkeys)
        self.assertIn("<esc>", hotkeys)

        # 빈 문자열/비정수 GEMINI_VISION_TIMEOUT_MS 에서도 크래시하지 않고 기본값 사용
        captured = {}
        google_mod = types.ModuleType("google")
        genai_mod = types.ModuleType("google.genai")
        types_mod = types.ModuleType("google.genai.types")
        types_mod.HttpOptions = lambda **kw: captured.setdefault("http_options", kw)
        genai_mod.Client = lambda **kw: types.SimpleNamespace(models=MagicMock())
        genai_mod.types = types_mod
        google_mod.genai = genai_mod

        with (
            patch.dict(os.environ, {"GEMINI_VISION_TIMEOUT_MS": ""}),
            patch.dict(
                sys.modules,
                {"google": google_mod, "google.genai": genai_mod, "google.genai.types": types_mod},
            ),
        ):
            ocr = GeminiVisionOcr(api_key="test-key")
            self.assertIsNotNone(ocr)
            self.assertEqual(captured["http_options"]["timeout"], 30000)

    def test_p1_3_batch_refine_aborts_on_error_avoids_repeat_loop_and_restores_scroll(self) -> None:
        from review.store import Saved, VocabStore
        from review.view import ReviewWindow

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                for i in range(25):
                    store.save(
                        Saved(lemma=f"単語{i}", surface=f"単語{i}", reading=f"たんご{i}", explanation=f"뜻{i}")
                    )
                explainer = MagicMock()
                explainer.refine_words_batch.side_effect = RuntimeError("401 API_KEY_INVALID")

                win = ReviewWindow(store, explainer=explainer)
                win.reload()
                win.start_auto_refine()
                win._refine_thread.join(timeout=2.0)
                self._app.processEvents()

                # 25개(3청크)여도 1청크 오류 시 즉시 중단
                self.assertEqual(explainer.refine_words_batch.call_count, 1)
                self.assertIn("중단", win._refine_status.text())
                self.assertIn("401", win._refine_status.text())
                self.assertFalse(win.is_refining())

                # 이후 show() 재진입 시 이미 실패한 항목만 있으면 자동 재시도하지 않음
                explainer.refine_words_batch.reset_mock()
                win._failed_refine_words = {win._refine_identity(r) for r in store.all()}
                win.show()
                self._app.processEvents()
                self.assertEqual(explainer.refine_words_batch.call_count, 0)

                # 실제 Qt 레이아웃에서 스크롤 위치 복원 확인
                sb = win._scroll_area.verticalScrollBar()
                self._app.processEvents()
                if sb.maximum() > 50:
                    sb.setValue(50)
                    win._on_refine_finished(0)
                    self._app.processEvents()
                    self.assertGreater(sb.value(), 0)
                win.close()
            finally:
                store.close()

    def test_p1_4_pagination_keeps_counts_and_filtered_rows_synced_on_delete(self) -> None:
        from review.store import Saved, VocabStore
        from review.view import PAGE_SIZE, ReviewWindow

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                total = PAGE_SIZE + 10
                for i in range(total):
                    store.save(
                        Saved(lemma=f"語{i}", surface=f"語{i}", reading=f"ご{i}", explanation=f"뜻{i}")
                    )
                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), PAGE_SIZE)
                self.assertEqual(win._count.text(), f"총 {total}개")

                first_id = win._card_widgets[0].row_id
                second_id = win._card_widgets[1].row_id
                win._delete(first_id)

                self.assertEqual(len(win._card_widgets), PAGE_SIZE - 1)
                self.assertEqual(len(win._filtered_rows), total - 1)
                self.assertEqual(win._rendered_count, PAGE_SIZE - 1)
                self.assertEqual(win._count.text(), f"총 {total - 1}개")
                self.assertIn("10개 남음", win._btn_load_more.text())

                # 인플레이스 수정 시 삭제 후에도 정확한 행을 갱신해야 함
                store.update_word(second_id, explanation="수정됨")
                self.assertTrue(win._update_card_widget_in_place(second_id))
                matched = [r for r in win._filtered_rows if r["id"] == second_id]
                self.assertEqual(len(matched), 1)
                self.assertEqual(matched[0]["explanation"], "수정됨")
                win.close()
            finally:
                store.close()

    def test_p1_5_csv_formula_protection_atomic_export_and_single_study_session(self) -> None:
        import csv
        from unittest.mock import patch

        from review.store import Saved, VocabStore
        from review.view import ReviewWindow

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                store.save(
                    Saved(
                        lemma="式",
                        surface="式",
                        reading="しき",
                        explanation="=CMD|' /C calc'!A0",
                        context="+1+1",
                    )
                )
                csv_path = Path(tmpdir) / "vocab.csv"
                store.export_csv(csv_path)
                with open(csv_path, encoding="utf-8-sig", newline="") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(rows[0]["explanation"], "'=CMD|' /C calc'!A0")
                self.assertEqual(rows[0]["context"], "'+1+1")

                # 2) 원자적 쓰기 실패 시 기존 파일 보존
                csv_path.write_text("KEEP_ORIGINAL", encoding="utf-8")
                with (
                    patch("review.store.csv.writer", side_effect=OSError("disk full")),
                    self.assertRaises(OSError),
                ):
                    store.export_csv(csv_path)
                self.assertEqual(csv_path.read_text(encoding="utf-8"), "KEEP_ORIGINAL")

                # 3) UI 내보내기 오류 시 크래시 없이 상태 메시지 표시 + 복습 창 중복 생성 방지
                win = ReviewWindow(store)
                with (
                    patch("review.view.QFileDialog.getSaveFileName", return_value=(str(csv_path), "")),
                    patch.object(store, "export_csv", side_effect=PermissionError("locked")),
                ):
                    win._export_csv()
                self.assertIn("내보내기 실패", win._count.text())

                win._open_study()
                first_session = win._session
                win._open_study()
                self.assertIs(win._session, first_session)
                if first_session is not None:
                    first_session.close()
                win.close()
            finally:
                store.close()

    def test_p1_6_persistent_cache_delegation_and_jlpt_normalization(self) -> None:
        from llm.backend import (
            GeminiFallbackExplainer,
            OpenAICompatExplainer,
            parse_refine_json,
            parse_scene_json,
        )

        # 1) JLPT 화이트리스트 정규화
        scene = parse_scene_json(
            '{"sentence":"猫と犬","translation":"고양이와 개","words":['
            '{"s":"猫","l":"猫","r":"ねこ","p":"名詞","m":"고양이","j":"N/A"},'
            '{"s":"犬","l":"犬","r":"いぬ","p":"名詞","m":"개","j":"N4 (초급)"}'
            "]}"
        )
        self.assertEqual(scene.morphs[0].jlpt, "")
        self.assertEqual(scene.morphs[1].jlpt, "N4")

        refined = parse_refine_json(
            '{"猫":{"jlpt":"NONE","meaning":"고양이"},"犬":{"jlpt":"N5 수준","meaning":"개"}}'
        )
        self.assertEqual(refined["猫"].jlpt, "기타")
        self.assertEqual(refined["犬"].jlpt, "N5")

        # 2) GeminiFallbackExplainer 중첩 구조에서 영속 캐시 공유 및 close()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "llm_cache.db"
            c1 = OpenAICompatExplainer(api_key="k1", model="m1")
            c2 = OpenAICompatExplainer(api_key="k2", model="m2")
            fb = GeminiFallbackExplainer(c1, c2)
            cache = fb.enable_persistent_cache(db_path)
            try:
                self.assertIs(c1._persistent_cache, cache)
                self.assertIs(c2._persistent_cache, cache)
                cache.put_text("tr:猫", "고양이")
                self.assertEqual(c2.translate("猫"), "고양이")
            finally:
                fb.close()
            self.assertIsNone(c1._persistent_cache)
            self.assertIsNone(c2._persistent_cache)

    def test_p1_7_overlay_close_event_cancels_loading_and_region_selector_handles_no_screen(self) -> None:
        from unittest.mock import patch

        from capture.region_select import RegionSelector
        from main import Bridge, CaptureCoordinator

        ov = Overlay()
        coord = CaptureCoordinator(ov, MagicMock(), None, Bridge())
        coord.busy = True
        ov.show_loading(QRect(10, 10, 200, 60))
        ov.toggle_auto_watch(True)
        self.assertTrue(coord.busy)
        self.assertTrue(coord.auto_watch_enabled)

        # Alt+F4 등으로 closeEvent 발생 시 cancelled 발행 → busy 해제 및 auto_watch 해제
        ov.close()
        self._app.processEvents()
        self.assertFalse(coord.busy)
        self.assertFalse(coord.auto_watch_enabled)
        self.assertTrue(ov._cancelled)

        # 모니터가 None인 환경에서도 RegionSelector 가 크래시하지 않고 None 반환
        with (
            patch("capture.region_select.QGuiApplication.screenAt", return_value=None),
            patch("capture.region_select.QGuiApplication.primaryScreen", return_value=None),
        ):
            sel = RegionSelector()
            self.assertIsNone(sel.get_selection())

    def test_p1_8_ocr_fallback_retries_after_transient_init_failure_but_stops_on_import_error(self) -> None:
        from ocr.fallback import OcrWithFallback

        now = [100.0]
        primary = MagicMock()
        primary.ocr.side_effect = RuntimeError("vision offline")

        # 1) 네트워크 등 일시적 초기화 실패 → 쿨다운 동안 스킵 후 복구 시 재시도 성공
        attempts = {"n": 0}
        fb_engine = MagicMock()
        fb_engine.ocr.return_value = "복구성공"

        def _transient_factory():
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ConnectionError("download interrupted")
            return fb_engine

        wrapper = OcrWithFallback(
            primary,
            _transient_factory,
            retry_sec=60.0,
            fallback_retry_sec=30.0,
            clock=lambda: now[0],
        )
        self.assertEqual(wrapper.ocr("img"), "")
        self.assertEqual(attempts["n"], 1)
        # 쿨다운 중 재호출 안 함
        now[0] += 10.0
        self.assertEqual(wrapper.ocr("img"), "")
        self.assertEqual(attempts["n"], 1)
        # 쿨다운 만료 후 재시도 성공
        now[0] += 25.0
        self.assertEqual(wrapper.ocr("img"), "복구성공")
        self.assertEqual(attempts["n"], 2)

        # 2) ImportError 등 영구 실패는 세션 내 재시도하지 않음
        perm_attempts = {"n": 0}

        def _missing_pkg_factory():
            perm_attempts["n"] += 1
            raise ModuleNotFoundError("manga_ocr")

        wrapper2 = OcrWithFallback(
            primary,
            _missing_pkg_factory,
            retry_sec=60.0,
            fallback_retry_sec=10.0,
            clock=lambda: now[0],
        )
        self.assertEqual(wrapper2.ocr("img"), "")
        now[0] += 100.0
        self.assertEqual(wrapper2.ocr("img"), "")
        self.assertEqual(perm_attempts["n"], 1)

    def test_p1_9_setup_jamdict_db_verifies_integrity_sha256_timeout_and_atomic_replace(self) -> None:
        import hashlib
        import io
        import json
        import lzma
        import sqlite3
        import tarfile
        from unittest.mock import patch

        from tools import setup_jamdict_db

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            # 1) 손상된 기존 DB는 크기와 무관하게 정상으로 오인하지 않음
            corrupt_db = tmp / "jamdict.db"
            corrupt_db.write_bytes(b"NOT A SQLITE DB" * 100)
            self.assertFalse(setup_jamdict_db.verify_jamdict_db(corrupt_db))

            # 정상 미니 SQLite DB 생성 → .xz → .tar.gz sdist 패키지 구성
            src_db = tmp / "src.db"
            conn = sqlite3.connect(str(src_db))
            conn.execute("CREATE TABLE character (literal TEXT)")
            conn.execute("INSERT INTO character VALUES ('裏')")
            conn.executescript("""
                CREATE TABLE Entry (id INTEGER); INSERT INTO Entry VALUES (1);
                CREATE TABLE Kana (reading TEXT); INSERT INTO Kana VALUES ('うら');
                CREATE TABLE SenseGloss (gloss TEXT); INSERT INTO SenseGloss VALUES ('reverse');
            """)
            conn.commit()
            conn.close()

            xz_bytes = lzma.compress(src_db.read_bytes())
            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tar:
                info = tarfile.TarInfo("jamdict-data-1.5/jamdict_data/jamdict.db.xz")
                info.size = len(xz_bytes)
                tar.addfile(info, io.BytesIO(xz_bytes))
            sdist_bytes = tar_buf.getvalue()
            good_sha = hashlib.sha256(sdist_bytes).hexdigest()

            # 2) SHA-256 불일치 시 즉시 차단 + 기존 파일 미훼손
            with (
                patch.object(setup_jamdict_db, "_fetch_bytes", return_value=sdist_bytes),
                self.assertRaises(ValueError),
            ):
                setup_jamdict_db.download_and_verify_sdist(
                    "https://example.com/a.tar.gz", expected_sha256="0" * 64
                )

            # 3) 손상된 기존 파일을 정상 sdist로 원자적 교체 + 타임아웃 인자 전달 확인
            meta_json = json.dumps(
                {
                    "urls": [
                        {
                            "packagetype": "sdist",
                            "url": "https://example.com/jamdict-data-1.5.tar.gz",
                            "digests": {"sha256": good_sha},
                        }
                    ]
                }
            ).encode("utf-8")
            seen_timeouts: list[float] = []

            def _fake_fetch(url: str, *, timeout: float) -> bytes:
                seen_timeouts.append(timeout)
                return meta_json if url.endswith("/json") else sdist_bytes

            with patch.object(setup_jamdict_db, "_fetch_bytes", side_effect=_fake_fetch):
                installed = setup_jamdict_db.install_jamdict_db(
                    corrupt_db, meta_timeout=15.0, download_timeout=45.0
                )
            self.assertEqual(installed, corrupt_db)
            self.assertTrue(setup_jamdict_db.verify_jamdict_db(corrupt_db))
            self.assertEqual(seen_timeouts, [15.0, 45.0])
            # 임시 파일이 남아있지 않아야 함
            leftovers = list(tmp.glob(".jamdict.db.*.tmp"))
            self.assertEqual(leftovers, [])

    def test_p1_review_1_legacy_db_manual_unstructured_with_jlpt_is_protected_after_migration(
        self,
    ) -> None:
        import sqlite3

        from review.store import Saved, VocabStore

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy_with_jlpt.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE saved_words (
                  id INTEGER PRIMARY KEY,
                  lemma TEXT UNIQUE,
                  surface TEXT,
                  reading TEXT,
                  pos TEXT,
                  gloss TEXT,
                  explanation TEXT,
                  context TEXT,
                  seen_count INTEGER DEFAULT 1,
                  first_seen TEXT,
                  last_seen TEXT,
                  starred INTEGER DEFAULT 0,
                  srs_due TEXT,
                  srs_interval INTEGER DEFAULT 0,
                  srs_ease REAL DEFAULT 2.5,
                  srs_reps INTEGER DEFAULT 0,
                  srs_lapses INTEGER DEFAULT 0,
                  jlpt TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('約束', '約束', '내가 직접 쓴 약속 메모', 'N3')"
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('猫', '猫', '', '')"
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('裏切り', '裏切り', '[핵심] 배신', 'N1')"
            )
            conn.commit()
            conn.close()

            store = VocabStore(db_path)
            try:
                # 1) 마이그레이션 후 구버전 기존 행('約束', 비워 둔 '猫', '裏切り')은 자동 정제 대상에서 제외
                unrefined_lemmas = [r["lemma"] for r in store.get_unrefined_words()]
                self.assertEqual(unrefined_lemmas, [])

                # 2) 동일 단어 재저장 시에도 기존 설명과 JLPT 보존
                store.save(
                    Saved(
                        lemma="約束",
                        surface="約束",
                        explanation="[핵심] 덮어쓰기 시도",
                        jlpt="N1",
                    )
                )
                row = store.get_by_lemma("約束")
                self.assertEqual(row["explanation"], "내가 직접 쓴 약속 메모")
                self.assertEqual(row["jlpt"], "N3")

                # 3) 마이그레이션 이후 새로 저장된 원샷 비구조화+JLPT 단어는 정상적으로 정제 대상에 포함
                store.save(Saved(lemma="犬", surface="犬", explanation="개", jlpt="N5"))
                self.assertEqual(
                    {r["lemma"] for r in store.get_unrefined_words()},
                    {"犬"},
                )
            finally:
                store.close()

    def test_p1_review_2_resave_protects_followup_auto_refine_and_cleared_manual_explanation(
        self,
    ) -> None:
        from review.store import Saved, VocabStore

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                # 1) 이미 구조화 + JLPT가 있는 단어를 한 줄 요약으로 재저장해도 후속 자동 정제가 덮어쓰지 않음
                store.save(
                    Saved(
                        lemma="裏切り",
                        surface="裏切り",
                        reading="うらぎり",
                        explanation="[핵심] 배신\n[문맥] 동료를 버림",
                        jlpt="N1",
                        context="裏切りは許さない。",
                    )
                )
                explainer = MagicMock()
                explainer.refine_words_batch.return_value = {
                    "裏切り": MagicMock(jlpt="N2", formatted_explanation="[핵심] 교체됨")
                }
                ov = Overlay(dictionary=None, explainer=explainer, vocab=store)
                ov._commit_save(
                    Saved(
                        lemma="裏切り",
                        surface="裏切り",
                        reading="うらぎり",
                        explanation="배신",
                        jlpt="",
                        context="新しい文脈。",
                    ),
                    announce=False,
                )
                explainer.refine_words_batch.assert_not_called()
                row = store.get_by_lemma("裏切り")
                self.assertEqual(row["explanation"], "[핵심] 배신\n[문맥] 동료를 버림")
                self.assertEqual(row["jlpt"], "N1")
                ov.close()

                # 2) 사용자가 직접 비운 설명("")은 재저장으로 다시 채워지지 않음
                store.save(Saved(lemma="約束", surface="約束", explanation="초기 설명"))
                row_id = store.get_by_lemma("約束")["id"]
                store.update_word(row_id, explanation="")
                store.save(Saved(lemma="約束", surface="約束", explanation="새 한 줄 요약"))
                after = store.get_by_lemma("約束")
                self.assertEqual(after["explanation"], "")
            finally:
                store.close()

    def test_p1_review_3_readonly_persistent_cache_write_error_does_not_trigger_paid_fallback(
        self,
    ) -> None:
        import sqlite3
        from unittest.mock import patch

        from llm.backend import GeminiFallbackExplainer, OpenAICompatExplainer

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ro_cache.db"
            free = OpenAICompatExplainer(api_key="free-key", model="m-free")
            paid = MagicMock()
            fb = GeminiFallbackExplainer(free, paid)
            cache = fb.enable_persistent_cache(db_path)
            try:
                # 캐시 SQLite 연결을 읽기 전용으로 교체해 쓰기 오류(OperationalError) 재현
                cache._conn.close()
                ro_uri = f"{db_path.resolve().as_uri()}?mode=ro"
                cache._conn = sqlite3.connect(ro_uri, uri=True, check_same_thread=False)
                cache._conn.row_factory = sqlite3.Row

                with patch("llm.backend.post_openai_chat", return_value="고양이"):
                    tr = fb.translate("猫")
                self.assertEqual(tr, "고양이")
                paid.translate.assert_not_called()

                img = Image.new("RGB", (32, 32), "white")
                scene_json = '{"sentence":"猫だ","translation":"고양이다","words":[]}'
                with patch("llm.backend.post_openai_chat", return_value=scene_json):
                    scene = fb.analyze_image(img)
                self.assertEqual(scene.sentence, "猫だ")
                self.assertEqual(scene.translation, "고양이다")
                paid.analyze_image.assert_not_called()
            finally:
                fb.close()

    def test_p1_review_4_openai_non_streaming_vision_does_not_retry_http_400_after_cancel(
        self,
    ) -> None:
        import urllib.error
        from unittest.mock import patch

        from llm.backend import OpenAICompatExplainer

        expl = OpenAICompatExplainer(api_key="test-key", model="m")
        img = Image.new("RGB", (32, 32), "white")
        cancelled = {"v": False}
        calls = {"n": 0}

        def _fake_post(_url, _key, _payload, _timeout):
            calls["n"] += 1
            cancelled["v"] = True
            raise urllib.error.HTTPError(
                "https://api.openai.com/v1/chat/completions",
                400,
                "Bad Request",
                hdrs=None,
                fp=None,
            )

        with patch("llm.backend.post_openai_chat", side_effect=_fake_post):
            scene = expl.analyze_image(img, is_cancelled=lambda: cancelled["v"])

        self.assertEqual(calls["n"], 1)
        self.assertEqual(scene.sentence, "")

    def test_p1_review_5_upgrade_paths_protect_ungraded_and_intermediate_manual_explanations(
        self,
    ) -> None:
        import sqlite3

        from review.store import Saved, VocabStore

        with tempfile.TemporaryDirectory() as tmpdir:
            # 경로 A: 2f2d10c (manual_edited 열 없음, user_version=0) -> HEAD
            db_a = Path(tmpdir) / "from_2f2d10c.db"
            conn = sqlite3.connect(str(db_a))
            conn.execute(
                """
                CREATE TABLE saved_words (
                  id INTEGER PRIMARY KEY,
                  lemma TEXT UNIQUE,
                  surface TEXT,
                  reading TEXT,
                  pos TEXT,
                  gloss TEXT,
                  explanation TEXT,
                  context TEXT,
                  seen_count INTEGER DEFAULT 1,
                  first_seen TEXT,
                  last_seen TEXT,
                  starred INTEGER DEFAULT 0,
                  srs_due TEXT,
                  srs_interval INTEGER DEFAULT 0,
                  srs_ease REAL DEFAULT 2.5,
                  srs_reps INTEGER DEFAULT 0,
                  srs_lapses INTEGER DEFAULT 0,
                  jlpt TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('約束', '約束', '내가 직접 쓴 무등급 설명', '')"
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('空', '空', '', '')"
            )
            conn.commit()
            conn.close()

            store_a = VocabStore(db_a)
            try:
                self.assertEqual(store_a.get_unrefined_words(), [])
                orig_a = store_a.get_by_lemma("約束")
                self.assertFalse(
                    store_a.update_refined_if_unchanged(orig_a, "N3", "[핵심] 덮어쓰기")
                )
                self.assertEqual(
                    store_a.get_by_lemma("約束")["explanation"], "내가 직접 쓴 무등급 설명"
                )
            finally:
                store_a.close()

            # 경로 B: 2d2143d 경유 (manual_edited 열은 이미 존재·값 0, user_version=0) -> HEAD
            db_b = Path(tmpdir) / "from_2d2143d.db"
            conn = sqlite3.connect(str(db_b))
            conn.execute(
                """
                CREATE TABLE saved_words (
                  id INTEGER PRIMARY KEY,
                  lemma TEXT UNIQUE,
                  surface TEXT,
                  reading TEXT,
                  pos TEXT,
                  gloss TEXT,
                  explanation TEXT,
                  context TEXT,
                  seen_count INTEGER DEFAULT 1,
                  first_seen TEXT,
                  last_seen TEXT,
                  starred INTEGER DEFAULT 0,
                  srs_due TEXT,
                  srs_interval INTEGER DEFAULT 0,
                  srs_ease REAL DEFAULT 2.5,
                  srs_reps INTEGER DEFAULT 0,
                  srs_lapses INTEGER DEFAULT 0,
                  jlpt TEXT DEFAULT '',
                  manual_edited INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt, manual_edited) "
                "VALUES ('約束', '約束', '직접 쓴 N3 메모', 'N3', 0)"
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt, manual_edited) "
                "VALUES ('無印', '無印', '직접 쓴 무등급 메모', '', 0)"
            )
            conn.commit()
            conn.close()

            store_b = VocabStore(db_b)
            try:
                self.assertEqual(store_b.get_unrefined_words(), [])
                for lemma in ("約束", "無印"):
                    orig = store_b.get_by_lemma(lemma)
                    self.assertFalse(
                        store_b.update_refined_if_unchanged(orig, "N1", "[핵심] 덮어쓰기")
                    )
                # 마이그레이션 완료 후 새로 저장된 원샷 비구조화 단어는 정상적으로 정제 대상에 포함
                store_b.save(Saved(lemma="犬", surface="犬", explanation="개", jlpt="N5"))
                self.assertEqual([r["lemma"] for r in store_b.get_unrefined_words()], ["犬"])
            finally:
                store_b.close()

            # 멱등 재오픈 시 새로 저장된 '犬'이 수동 편집으로 오분류되지 않아야 함
            store_b2 = VocabStore(db_b)
            try:
                self.assertEqual([r["lemma"] for r in store_b2.get_unrefined_words()], ["犬"])
            finally:
                store_b2.close()

    def test_p1_review_6_cancelled_gemini_vision_ocr_does_not_call_paid_key_or_local_fallback(
        self,
    ) -> None:
        from main import _analyze_capture
        from ocr.fallback import OcrWithFallback
        from ocr.vision import GeminiVisionFallbackOcr

        img = Image.new("RGB", (32, 32), "white")

        # 1) 무료 OCR 요청 중 Esc 취소 후 429 발생 → 유료 OCR 호출 차단
        cancelled = {"v": False}
        free = MagicMock()
        paid = MagicMock()

        def _free_fail(_img):
            cancelled["v"] = True
            err = RuntimeError("429 RESOURCE_EXHAUSTED")
            err.code = 429
            raise err

        free.ocr.side_effect = _free_fail
        vision_fb = GeminiVisionFallbackOcr(free, paid)
        text, morphs, trans = _analyze_capture(
            img,
            vision_fb,
            explainer=None,
            one_shot=False,
            is_cancelled=lambda: cancelled["v"],
        )
        self.assertEqual((text, morphs, trans), ("", [], ""))
        paid.ocr.assert_not_called()

        # 2) 실제 build_ocr() 구조(OcrWithFallback 래핑)에서도 유료 OCR·로컬 폴백·쿨다운 오염 모두 차단
        cancelled2 = {"v": False}
        free2 = MagicMock()
        paid2 = MagicMock()
        local_factory = MagicMock()

        def _free_fail2(_img):
            cancelled2["v"] = True
            err = RuntimeError("429 RESOURCE_EXHAUSTED")
            err.code = 429
            raise err

        free2.ocr.side_effect = _free_fail2
        wrapped = OcrWithFallback(GeminiVisionFallbackOcr(free2, paid2), local_factory)
        text2, morphs2, trans2 = _analyze_capture(
            img,
            wrapped,
            explainer=None,
            one_shot=False,
            is_cancelled=lambda: cancelled2["v"],
        )
        self.assertEqual((text2, morphs2, trans2), ("", [], ""))
        paid2.ocr.assert_not_called()
        local_factory.assert_not_called()
        self.assertEqual(wrapped._primary_blocked_until, 0.0)

        # 3) 사전 취소 상태에서는 무료/유료 모두 호출하지 않음
        free3 = MagicMock()
        paid3 = MagicMock()
        vision_fb3 = GeminiVisionFallbackOcr(free3, paid3)
        self.assertEqual(vision_fb3.ocr(img, is_cancelled=lambda: True), "")
        free3.ocr.assert_not_called()
        paid3.ocr.assert_not_called()

    def test_p1_review_7_legacy_structured_ungraded_and_cleared_explanations_are_protected(
        self,
    ) -> None:
        import sqlite3

        from review.store import Saved, VocabStore

        with tempfile.TemporaryDirectory() as tmpdir:
            # 2f2d10c 스키마(manual_edited 열 없음, user_version=0)로 임시 DB 생성
            db_path = Path(tmpdir) / "legacy_2f2d10c.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE saved_words (
                  id INTEGER PRIMARY KEY,
                  lemma TEXT UNIQUE,
                  surface TEXT,
                  reading TEXT,
                  pos TEXT,
                  gloss TEXT,
                  explanation TEXT,
                  context TEXT,
                  seen_count INTEGER DEFAULT 1,
                  first_seen TEXT,
                  last_seen TEXT,
                  starred INTEGER DEFAULT 0,
                  srs_due TEXT,
                  srs_interval INTEGER DEFAULT 0,
                  srs_ease REAL DEFAULT 2.5,
                  srs_reps INTEGER DEFAULT 0,
                  srs_lapses INTEGER DEFAULT 0,
                  jlpt TEXT DEFAULT ''
                )
                """
            )
            # 1) 구조화 태그를 쓴 무등급 수동 설명
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('約束', '約束', '[핵심] 내가 직접 쓴 구조화 메모', '')"
            )
            # 2) 의도적으로 비워 둔 설명 (무등급 / 유등급)
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('空', '空', '', '')"
            )
            conn.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt) "
                "VALUES ('静か', '静か', '', 'N4')"
            )
            conn.commit()
            conn.close()

            store = VocabStore(db_path)
            try:
                # 구조화 태그 무등급 수동 설명과 비워 둔 설명 모두 자동 정제 후보에서 제외
                self.assertEqual(store.get_unrefined_words(), [])
                orig_structured = store.get_by_lemma("約束")
                self.assertFalse(
                    store.update_refined_if_unchanged(
                        orig_structured, "N3", "[핵심] AI 덮어쓰기"
                    )
                )
                self.assertEqual(
                    store.get_by_lemma("約束")["explanation"],
                    "[핵심] 내가 직접 쓴 구조화 메모",
                )

                # 비워 둔 설명은 같은 단어를 다시 저장해도 채워지지 않음
                store.save(Saved(lemma="空", surface="空", explanation="하늘 요약"))
                store.save(Saved(lemma="静か", surface="静か", explanation="조용하다 요약"))
                self.assertEqual(store.get_by_lemma("空")["explanation"], "")
                self.assertEqual(store.get_by_lemma("静か")["explanation"], "")

                # 마이그레이션 이후 새로 저장된 미정제 단어는 정상적으로 정제 대상에 포함
                store.save(Saved(lemma="犬", surface="犬", explanation="개", jlpt="N5"))
                self.assertEqual([r["lemma"] for r in store.get_unrefined_words()], ["犬"])
            finally:
                store.close()

            # 멱등 재오픈 시 신규 저장 단어('犬')는 여전히 미정제 목록에 유지
            store2 = VocabStore(db_path)
            try:
                self.assertEqual([r["lemma"] for r in store2.get_unrefined_words()], ["犬"])
            finally:
                store2.close()

            # 0c1403e(user_version=1) 경유 업그레이드에서도 누락된 행이 보호되는지 확인
            db_v1 = Path(tmpdir) / "from_0c1403e_v1.db"
            conn_v1 = sqlite3.connect(str(db_v1))
            conn_v1.execute(
                """
                CREATE TABLE saved_words (
                  id INTEGER PRIMARY KEY,
                  lemma TEXT UNIQUE,
                  surface TEXT,
                  reading TEXT,
                  pos TEXT,
                  gloss TEXT,
                  explanation TEXT,
                  context TEXT,
                  seen_count INTEGER DEFAULT 1,
                  first_seen TEXT,
                  last_seen TEXT,
                  starred INTEGER DEFAULT 0,
                  srs_due TEXT,
                  srs_interval INTEGER DEFAULT 0,
                  srs_ease REAL DEFAULT 2.5,
                  srs_reps INTEGER DEFAULT 0,
                  srs_lapses INTEGER DEFAULT 0,
                  jlpt TEXT DEFAULT '',
                  manual_edited INTEGER DEFAULT 0
                )
                """
            )
            conn_v1.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt, manual_edited) "
                "VALUES ('約束', '約束', '[핵심] 수동 구조화', '', 0)"
            )
            conn_v1.execute(
                "INSERT INTO saved_words (lemma, surface, explanation, jlpt, manual_edited) "
                "VALUES ('空', '空', '', '', 0)"
            )
            conn_v1.execute("PRAGMA user_version = 1")
            conn_v1.commit()
            conn_v1.close()

            store_v1 = VocabStore(db_v1)
            try:
                self.assertEqual(store_v1.get_unrefined_words(), [])
                store_v1.save(Saved(lemma="空", surface="空", explanation="하늘 요약"))
                self.assertEqual(store_v1.get_by_lemma("空")["explanation"], "")
            finally:
                store_v1.close()

    def test_p1_review_8_cancelled_post_ocr_text_analysis_does_not_call_paid_key(
        self,
    ) -> None:
        import sys
        import types
        from unittest.mock import patch

        from llm.backend import GeminiExplainer, GeminiFallbackExplainer, SceneAnalysis
        from main import _analyze_capture

        img = Image.new("RGB", (32, 32), "white")
        ocr = MagicMock()
        ocr.ocr.return_value = "猫がいる。"

        # 1) 비전 원샷이 빈 결과를 반환해 OCR 이후 텍스트 원샷 경로로 진입한 경우:
        #    무료 텍스트 요청 중 취소 후 TimeoutError 발생 시 유료 텍스트 요청·쿨다운 오염 모두 차단
        cancelled = {"v": False}
        free = MagicMock()
        paid = MagicMock()
        free.analyze_image.return_value = SceneAnalysis()
        free.analyze_image_stream.return_value = SceneAnalysis()

        def _free_text_timeout(_text):
            cancelled["v"] = True
            raise TimeoutError("text request timed out")

        free.analyze_text.side_effect = _free_text_timeout
        fb = GeminiFallbackExplainer(free, paid)

        text, morphs, trans = _analyze_capture(
            img,
            ocr,
            fb,
            one_shot=True,
            is_cancelled=lambda: cancelled["v"],
        )
        self.assertEqual((text, morphs, trans), ("", [], ""))
        paid.analyze_text.assert_not_called()
        self.assertEqual(fb._fb._free_blocked_until, 0.0)

        # 2) 실제 GeminiExplainer(free/paid) + GeminiFallbackExplainer 조합에서도
        #    무료 텍스트 호출 중 취소 후 예외 시 json_mode 재시도 및 유료 호출 모두 차단
        cancelled2 = {"v": False}
        free_calls = {"n": 0}
        paid_calls = {"n": 0}

        google_mod = types.ModuleType("google")
        genai_mod = types.ModuleType("google.genai")
        types_mod = types.ModuleType("google.genai.types")
        types_mod.HttpOptions = lambda **kw: kw
        types_mod.GenerateContentConfig = lambda **kw: kw
        types_mod.Part = types.SimpleNamespace(from_bytes=lambda **kw: kw)

        class _Client:
            def __init__(self, api_key: str, **_kw):
                self._api_key = api_key
                self.models = self

            def generate_content(self, **_kw):
                if self._api_key == "free-key":
                    free_calls["n"] += 1
                    cancelled2["v"] = True
                    raise TimeoutError("free text timed out")
                paid_calls["n"] += 1
                return types.SimpleNamespace(text='{"sentence":"猫がいる。","translation":"고양이가 있다.","words":[]}')

        genai_mod.Client = _Client
        genai_mod.types = types_mod
        google_mod.genai = genai_mod

        with patch.dict(
            sys.modules,
            {"google": google_mod, "google.genai": genai_mod, "google.genai.types": types_mod},
        ):
            g_free = GeminiExplainer(api_key="free-key", model="m")
            g_paid = GeminiExplainer(api_key="paid-key", model="m")
            g_fb = GeminiFallbackExplainer(g_free, g_paid)
            with (
                patch.object(g_free, "analyze_image", return_value=SceneAnalysis()),
                patch.object(g_free, "analyze_image_stream", return_value=SceneAnalysis()),
            ):
                res2 = _analyze_capture(
                    img,
                    ocr,
                    g_fb,
                    one_shot=True,
                    is_cancelled=lambda: cancelled2["v"],
                )
        self.assertEqual(res2, ("", [], ""))
        self.assertEqual(free_calls["n"], 1)
        self.assertEqual(paid_calls["n"], 0)
        self.assertEqual(g_fb._fb._free_blocked_until, 0.0)

        # 3) 사전 취소 상태에서는 무료·유료 텍스트 요청 모두 호출하지 않음
        free3 = MagicMock()
        paid3 = MagicMock()
        fb3 = GeminiFallbackExplainer(free3, paid3)
        scene3 = fb3.analyze_text("猫", is_cancelled=lambda: True)
        self.assertEqual(scene3.sentence, "")
        free3.analyze_text.assert_not_called()
        paid3.analyze_text.assert_not_called()


if __name__ == "__main__":
    unittest.main()
