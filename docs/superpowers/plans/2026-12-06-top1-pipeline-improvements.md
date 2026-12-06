# Implementation Plan: Top 1 Pipeline Improvements (`screen-translater`)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Decouple one-shot VLM JSON output to `sentence` + `translation` only, stream local `fugashi` + `jamdict` + `hanja_kr.json` word chips immediately upon `sentence` completion, enforce Gemini 3.5+ API specs (`media_resolution`, `thinking_level`, Structured Outputs, text-first multimodal order), disable 2x upscale on VLM paths, and add a repetition loop guard.

**Architecture:** VLM (`gemini-3.5-flash-lite` via `google-genai`) streams lightweight `{"sentence","translation"}` JSON; as soon as `sentence` closes (`sentence_done`), the worker thread builds word chips locally using thread-safe `Dictionary` + `tokenize` and renders them immediately via `Bridge.sentence_ready` while `translation` continues streaming.

**Tech Stack:** Python 3.11+, PySide6, `google-genai`, `fugashi` + `unidic-lite`, `jamdict`, Pillow, `pytest`/`unittest`.

---

## 0. Save Plan & Environment Check
1. Save this plan to `docs/superpowers/plans/2026-12-06-top1-pipeline-improvements.md`.
2. Check Python test runner and installed packages in the workspace:
   - Check `python3`, `pytest`, and whether `google-genai` is installed.
   - If `google-genai` is installed, inspect `google.genai.__version__`, `types.Part.from_bytes`, `types.GenerateContentConfig`, `types.ThinkingConfig`, `types.MediaResolution` / `types.PartMediaResolution`. If not installed in Termux, support both real `google-genai` SDK and existing test stubs cleanly.

---

## 1. Config & `.env.example` (`config.py`, `.env.example`)
- In `config.py`:
  - Add `VALID_VISION_MEDIA_RESOLUTIONS = ("low", "medium", "high")`.
  - Add helper `_env_media_resolution(name: str = "VISION_MEDIA_RESOLUTION", default: str = "medium") -> str`.
  - Export `VISION_MEDIA_RESOLUTION = _env_media_resolution()`.
- In `.env.example`:
  - Add commented `VISION_MEDIA_RESOLUTION=medium` (`low` / `medium` / `high`).

---

## 2. LLM Backend: Lightweight Schema, Vertical Rule, Repetition Guard, Gemini 3.5+ API Spec, Cache v2 (`llm/backend.py`, `ocr/vision.py`)
- `CACHE_SCHEMA_VERSION = "v2"`
- `ONE_SHOT_SCENE_SCHEMA` with `sentence` and `translation` required string properties.
- Update `ONE_SHOT_VISION_PROMPT` with vertical text rule at top and 2-field output (`sentence`, `translation`), keeping Korean/Japanese-only rules (`"영어"`, `"로마자"`).
- Update `ONE_SHOT_TEXT_PROMPT` to 2-field output (`sentence`, `translation`).
- `sanitize_repetition_loop(text: str) -> str`: truncate 4+ consecutive phrase loops (2+ chars) and 5+ consecutive single-char loops while preserving normal 2-3x expressions (`わくわく`, `どんどん`, `あああ`).
- `extract_partial_scene_state(raw: str) -> tuple[str, str, bool]` returning `(sentence, translation, sentence_done)` and keeping `extract_partial_scene(raw)` 2-tuple compatibility.
- `resolve_vision_media_resolution`, `build_gemini_image_part`, `build_gemini_config` (removing `temperature`, `top_p`, `top_k`, `candidate_count`, `thinking_budget`, model prefill; setting `thinking_level="minimal"` for 3.5 / `"low"` for Gemini 4; `response_json_schema=ONE_SHOT_SCENE_SCHEMA` for one-shot JSON calls).
- Text prompt before image part in `[ONE_SHOT_VISION_PROMPT, part]` and `[OCR_PROMPT, part]`.
- Cache key versioning (`v2:{resolution}:{md5}` and `scene:v2:{sentence}`).

---

## 3. Disable 2× Upscale on VLM Path (`ocr/preprocess.py`, `ocr/manga.py`, `llm/backend.py`)
- Add `prepare_ocr_image(img, *, for_vlm: bool = False)` in `ocr/preprocess.py`.
- Use `prepare_ocr_image(image, for_vlm=False)` in `MangaOcrEngine.ocr`.
- Remove `UnsharpMask` from `encode_image_for_vision` while keeping `webp_quality >= 92` for small captures and `max_dim` downscaling.

---

## 4. Thread-Safe Local Morph + Dictionary Chip Builder (`morph/tokenizer.py`, `dictionary/lookup.py`)
- Add `kanji: str = ""` as the last field on `Morpheme`.
- Thread-local `Jamdict()` and `RLock` cache guards in `Dictionary`.
- Add `format_kanji_breakdown(text, dictionary=None)` and `build_local_word_chips(sentence, dictionary=None)`.

---

## 5. 2-Stage Streaming Coordinator & Instant Chip Rendering (`main.py`, `ui/overlay.py`)
- Add `Bridge.sentence_ready` signal and `CaptureCoordinator.on_sentence_ready` with `req_id` guard.
- Emit `sentence_ready` as soon as `sentence_done` is True in `_analyze_capture`; remove automatic post-capture `prefetch_explanations` background task.
- Add `Overlay.show_sentence_chips` and non-disruptive `Overlay.show_result` chip/panel preservation when `sentence` matches streamed chips.

---

## 6. Tests & Verification
- Update `tests/test_korean_only_output.py` and `tests/test_low_difficulty_features.py`.
- Create `tests/test_top1_pipeline_improvements.py` and run full `pytest` / `unittest` suite.
