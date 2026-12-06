from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image

from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import llm.backend as llm_backend
from dictionary.lookup import Dictionary, lookup_kanji_kr
from llm.backend import (
    BATCH_EXPLAIN_PROMPT,
    DETAIL_EXPLAIN_PROMPT,
    ONE_SHOT_TEXT_PROMPT,
    ONE_SHOT_VISION_PROMPT,
    PROMPT,
    SYSTEM_INSTRUCTION,
    TRANSLATE_PROMPT,
    VOCAB_REFINE_PROMPT,
    Explainer,
    GeminiExplainer,
    GeminiFallbackExplainer,
    OpenAICompatExplainer,
    RefinedEntry,
    parse_refine_json,
    parse_scene_json,
    strip_english_glosses,
)
from morph.tokenizer import Morpheme
from review.store import LEECH_LAPSE_THRESHOLD, Saved, VocabStore
from review.study import STUDY_MODES, ReviewSession
from ui.overlay import Overlay


def _fake_google_modules_recording(
    recorded_configs: list[dict],
    text_response: str = "",
    stream_response: str = "",
):
    google_mod = types.ModuleType("google")
    genai_mod = types.ModuleType("google.genai")
    types_mod = types.ModuleType("google.genai.types")

    class _HttpOptions:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _GenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            recorded_configs.append(dict(kwargs))

    class _Part:
        @staticmethod
        def from_bytes(data=b"", mime_type="image/webp"):
            return (data, mime_type)

    class _Chunk:
        def __init__(self, text: str):
            self.text = text

    class _Models:
        def generate_content(self, **_kwargs):
            return _Chunk(text_response)

        def generate_content_stream(self, **_kwargs):
            return [_Chunk(stream_response or text_response)]

    class _Client:
        def __init__(self, **_kwargs):
            self.models = _Models()

    types_mod.HttpOptions = _HttpOptions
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


class KoreanOnlyOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_strip_english_glosses_removes_english_parens_and_preserves_korean_and_abbrevs(
        self,
    ) -> None:
        self.assertEqual(strip_english_glosses("배신 (betrayal)"), "배신")
        self.assertEqual(strip_english_glosses("裏(back, behind) · 切(cut)"), "裏 · 切")
        self.assertEqual(strip_english_glosses("먹다 （to eat; casual）."), "먹다.")
        self.assertEqual(strip_english_glosses("달리다 (Run, dash)"), "달리다")
        self.assertEqual(strip_english_glosses("너 (친근한 호칭)"), "너 (친근한 호칭)")
        self.assertEqual(strip_english_glosses("裏(속 리) · 切(끊을 절)"), "裏(속 리) · 切(끊을 절)")
        self.assertEqual(strip_english_glosses("체력(HP)이 줄었다 (N1)"), "체력(HP)이 줄었다 (N1)")
        self.assertEqual(strip_english_glosses("OK, HP가 회복됐다"), "OK, HP가 회복됐다")
        self.assertEqual(
            strip_english_glosses("[핵심] 배신 (betrayal)\n[문맥] 속임 （deception）"),
            "[핵심] 배신\n[문맥] 속임",
        )

    def test_parse_scene_json_and_refine_json_strip_english_glosses(self) -> None:
        scene = parse_scene_json(
            """{
                "sentence": "裏切りは許さない",
                "translation": "배신 (betrayal)은 용서 못 해",
                "words": [
                    {"s": "裏切り", "l": "裏切り", "r": "うらぎり", "p": "名詞", "m": "배신 (betrayal), 裏(back) · 切(cut)", "j": "N1"}
                ]
            }"""
        )
        self.assertEqual(scene.translation, "배신은 용서 못 해")
        self.assertEqual(scene.morphs[0].meaning, "배신, 裏 · 切")

        refined = parse_refine_json(
            """{
                "裏切り": {
                    "jlpt": "N1",
                    "meaning": "배신 (betrayal)",
                    "nuance": "동료를 버림 （abandonment）",
                    "kanji": "裏(속 리) · 切(끊을 절)"
                }
            }"""
        )
        entry = refined["裏切り"]
        self.assertEqual(entry.meaning, "배신")
        self.assertEqual(entry.nuance, "동료를 버림")
        self.assertNotIn("betrayal", entry.formatted_explanation)
        self.assertNotIn("abandonment", entry.formatted_explanation)

        recorded: list[dict] = []
        with patch.dict(sys.modules, _fake_google_modules_recording(recorded)):
            expl = GeminiExplainer(api_key="k", model="m")
            expl._gen = MagicMock(return_value="먹다 (to eat)")
            self.assertEqual(expl.explain("食べる", "食べる"), "먹다")
            expl._gen = MagicMock(return_value="괜찮아 (it is fine)")
            self.assertEqual(expl.translate("大丈夫"), "괜찮아")
            expl._gen = MagicMock(return_value='{"行く": "가다 (to go)"}')
            res = expl.prefetch_explanations(
                "行く", [Morpheme(surface="行く", lemma="行く", reading="いく", pos="動詞")]
            )
            self.assertEqual(res["行く"], "가다")

    def test_openai_stream_strips_english_glosses_in_partial_callback(self) -> None:
        oai_stream_expl = OpenAICompatExplainer(api_key="k", model="m")
        sse_lines = [
            b'data: {"choices":[{"delta":{"content":"{\\"sentence\\":\\"\\u88cf\\u5207\\u308a\\","}}]}\n',
            b'data: {"choices":[{"delta":{"content":"\\"translation\\":\\"\\ubc30\\uc2e0 (betrayal)\\",\\"words\\":[]}"}}]}\n',
            b"data: [DONE]\n",
        ]

        class _FakeSseResp:
            def __enter__(self):
                return iter(sse_lines)

            def __exit__(self, *args):
                return False

        partials: list[tuple[str, str]] = []
        with patch("llm.backend.urllib.request.urlopen", return_value=_FakeSseResp()):
            oai_stream_expl.analyze_image_stream(
                Image.new("RGB", (20, 20), "white"),
                on_partial=lambda s, tr: partials.append((s, tr)),
            )
        self.assertTrue(partials)
        self.assertEqual(partials[-1], ("裏切り", "배신"))

    def test_prompts_and_system_instruction_forbid_english_and_set_temperature(self) -> None:
        self.assertIn("영어", SYSTEM_INSTRUCTION)
        self.assertIn("로마자", SYSTEM_INSTRUCTION)
        for p in (
            PROMPT,
            TRANSLATE_PROMPT,
            BATCH_EXPLAIN_PROMPT,
            ONE_SHOT_VISION_PROMPT,
            ONE_SHOT_TEXT_PROMPT,
            VOCAB_REFINE_PROMPT,
        ):
            self.assertIn("영어", p)
        self.assertTrue(BATCH_EXPLAIN_PROMPT.splitlines()[-1].startswith("단어 목록:"))

        recorded: list[dict] = []
        stream_json = '{"sentence": "猫", "translation": "고양이", "words": []}'
        with patch.dict(
            sys.modules,
            _fake_google_modules_recording(recorded, text_response="고양이", stream_response=stream_json),
        ):
            g_expl = GeminiExplainer(api_key="k", model="m")
            self.assertEqual(g_expl.translate("猫"), "고양이")
            g_expl.analyze_image_stream(Image.new("RGB", (20, 20), "white"))

        self.assertGreaterEqual(len(recorded), 2)
        for cfg in recorded:
            self.assertEqual(cfg.get("system_instruction"), SYSTEM_INSTRUCTION)
            self.assertNotIn("temperature", cfg)
            self.assertIn("thinking_config", cfg)

        oai_expl = OpenAICompatExplainer(api_key="k", model="m")
        captured_payloads: list[dict] = []

        def _fake_post(_url, _key, payload, _timeout):
            captured_payloads.append(payload)
            return '{"sentence": "猫", "translation": "고양이", "words": []}'

        with patch.object(llm_backend, "post_openai_chat", side_effect=_fake_post):
            oai_expl.translate("猫")
            oai_expl.analyze_image(Image.new("RGB", (20, 20), "white"))

        self.assertEqual(len(captured_payloads), 2)
        for pl in captured_payloads:
            self.assertEqual(pl["temperature"], 0.2)
            self.assertEqual(
                pl["messages"][0],
                {"role": "system", "content": SYSTEM_INSTRUCTION},
            )

    def test_overlay_excludes_english_jmdict_and_kanjidic_meanings(self) -> None:
        dict_mock = MagicMock()
        dict_mock.kanji_breakdown.return_value = [
            {
                "literal": "裏",
                "korean": ["리"],
                "on": ["リ"],
                "kun": ["うら"],
                "meanings": ["back", "amidst", "in"],
            }
        ]
        dict_mock.lookup_word.return_value = "betrayal / treachery"

        ov = Overlay(dictionary=dict_mock, explainer=None)
        m_cached = Morpheme(
            surface="裏切り",
            lemma="裏切り",
            reading="うらぎり",
            pos="名詞",
            meaning="배신 · 裏(속 리) 切(끊을 절)",
        )
        ov.show_result("裏切り", [m_cached], QRect(0, 0, 200, 60), translation="배신")
        ov._on_chip_clicked(m_cached)
        self._app.processEvents()

        self.assertIn("음 리", ov._d_kanji.text())
        self.assertIn("音 リ", ov._d_kanji.text())
        self.assertIn("訓 うら", ov._d_kanji.text())
        self.assertNotIn("back", ov._d_kanji.text())
        self.assertNotIn("amidst", ov._d_kanji.text())
        self.assertNotIn("뜻 ", ov._d_kanji.text())

        self.assertNotIn("betrayal", ov._d_llm.text())
        self.assertNotIn("[사전]", ov._d_llm.text())
        self.assertEqual(ov._current_saved.gloss, "")

        # Offline without cached meaning: still no [사전] English gloss
        m_nocache = Morpheme(surface="裏", lemma="裏", reading="うら", pos="名詞", meaning="")
        ov.show_result("裏", [m_nocache], QRect(0, 0, 200, 60), translation="뒤")
        ov._on_chip_clicked(m_nocache)
        self.assertNotIn("[사전]", ov._d_llm.text())
        self.assertNotIn("betrayal", ov._d_llm.text())

        # Prefetch and auto-refine updates must also never append [사전]
        ov._current_saved.gloss = "betrayal"
        ov.update_prefetched_explanations("裏", {"裏": "안쪽"})
        self.assertEqual(ov._d_llm.text(), "안쪽")
        ov._on_auto_refine_done("裏", "N3", RefinedEntry(jlpt="N3", meaning="안쪽").formatted_explanation)
        self.assertEqual(ov._d_llm.text(), "[핵심] 안쪽")
        ov.close()

    def test_review_session_ui_labels_use_korean_only(self) -> None:
        labels = [label for _, label in STUDY_MODES]
        self.assertIn("빈칸 채우기", labels)
        self.assertFalse(any("Cloze" in lbl for lbl in labels))

        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "vocab.db")
            try:
                store.save(
                    Saved(
                        surface="単語0",
                        lemma="単語0",
                        reading="たんご0",
                        pos="名詞",
                        explanation="단어 0",
                    )
                )
                row0 = store.all()[0]
                store.update_srs(
                    row0["id"],
                    due="2000-01-01",
                    interval=1,
                    ease=1.5,
                    reps=0,
                    lapses=LEECH_LAPSE_THRESHOLD,
                )
                for idx in range(1, 25):
                    store.save(
                        Saved(
                            surface=f"単語{idx}",
                            lemma=f"単語{idx}",
                            reading=f"たんご{idx}",
                            pos="名詞",
                            explanation=f"단어 {idx}",
                        )
                    )
                    r = store.search(f"単語{idx}")[0]
                    store.update_srs(
                        r["id"],
                        due="2000-01-02",
                        interval=1,
                        ease=2.5,
                        reps=1,
                        lapses=0,
                    )

                session = ReviewSession(store)
                self.assertNotIn("SRS", session.windowTitle())

                # First card in due order may be new card (total_due > SESSION_CAP)
                # Find one leech card and one non-leech card via _show_front
                leech_notes: list[str] = []
                overflow_notes: list[str] = []
                for i in range(len(session._queue)):
                    session._idx = i
                    session._show_front()
                    txt = session._note.text()
                    if (session._queue[i]["srs_lapses"] or 0) >= LEECH_LAPSE_THRESHOLD:
                        leech_notes.append(txt)
                    else:
                        overflow_notes.append(txt)

                self.assertTrue(leech_notes)
                for txt in leech_notes:
                    self.assertIn("자주 틀린 단어", txt)
                    self.assertNotIn("Leech", txt)

                self.assertTrue(overflow_notes)
                for txt in overflow_notes:
                    self.assertIn("오늘 복습 대상", txt)
                    self.assertNotIn("due", txt)
                session.close()
            finally:
                store.close()

    def test_explain_detail_uses_structured_kanji_prompt_and_caches_separately(self) -> None:
        for token in ("[핵심]", "[문맥]", "[한자]", "음독", "훈독", "영어"):
            self.assertIn(token, DETAIL_EXPLAIN_PROMPT)

        recorded: list[dict] = []
        raw_detail = (
            "[핵심] 배신, 배반 (betrayal)\n"
            "[문맥] 믿음을 저버린 행위를 강하게 비난하는 표현\n"
            "[한자] 裏(속 리 · 音 リ · 訓 うら) · 切(끊을 절 · 音 セツ · 訓 きる)"
        )
        with patch.dict(sys.modules, _fake_google_modules_recording(recorded)):
            expl = GeminiExplainer(api_key="k", model="m")
            expl._gen = MagicMock(return_value=raw_detail)
            expl._text_cache.put("exp:裏切り|裏切りは許さない", "배신")

            res1 = expl.explain_detail("裏切り", "裏切りは許さない")
            self.assertIn("[핵심] 배신, 배반", res1)
            self.assertNotIn("betrayal", res1)
            self.assertIn("音 リ", res1)
            self.assertIn("訓 うら", res1)
            self.assertEqual(expl._gen.call_count, 1)

            res2 = expl.explain_detail("裏切り", "裏切りは許さない")
            self.assertEqual(res2, res1)
            self.assertEqual(expl._gen.call_count, 1)
            self.assertEqual(
                expl.get_cached_detail_explanation("裏切り", "裏切りは許さない"),
                res1,
            )

        free = MagicMock()
        paid = MagicMock()
        free.explain_detail.return_value = "[핵심] 꽃"
        fb = GeminiFallbackExplainer(free, paid)
        self.assertEqual(fb.explain_detail("花", "花が咲く"), "[핵심] 꽃")
        free.explain_detail.assert_called_once_with("花", "花が咲く")

    def test_overlay_chip_click_fetches_detail_explanation_and_renders_kanji_on_kun(self) -> None:
        gate = threading.Event()
        done_evt = threading.Event()
        detail_text = (
            "[핵심] 배신, 배반\n"
            "[문맥] 동료를 저버림에 대한 분노를 담은 표현\n"
            "[한자] 裏(속 리 · 音 リ · 訓 うら) · 切(끊을 절 · 音 セツ · 訓 きる)"
        )

        class _DetailExplainer(Explainer):
            def __init__(self) -> None:
                self.calls = 0
                self._cache: dict[str, str] = {}

            def explain(self, word: str, sentence: str) -> str:
                return ""

            def translate(self, sentence: str) -> str:
                return ""

            def get_cached_detail_explanation(self, word: str, sentence: str) -> str | None:
                return self._cache.get(f"{word}|{sentence}")

            def explain_detail(self, word: str, sentence: str) -> str:
                self.calls += 1
                gate.wait(timeout=2.0)
                self._cache[f"{word}|{sentence}"] = detail_text
                return detail_text

        expl = _DetailExplainer()
        ov = Overlay(dictionary=None, explainer=expl)
        orig_on_done = ov._on_llm_done

        def _spy_done(key: str, text: str, ok: bool) -> None:
            orig_on_done(key, text, ok)
            done_evt.set()

        ov._on_llm_done = _spy_done
        ov._llm_sig.done.disconnect()
        ov._llm_sig.done.connect(_spy_done)

        m_brief = Morpheme(
            surface="裏切り",
            lemma="裏切り",
            reading="うらぎり",
            pos="名詞",
            meaning="배신",
        )
        ov.show_result(
            "裏切りは許さない",
            [m_brief],
            QRect(0, 0, 400, 80),
            translation="배신은 용서하지 않아",
        )
        # 원샷 요약 뜻이 이미 있으면 칩 클릭 시 추가 explain_detail API 호출 없이 즉시 표시
        ov._on_chip_clicked(m_brief)
        self._app.processEvents()
        self.assertEqual(ov._d_llm.text(), "배신")
        self.assertEqual(expl.calls, 0)

        # 요약 뜻이 없는 경우에만(로컬 OCR 폴백 등) 백그라운드 상세 풀이 요청
        m_empty = Morpheme(
            surface="裏切り",
            lemma="裏切り",
            reading="うらぎり",
            pos="名詞",
            meaning="",
        )
        ov.show_result(
            "裏切りは許さない2",
            [m_empty],
            QRect(0, 0, 400, 80),
            translation="배신은 용서하지 않아",
        )
        ov._on_chip_clicked(m_empty)
        self._app.processEvents()

        self.assertIn("⏳", ov._d_llm.text())

        gate.set()
        deadline = time.monotonic() + 2.0
        while not done_evt.is_set() and time.monotonic() < deadline:
            self._app.processEvents()
            time.sleep(0.01)
        self.assertTrue(done_evt.is_set())
        self._app.processEvents()

        self.assertTrue(ov._d_kanji.isVisible())
        self.assertIn("裏(속 리 · 音 リ · 訓 うら)", ov._d_kanji.text())
        self.assertIn("[핵심] 배신, 배반", ov._d_llm.text())
        self.assertIn("[문맥] 동료를 저버림", ov._d_llm.text())
        self.assertNotIn("[한자]", ov._d_llm.text())
        self.assertIn("[한자]", ov._current_saved.explanation)

        # Second click hits cache immediately with 0 extra explain_detail calls
        ov._on_chip_clicked(m_empty)
        self._app.processEvents()
        self.assertEqual(expl.calls, 1)
        ov._llm_sig.done.disconnect()
        ov.close()

    def test_overlay_detail_failure_falls_back_to_brief_meaning(self) -> None:
        gate = threading.Event()
        done_evt = threading.Event()

        class _FailExplainer(Explainer):
            def explain(self, word: str, sentence: str) -> str:
                raise RuntimeError("network")

            def translate(self, sentence: str) -> str:
                return ""

            def explain_detail(self, word: str, sentence: str) -> str:
                gate.wait(timeout=2.0)
                raise RuntimeError("network")

        ov = Overlay(dictionary=None, explainer=_FailExplainer())
        orig_on_done = ov._on_llm_done

        def _spy_done(key: str, text: str, ok: bool) -> None:
            orig_on_done(key, text, ok)
            done_evt.set()

        ov._llm_sig.done.disconnect()
        ov._llm_sig.done.connect(_spy_done)

        m = Morpheme(
            surface="裏切り",
            lemma="裏切り",
            reading="うらぎり",
            pos="名詞",
            meaning="",
        )
        ov.show_result("裏切りだ", [m], QRect(0, 0, 400, 80), translation="배신이다")
        ov._on_chip_clicked(m)
        ov._brief_cache["裏切り|裏切りだ"] = "배신"
        gate.set()
        deadline = time.monotonic() + 2.0
        while not done_evt.is_set() and time.monotonic() < deadline:
            self._app.processEvents()
            time.sleep(0.01)
        self.assertTrue(done_evt.is_set())
        self._app.processEvents()

        self.assertEqual(ov._d_llm.text(), "배신")
        self.assertNotIn("실패", ov._d_llm.text())
        ov._llm_sig.done.disconnect()
        ov.close()

    def test_dictionary_offline_korean_huneum_and_shinjitai_at_zero_ms(self) -> None:
        expected = {
            "裏": "속 리",
            "切": "끊을 절",
            "学": "배울 학",
            "国": "나라 국",
            "体": "몸 체",
            "帰": "돌아갈 귀",
            "読": "읽을 독",
            "駅": "역 역",
            "食": "먹을 식",
            "金": "쇠 금",
            "楽": "즐길 락",
            "枠": "틀 (국자)",
        }
        for ch, huneum in expected.items():
            self.assertEqual(lookup_kanji_kr(ch), huneum, f"mismatch for {ch}")

        # Verify Dictionary.kanji_info integration (works even if jamdict char missing via mock or real db)
        d = Dictionary()
        if d.available():
            info = d.kanji_info("裏")
            self.assertIsNotNone(info)
            self.assertEqual(info["kr_huneum"], "속 리")
            self.assertIn("リ", info["on"])
            self.assertIn("うら", info["kun"])

        dict_mock = MagicMock()
        dict_mock.kanji_breakdown.return_value = [
            {
                "literal": "裏",
                "kr_huneum": lookup_kanji_kr("裏"),
                "korean": ["리"],
                "on": ["リ"],
                "kun": ["うら"],
                "meanings": ["back"],
            }
        ]
        ov = Overlay(dictionary=dict_mock, explainer=None)
        m = Morpheme(surface="裏", lemma="裏", reading="うら", pos="名詞", meaning="뒤")
        ov.show_result("裏だ", [m], QRect(0, 0, 200, 60), translation="뒤다")
        ov._on_chip_clicked(m)
        self._app.processEvents()

        self.assertEqual(ov._d_kanji.text(), "裏   속 리  ·  音 リ  ·  訓 うら")
        self.assertNotIn("back", ov._d_kanji.text())
        ov.close()

    def test_overlay_detail_response_does_not_overwrite_jamdict_kanji_readings(self) -> None:
        gate = threading.Event()
        done_evt = threading.Event()
        # Deliberately altered LLM [한자] readings that must NOT overwrite jamdict/offline kanji
        llm_detail = (
            "[핵심] 배신, 배반\n"
            "[문맥] 믿음을 저버린 행위를 비난하는 표현\n"
            "[한자] 裏(뒤 이 · 音 イ · 訓 ばっく)"
        )

        class _DetailExplainer(Explainer):
            def explain(self, word: str, sentence: str) -> str:
                return ""

            def translate(self, sentence: str) -> str:
                return ""

            def explain_detail(self, word: str, sentence: str) -> str:
                gate.wait(timeout=2.0)
                return llm_detail

        dict_mock = MagicMock()
        dict_mock.kanji_breakdown.return_value = [
            {
                "literal": "裏",
                "kr_huneum": "속 리",
                "korean": ["리"],
                "on": ["リ"],
                "kun": ["うら"],
                "meanings": ["back"],
            }
        ]

        ov = Overlay(dictionary=dict_mock, explainer=_DetailExplainer())
        orig_on_done = ov._on_llm_done

        def _spy_done(key: str, text: str, ok: bool) -> None:
            orig_on_done(key, text, ok)
            done_evt.set()

        ov._llm_sig.done.disconnect()
        ov._llm_sig.done.connect(_spy_done)

        m = Morpheme(surface="裏切り", lemma="裏切り", reading="うらぎり", pos="名詞", meaning="")
        ov.show_result("裏切り", [m], QRect(0, 0, 300, 60), translation="배신")
        ov._on_chip_clicked(m)
        self._app.processEvents()

        # At t=0ms before LLM finishes: already has 속 리 + 音 リ + 訓 うら
        self.assertEqual(ov._d_kanji.text(), "裏   속 리  ·  音 リ  ·  訓 うら")

        gate.set()
        deadline = time.monotonic() + 2.0
        while not done_evt.is_set() and time.monotonic() < deadline:
            self._app.processEvents()
            time.sleep(0.01)
        self._app.processEvents()
        self.assertTrue(done_evt.is_set())

        # After LLM detail completes: jamdict readings MUST NOT be overwritten
        self.assertEqual(ov._d_kanji.text(), "裏   속 리  ·  音 リ  ·  訓 うら")
        self.assertNotIn("ばっく", ov._d_kanji.text())
        self.assertIn("[핵심] 배신, 배반", ov._d_llm.text())
        self.assertIn("[문맥] 믿음을 저버린", ov._d_llm.text())
        ov._llm_sig.done.disconnect()
        ov.close()


if __name__ == "__main__":
    unittest.main()
