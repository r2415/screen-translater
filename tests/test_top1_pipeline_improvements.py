from __future__ import annotations

import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

if "pynput" not in sys.modules:
    _pynput_mod = types.ModuleType("pynput")
    _pynput_kb = types.ModuleType("pynput.keyboard")
    _pynput_kb.GlobalHotKeys = MagicMock()
    _pynput_mod.keyboard = _pynput_kb
    sys.modules["pynput"] = _pynput_mod
    sys.modules["pynput.keyboard"] = _pynput_kb

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import llm.backend as llm_backend  # noqa: E402
from dictionary.lookup import Dictionary, build_local_word_chips  # noqa: E402
from llm.backend import (  # noqa: E402
    CACHE_SCHEMA_VERSION,
    ONE_SHOT_SCENE_SCHEMA,
    ONE_SHOT_VISION_PROMPT,
    GeminiExplainer,
    SceneAnalysis,
    extract_partial_scene,
    extract_partial_scene_state,
    parse_scene_json,
    sanitize_repetition_loop,
)
from main import Bridge, CaptureCoordinator, _analyze_capture  # noqa: E402
from morph.tokenizer import Morpheme  # noqa: E402
from ocr.manga import MangaOcrEngine  # noqa: E402
from ocr.preprocess import prepare_ocr_image  # noqa: E402
from ocr.vision import OCR_PROMPT, GeminiVisionOcr  # noqa: E402
from ui.overlay import Overlay  # noqa: E402


def _make_fake_google_sdk(
    *,
    recorded_parts: list[dict],
    recorded_configs: list[dict],
    recorded_calls: list[dict],
    stream_chunks: list[str] | None = None,
    unary_text: str = '{"sentence": "猫", "translation": "고양이"}',
):
    google_mod = types.ModuleType("google")
    genai_mod = types.ModuleType("google.genai")
    types_mod = types.ModuleType("google.genai.types")

    class _HttpOptions:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _ThinkingConfig:
        def __init__(self, thinking_level=None, **kwargs):
            self.thinking_level = thinking_level
            self.kwargs = kwargs

    class _MediaResolution:
        MEDIA_RESOLUTION_LOW = "MEDIA_RESOLUTION_LOW"
        MEDIA_RESOLUTION_MEDIUM = "MEDIA_RESOLUTION_MEDIUM"
        MEDIA_RESOLUTION_HIGH = "MEDIA_RESOLUTION_HIGH"

    class _PartMediaResolution:
        def __init__(self, level=None):
            self.level = level

    class _GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = dict(kwargs)
            recorded_configs.append(dict(kwargs))

    class _Part:
        @staticmethod
        def from_bytes(data=b"", mime_type="image/webp", media_resolution=None):
            info = {
                "data": data,
                "mime_type": mime_type,
                "media_resolution": media_resolution,
            }
            recorded_parts.append(info)
            return info

    class _Chunk:
        def __init__(self, text: str):
            self.text = text

    class _Models:
        def generate_content(self, **kwargs):
            recorded_calls.append(dict(kwargs))
            return _Chunk(unary_text)

        def generate_content_stream(self, **kwargs):
            recorded_calls.append(dict(kwargs))
            for ch in stream_chunks or [unary_text]:
                yield _Chunk(ch)

    class _Client:
        def __init__(self, **kwargs):
            self.models = _Models()

    types_mod.HttpOptions = _HttpOptions
    types_mod.ThinkingConfig = _ThinkingConfig
    types_mod.MediaResolution = _MediaResolution
    types_mod.PartMediaResolution = _PartMediaResolution
    types_mod.GenerateContentConfig = _GenerateContentConfig
    types_mod.Part = _Part
    genai_mod.Client = _Client
    genai_mod.types = types_mod
    google_mod.genai = genai_mod
    return {
        "google": google_mod,
        "google.genai": genai_mod,
        "google.genai.types": types_mod,
    }


class TestTop1PipelineImprovements(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    # 1) 스트리밍 부분 파서가 translation 완료 전에 sentence 완성을 정확히 감지하는지 검증
    def test_partial_stream_parser_detects_sentence_done_before_translation_completes(self) -> None:
        incomplete = '{"sentence": "君のことが好き'
        sent, trans, done = extract_partial_scene_state(incomplete)
        self.assertFalse(done)
        self.assertEqual(sent, "")
        self.assertEqual(trans, "")

        sent_closed = '{"sentence": "君のことが好きだ。", "translation": "네가 좋'
        sent, trans, done = extract_partial_scene_state(sent_closed)
        self.assertTrue(done)
        self.assertEqual(sent, "君のことが好きだ。")
        self.assertEqual(trans, "네가 좋")
        self.assertEqual(extract_partial_scene(sent_closed), ("君のことが好きだ。", "네가 좋"))

        empty_closed = '{"sentence": "", "translation": "'
        sent, trans, done = extract_partial_scene_state(empty_closed)
        self.assertTrue(done)
        self.assertEqual(sent, "")

    def test_two_stage_streaming_renders_chips_early_and_preserves_open_panel_and_guards_req_id(
        self,
    ) -> None:
        ov = Overlay(dictionary=None, explainer=None)
        bridge = Bridge()
        ocr = MagicMock()
        coord = CaptureCoordinator(
            overlay=ov,
            ocr=ocr,
            explainer=MagicMock(),
            bridge=bridge,
            select_fn=lambda: None,
            capture_rect_fn=lambda r: None,
            one_shot=True,
        )

        rect = QRect(10, 20, 220, 60)
        coord.req_id = 5
        ov.show_loading(rect)

        sample_morphs = [
            Morpheme(
                surface="食べちゃった",
                lemma="食べる",
                reading="たべる",
                pos="動詞",
                kanji="食   먹을 식  ·  音 ショク  ·  訓 く.う/た.べる",
            )
        ]

        # 1단계: translation 스트리밍 완료 전에 sentence_ready 도착 → 칩 즉시 렌더링
        coord.on_sentence_ready(5, "食べちゃった", sample_morphs, rect)
        self.assertEqual(len(ov._chips), 1)
        self.assertEqual(ov._chips[0]._surface_label.text(), "食べる")
        self.assertEqual(ov._trans_label.text(), "⏳ 번역 중…")

        # 사용자가 스트리밍 도중 칩을 클릭해 상세 패널을 열었을 때
        ov._on_chip_clicked(sample_morphs[0])
        self.assertTrue(ov._widget_shown(ov._panel))
        self.assertIn("먹을 식", ov._d_kanji.text())

        # 번역 스트리밍 갱신
        coord.on_partial_result(5, "食べちゃった", "다 먹어버렸다", rect)
        self.assertEqual(ov._trans_label.text(), "다 먹어버렸다")

        # 구세대 req_id 시그널은 모두 무시되어야 함
        coord.on_sentence_ready(4, "古い文", [], rect)
        coord.on_partial_result(4, "古い文", "옛날 번역", rect)
        coord.on_result(4, "古い文", [], rect, "옛날 번역")
        self.assertEqual(ov._sentence, "食べちゃった")
        self.assertEqual(ov._trans_label.text(), "다 먹어버렸다")

        # 최종 result 도착 시 기존 칩과 열린 상세 패널 유지
        coord.on_result(5, "食べちゃった", sample_morphs, rect, "다 먹어버렸어.")
        self.assertEqual(ov._trans_label.text(), "다 먹어버렸어.")
        self.assertTrue(ov._widget_shown(ov._panel))
        self.assertEqual(len(ov._chips), 1)
        ov.close()

    def test_analyze_capture_emits_sentence_ready_mid_stream_and_handles_fallback(self) -> None:
        class _FakeStreamingExplainer(llm_backend.Explainer):
            def explain(self, word: str, sentence: str) -> str:
                return ""

            def translate(self, sentence: str) -> str:
                return "번역"

            def analyze_image_stream(self, image, on_partial=None, *, bypass_cache: bool = False):
                if on_partial is not None:
                    on_partial("食べちゃった", "", True)
                    on_partial("食べちゃった", "다 먹", True)
                return SceneAnalysis(sentence="食べちゃった", translation="다 먹어버렸어.")

            def analyze_text(self, sentence: str, *, bypass_cache: bool = False):
                return SceneAnalysis(sentence=sentence, translation="폴백 번역")

        fake_dict = MagicMock()
        fake_dict.kanji_breakdown.return_value = [
            {"literal": "食", "on": ["ショク"], "kun": ["た.べる"], "korean": ["식"], "kr_huneum": "먹을 식"}
        ]
        ready_events: list[tuple[str, list]] = []
        partial_events: list[tuple[str, str]] = []

        fake_tagger = MagicMock(
            return_value=[
                types.SimpleNamespace(
                    surface="食べ",
                    feature=types.SimpleNamespace(pos1="動詞", pos2="一般", lemma="食べる", kana="タベ"),
                ),
                types.SimpleNamespace(
                    surface="ちゃっ",
                    feature=types.SimpleNamespace(pos1="助動詞", pos2="*", lemma="ちゃう", kana="チャッ"),
                ),
                types.SimpleNamespace(
                    surface="た",
                    feature=types.SimpleNamespace(pos1="助動詞", pos2="*", lemma="た", kana="タ"),
                ),
            ]
        )
        with patch("morph.tokenizer._get_tagger", return_value=fake_tagger):
            text, morphs, trans = _analyze_capture(
                Image.new("RGB", (60, 20), "white"),
                ocr=MagicMock(),
                explainer=_FakeStreamingExplainer(),
                one_shot=True,
                on_partial=lambda s, tr: partial_events.append((s, tr)),
                on_sentence_ready=lambda s, m: ready_events.append((s, m)),
                dictionary=fake_dict,
            )
            self.assertEqual(text, "食べちゃった")
            self.assertEqual(trans, "다 먹어버렸어.")
            self.assertEqual(len(ready_events), 1)
            self.assertEqual(morphs[0].lemma, "食べる")
            self.assertIn("먹을 식", morphs[0].kanji)

            # 원샷 실패 시 오프라인 폴백(ocr.ocr -> analyze_text / build_local_word_chips)
            failing_expl = MagicMock(spec=llm_backend.Explainer)
            failing_expl.analyze_image_stream.side_effect = RuntimeError("stream error")
            failing_expl.analyze_text.return_value = SceneAnalysis(
                sentence="食べちゃった", translation="폴백 번역"
            )
            fake_ocr = MagicMock()
            fake_ocr.ocr.return_value = "食べちゃった"
            fb_ready: list[tuple[str, list]] = []
            fb_text, fb_morphs, fb_trans = _analyze_capture(
                Image.new("RGB", (60, 20), "white"),
                ocr=fake_ocr,
                explainer=failing_expl,
                one_shot=True,
                on_sentence_ready=lambda s, m: fb_ready.append((s, m)),
                dictionary=fake_dict,
            )
            self.assertEqual(fb_text, "食べちゃった")
            self.assertEqual(fb_trans, "폴백 번역")
            self.assertEqual(len(fb_ready), 1)
            self.assertEqual(fb_morphs[0].lemma, "食べる")

    # 2) 로컬 morph + dictionary 파이프라인이 활용형 병합 + 한자 훈음/음독/훈독 포함 칩을 생성하고 스레드 안전한지 검증
    def test_local_morph_and_dictionary_pipeline_merges_inflections_and_is_thread_safe(self) -> None:
        fake_nodes = [
            types.SimpleNamespace(
                surface="食べ",
                feature=types.SimpleNamespace(pos1="動詞", pos2="一般", lemma="食べる", kana="タベ"),
            ),
            types.SimpleNamespace(
                surface="ちゃっ",
                feature=types.SimpleNamespace(pos1="助動詞", pos2="*", lemma="ちゃう", kana="チャッ"),
            ),
            types.SimpleNamespace(
                surface="た",
                feature=types.SimpleNamespace(pos1="助動詞", pos2="*", lemma="た", kana="タ"),
            ),
        ]
        fake_dict = MagicMock()
        fake_dict.kanji_breakdown.return_value = [
            {
                "literal": "食",
                "on": ["ショク", "ジキ"],
                "kun": ["く.う", "た.べる"],
                "korean": ["식"],
                "kr_huneum": "밥 식",
                "meanings": ["eat", "food"],
            }
        ]
        with patch("morph.tokenizer._get_tagger", return_value=MagicMock(return_value=fake_nodes)):
            chips = build_local_word_chips("食べちゃった", fake_dict)
        self.assertEqual(len(chips), 1)
        self.assertEqual(chips[0].surface, "食べちゃった")
        self.assertEqual(chips[0].lemma, "食べる")
        self.assertIn("밥 식", chips[0].kanji)
        self.assertIn("音 ショク/ジキ", chips[0].kanji)
        self.assertIn("訓 く.う/た.べる", chips[0].kanji)
        self.assertNotIn("eat", chips[0].kanji)

        # 워커 스레드에서 Dictionary 조회 시 스레드별 Jamdict 생성 여부 검증
        created_threads: list[int] = []

        class _FakeJamdict:
            def __init__(self):
                created_threads.append(threading.get_ident())

            def is_available(self):
                return True

            def lookup(self, ch, **_kwargs):
                c = types.SimpleNamespace(
                    literal=ch,
                    rm_groups=[
                        types.SimpleNamespace(
                            on_readings=[types.SimpleNamespace(value="ショク")],
                            kun_readings=[types.SimpleNamespace(value="た.べる")],
                            readings=[types.SimpleNamespace(r_type="korean_h", value="식")],
                        )
                    ],
                    meanings=lambda english_only=True: ["eat"],
                )
                return types.SimpleNamespace(chars=[c], entries=[])

        fake_jamdict_mod = types.ModuleType("jamdict")
        fake_jamdict_mod.Jamdict = _FakeJamdict
        with patch.dict(sys.modules, {"jamdict": fake_jamdict_mod}):
            d = Dictionary()
            worker_res: list[dict | None] = []
            t = threading.Thread(target=lambda: worker_res.append(d.kanji_info("食")))
            t.start()
            t.join(timeout=2.0)
        self.assertEqual(len(created_threads), 2)
        self.assertNotEqual(created_threads[0], created_threads[1])
        self.assertIsNotNone(worker_res[0])
        self.assertEqual(worker_res[0]["literal"], "食")

    # 3) 반복 루프 가드가 4회 이상 비정상 반복을 절단하고 2~3회 정상 반복은 유지하는지 검증
    def test_repetition_loop_guard_truncates_runaway_and_preserves_normal_onomatopoeia(self) -> None:
        self.assertEqual(sanitize_repetition_loop("わくわくする！"), "わくわくする！")
        self.assertEqual(sanitize_repetition_loop("どんどん進む"), "どんどん進む")
        self.assertEqual(sanitize_repetition_loop("あああ、そうか"), "あああ、そうか")
        self.assertEqual(sanitize_repetition_loop("わくわくわく"), "わくわくわく")

        looped_phrase = "同じ言葉" * 6
        self.assertEqual(sanitize_repetition_loop(looped_phrase), "同じ言葉")

        looped_sep = "助けて。\n" * 5
        self.assertEqual(sanitize_repetition_loop(looped_sep).strip(), "助けて。")

        looped_char = "ああああああああ"
        self.assertEqual(sanitize_repetition_loop(looped_char), "あああ")

        parsed = parse_scene_json(
            '{"sentence": "' + ("無理だ" * 5) + '", "translation": "와쿠와쿠 ' + ("안돼" * 5) + '"}'
        )
        self.assertEqual(parsed.sentence, "無理だ")
        self.assertEqual(parsed.translation, "와쿠와쿠 안돼")

    # 4) Gemini VLM 요청 빌더: (a) 텍스트 선행, (b) media_resolution=medium, (c) 폐기 파라미터 제외, (d) VLM 2x 업스케일 미적용
    def test_gemini_vlm_request_builder_and_no_vlm_upscale(self) -> None:
        recorded_parts: list[dict] = []
        recorded_configs: list[dict] = []
        recorded_calls: list[dict] = []
        fake_sdk = _make_fake_google_sdk(
            recorded_parts=recorded_parts,
            recorded_configs=recorded_configs,
            recorded_calls=recorded_calls,
            stream_chunks=['{"sentence": "猫", ', '"translation": "고양이"}'],
            unary_text="猫",
        )
        small_img = Image.new("RGB", (120, 40), "white")

        with (
            patch.dict(sys.modules, fake_sdk),
            patch.dict(os.environ, {"VISION_MEDIA_RESOLUTION": "medium"}, clear=False),
            patch("ocr.preprocess.enhance", side_effect=AssertionError("VLM must not call enhance()")),
        ):
            expl = GeminiExplainer(api_key="k", model="gemini-3.5-flash-lite")
            scene = expl.analyze_image_stream(small_img, on_partial=lambda *_a: None)
            self.assertEqual(scene.sentence, "猫")
            self.assertEqual(scene.translation, "고양이")

            vis = GeminiVisionOcr(api_key="k", model="gemini-3.5-flash-lite")
            ocr_text = vis.ocr(small_img)
            self.assertEqual(ocr_text, "猫")

            expl.refine_words_batch([("猫", "猫だ")])

        # (a) 텍스트 파트가 이미지 파트보다 앞 순서
        self.assertGreaterEqual(len(recorded_calls), 2)
        stream_contents = recorded_calls[0]["contents"]
        self.assertIsInstance(stream_contents[0], str)
        self.assertEqual(stream_contents[0], ONE_SHOT_VISION_PROMPT)
        self.assertIsInstance(stream_contents[1], dict)

        ocr_contents = recorded_calls[1]["contents"]
        self.assertEqual(ocr_contents[0], OCR_PROMPT)
        self.assertIsInstance(ocr_contents[1], dict)

        # (b) media_resolution="medium" 적용 (PartMediaResolution.level == "MEDIA_RESOLUTION_MEDIUM")
        self.assertGreaterEqual(len(recorded_parts), 2)
        for p in recorded_parts:
            self.assertEqual(p["media_resolution"].level, "MEDIA_RESOLUTION_MEDIUM")
            decoded = Image.open(llm_backend.io.BytesIO(p["data"]))
            # (d) 2x 업스케일 미적용 (120x40 유지)
            self.assertEqual(decoded.size, (120, 40))

        # (c) 폐기 파라미터 제외 & thinking_level="minimal" & Structured Outputs 스키마 적용
        stream_cfg = recorded_configs[0]
        for forbidden in ("temperature", "top_p", "top_k", "candidate_count", "thinking_budget"):
            self.assertNotIn(forbidden, stream_cfg)
        self.assertEqual(stream_cfg["thinking_config"].thinking_level, "minimal")
        self.assertEqual(stream_cfg["response_mime_type"], "application/json")
        self.assertEqual(stream_cfg["response_json_schema"], ONE_SHOT_SCENE_SCHEMA)

        # refine 모델(gemini-4-hydrogen)은 minimal 대신 low 적용 확인
        refine_cfg = recorded_configs[-1]
        self.assertEqual(refine_cfg["thinking_config"].thinking_level, "low")
        self.assertNotIn("response_json_schema", refine_cfg)

        # 로컬 manga-ocr 폴백 경로에서는 2x 업스케일(enhance)이 정상 실행되는지 검증
        enhanced_sizes: list[tuple[int, int]] = []
        fake_mocr_cls = MagicMock()
        fake_mocr_inst = fake_mocr_cls.return_value
        fake_mocr_inst.side_effect = lambda im: enhanced_sizes.append(im.size) or "猫"
        fake_manga_mod = types.ModuleType("manga_ocr")
        fake_manga_mod.MangaOcr = fake_mocr_cls
        with (
            patch.dict(sys.modules, {"manga_ocr": fake_manga_mod}),
            patch("ocr.segment.segment_lines", side_effect=lambda im: [im]),
        ):
            engine = MangaOcrEngine()
            self.assertEqual(engine.ocr(small_img), "猫")
        self.assertEqual(enhanced_sizes, [(240, 80)])
        self.assertEqual(prepare_ocr_image(small_img, for_vlm=True).size, (120, 40))
        self.assertEqual(prepare_ocr_image(small_img, for_vlm=False).size, (240, 80))

    def test_vision_cache_key_includes_schema_version_and_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(sys.modules, _make_fake_google_sdk(recorded_parts=[], recorded_configs=[], recorded_calls=[])):
                expl = GeminiExplainer(api_key="k")
                expl.enable_persistent_cache(Path(tmpdir) / "llm_cache.db")
                with patch("llm.backend.encode_image_for_vision", return_value=(b"img", "image/webp")):
                    with patch.dict(os.environ, {"VISION_MEDIA_RESOLUTION": "medium"}, clear=False):
                        _, _, key_med, _ = expl._prepare_vision_cache("img", False)
                    with patch.dict(os.environ, {"VISION_MEDIA_RESOLUTION": "high"}, clear=False):
                        _, _, key_high, _ = expl._prepare_vision_cache("img", False)
            self.assertTrue(key_med.startswith(f"{CACHE_SCHEMA_VERSION}:medium:"))
            self.assertTrue(key_high.startswith(f"{CACHE_SCHEMA_VERSION}:high:"))
            self.assertNotEqual(key_med, key_high)

    def test_cancel_during_streaming_chips_emits_cancelled_and_ignores_late_result(self) -> None:
        ov = Overlay(dictionary=None, explainer=None)
        bridge = Bridge()
        coord = CaptureCoordinator(
            overlay=ov,
            ocr=MagicMock(),
            explainer=MagicMock(),
            bridge=bridge,
            select_fn=lambda: None,
            capture_rect_fn=lambda r: None,
            one_shot=True,
        )
        cancelled_events: list[bool] = []
        ov.cancelled.connect(lambda: cancelled_events.append(True))

        rect = QRect(10, 20, 220, 60)
        coord.busy = True
        coord.req_id = 7
        ov.show_loading(rect)
        coord.on_sentence_ready(
            7,
            "食べちゃった",
            [Morpheme(surface="食べちゃった", lemma="食べる", reading="たべる", pos="動詞")],
            rect,
        )
        self.assertTrue(ov._stream_chips_sentence)

        # 스트리밍 중 새 캡처/재캡처 클릭은 무시되어야 함
        cap_emitted: list[bool] = []
        recap_emitted: list[object] = []
        ov.capture_requested.connect(lambda: cap_emitted.append(True))
        ov.recapture_requested.connect(lambda r: recap_emitted.append(r))
        ov._on_new_capture_clicked()
        ov._on_recapture_clicked()
        self.assertEqual(cap_emitted, [])
        self.assertEqual(recap_emitted, [])

        # Esc/닫기 클릭 → cancelled 발행 및 busy 해제
        ov._on_close_clicked()
        self.assertEqual(cancelled_events, [True])
        self.assertFalse(coord.busy)
        self.assertEqual(ov._stream_chips_sentence, "")
        self.assertFalse(ov.isVisible())

        # 늦게 도착한 최종 결과는 무시되어야 함
        coord.on_result(
            7,
            "食べちゃった",
            [Morpheme(surface="食べちゃった", lemma="食べる", reading="たべる", pos="動詞")],
            rect,
            "늦은 번역",
        )
        self.assertFalse(ov.isVisible())
        ov.close()

    def test_reuse_chips_refreshes_when_final_morphs_add_metadata(self) -> None:
        ov = Overlay(dictionary=None, explainer=None)
        rect = QRect(10, 20, 220, 60)
        ov.show_loading(rect)
        early = [Morpheme(surface="食べちゃった", lemma="食べる", reading="たべる", pos="動詞")]
        ov.show_sentence_chips("食べちゃった", early, rect)

        final = [
            Morpheme(
                surface="食べちゃった",
                lemma="食べる",
                reading="たべる",
                pos="動詞",
                meaning="다 먹어버렸다",
                jlpt="N5",
            )
        ]
        ov.show_result("食べちゃった", final, rect, translation="다 먹어버렸어.")
        self.assertEqual(ov._current_morphs[0].meaning, "다 먹어버렸다")
        self.assertEqual(ov._current_morphs[0].jlpt, "N5")
        ov.close()

    def test_repetition_guard_preserves_digits_and_sanitizes_broken_json_fallback(self) -> None:
        self.assertEqual(sanitize_repetition_loop("100000円"), "100000円")
        self.assertEqual(sanitize_repetition_loop("100000000"), "100000000")
        self.assertEqual(sanitize_repetition_loop("999999"), "999999")
        self.assertEqual(sanitize_repetition_loop("12121212"), "12121212")

        broken = '{"sentence": "' + ("無理だ" * 5)
        parsed = parse_scene_json(broken)
        self.assertEqual(parsed.sentence, '{"sentence": "無理だ')

        broken_fb = "안돼" * 6 + " (bad)"
        parsed_fb = parse_scene_json(broken_fb, fallback_sentence="ダメだ")
        self.assertEqual(parsed_fb.sentence, "ダメだ")
        self.assertEqual(parsed_fb.translation, "안돼")

    def test_stream_partial_does_not_emit_sentence_ready_when_sent_done_is_false(self) -> None:
        class _FalseThenTrueExplainer(llm_backend.Explainer):
            def explain(self, word: str, sentence: str) -> str:
                return ""

            def translate(self, sentence: str) -> str:
                return ""

            def analyze_image_stream(self, image, on_partial=None, *, bypass_cache: bool = False):
                if on_partial is not None:
                    on_partial("途中", "", False)
                    assert not ready_events, "sent_done=False must not trigger on_sentence_ready"
                    on_partial("途中だ", "", True)
                return SceneAnalysis(sentence="途中だ", translation="도중이다")

        ready_events: list[tuple[str, list]] = []
        fake_tagger = MagicMock(
            return_value=[
                types.SimpleNamespace(
                    surface="途中",
                    feature=types.SimpleNamespace(pos1="名詞", pos2="一般", lemma="途中", kana="トチュウ"),
                ),
                types.SimpleNamespace(
                    surface="だ",
                    feature=types.SimpleNamespace(pos1="助動詞", pos2="*", lemma="だ", kana="ダ"),
                ),
            ]
        )
        with patch("morph.tokenizer._get_tagger", return_value=fake_tagger):
            text, _morphs, trans = _analyze_capture(
                Image.new("RGB", (60, 20), "white"),
                ocr=MagicMock(),
                explainer=_FalseThenTrueExplainer(),
                one_shot=True,
                on_sentence_ready=lambda s, m: ready_events.append((s, m)),
                dictionary=None,
            )
        self.assertEqual(text, "途中だ")
        self.assertEqual(trans, "도중이다")
        self.assertEqual(len(ready_events), 1)
        self.assertEqual(ready_events[0][0], "途中だ")

    def test_build_gemini_config_falls_back_on_value_error(self) -> None:
        recorded_configs: list[dict] = []

        class _StrictThinkingConfig:
            def __init__(self, thinking_level=None):
                raise ValueError(f"unsupported thinking_level: {thinking_level}")

        class _StrictGenConfig:
            def __init__(self, **kwargs):
                if "response_json_schema" in kwargs:
                    raise ValueError("response_json_schema rejected by pydantic")
                self.kwargs = dict(kwargs)
                recorded_configs.append(dict(kwargs))

        fake_types = types.SimpleNamespace(
            ThinkingConfig=_StrictThinkingConfig,
            GenerateContentConfig=_StrictGenConfig,
        )
        cfg = llm_backend.build_gemini_config(
            fake_types,
            "gemini-3.5-flash-lite",
            json_mode=True,
            response_json_schema=ONE_SHOT_SCENE_SCHEMA,
        )
        self.assertEqual(cfg.kwargs["thinking_config"], {"thinking_level": "minimal"})
        self.assertNotIn("response_json_schema", cfg.kwargs)
        self.assertEqual(cfg.kwargs["response_schema"], ONE_SHOT_SCENE_SCHEMA)
        self.assertEqual(len(recorded_configs), 1)

    def test_dictionary_kanji_info_returns_offline_huneum_on_lookup_error_without_caching(self) -> None:
        class _FailingJamdict:
            def is_available(self):
                return True

            def lookup(self, *_args, **_kwargs):
                raise RuntimeError("sqlite temporary failure")

        fake_jamdict_mod = types.ModuleType("jamdict")
        fake_jamdict_mod.Jamdict = _FailingJamdict
        with (
            patch.dict(sys.modules, {"jamdict": fake_jamdict_mod}),
            patch("dictionary.lookup.lookup_kanji_kr", return_value="밥 식"),
        ):
            d = Dictionary()
            info = d.kanji_info("食")
            self.assertIsNotNone(info)
            self.assertEqual(info["kr_huneum"], "밥 식")
            self.assertEqual(info["literal"], "食")
            self.assertNotIn("食", d._kanji_cache)


if __name__ == "__main__":
    unittest.main()
