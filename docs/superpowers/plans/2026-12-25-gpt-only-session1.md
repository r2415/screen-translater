# GPT-Only Session 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `gpt-6-luna` 1급 계약을 `config.py`, `OpenAIExplainer`(`llm/backend.py`), `OpenAIVisionOcr`(`ocr/vision.py`)로 승격하고, 공통 테스트 6개 파일의 `GeminiExplainer`·`google.genai` 결합을 제거하면서 세션 2 호환 테스트를 전부 통과시킨다.

**Architecture:** `OpenAIExplainer`를 공식 OpenAI 엔드포인트·`gpt-6-luna` 1급 계약이 기본 활성화된 본체 클래스로 신설하고, 구 compat 기본값(`luna_fallback=False`, `OPENAI_BASE_URL`, `GEMINI_TIMEOUT_MS`, HTTP 400 재시도/스트림 폴백)은 세션 2에서 삭제할 임시 호환 서브클래스 `OpenAICompatExplainer(OpenAIExplainer)`에 격리한다. `config.py`에 동적 조회 헬퍼 3종을 추가하고 `OpenAIVisionOcr`를 새 상수·헬퍼로 전환한 뒤, `tests/test_openai_backend.py`로 1급 계약을 고정하고 공통 테스트 6개 파일을 `OpenAIExplainer`로 이관한다.

**Tech Stack:** Python 3.11+ (원격 Linux VM 3.12), stdlib `urllib`/`json`/`unittest`, Pillow, PySide6(`tests.test_ui_fixes._install_qt_stubs_if_needed` 스텁 호환), `pytest`, `ruff`.

**Spec:** `docs/superpowers/specs/2026-12-25-gpt-only-session1-design.md`

## Global Constraints

- `DEFAULT_OPENAI_MODEL = "gpt-6-luna"`, `DEFAULT_OPENAI_TIMEOUT_MS = 30000`, `OPENAI_API_BASE_URL = "https://api.openai.com/v1"`.
- 1급 토큰 상한 및 스키마: `OPENAI_SCENE_MAX_COMPLETION_TOKENS = 4096`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS = 2048`, `OPENAI_REFINE_MAX_COMPLETION_TOKENS = 8192`, `SCENE_RESPONSE_FORMAT`(strict `json_schema`, `name="scene_analysis"`), `temperature = 0.2`, `reasoning_effort = "none"`, `require_complete = True`.
- 보안: `OpenAIExplainer(base_url=None)`은 `OPENAI_BASE_URL` 환경변수를 읽지 않고 공식 URL만 사용하며, 명시된 `base_url`(빈 문자열·원격 `http://` 포함)은 항상 `validate_openai_base_url()`과 `_NoRedirectHandler`를 통과한다.
- 세션 2 호환 경계 보존: `OpenAICompatExplainer`(`luna_fallback=False` 기본), `LUNA_*` 별칭 5종(`LUNA_SCENE_MAX_COMPLETION_TOKENS`, `LUNA_TEXT_MAX_COMPLETION_TOKENS`, `LUNA_REFINE_MAX_COMPLETION_TOKENS`, `LUNA_SCENE_RESPONSE_FORMAT`, `LUNA_FALLBACK_MODEL`), `openai_chat_payload(..., luna_fallback=False)`, `OpenAIVisionOcr(..., luna_fallback=False)`의 `OPENAI_BASE_URL` 읽기, `build_explainer()`, `build_vision_ocr()`, `GEMINI_*` 상수·클래스를 삭제하거나 깨뜨리지 않는다.
- 비범위 파일 무수정: `main.py`, `ocr/__init__.py`, `ui/`, `review/`, `tests/test_fallback.py`, `tests/test_luna_fallback.py`, `tests/test_p2_regressions.py`, `tests/test_release_fixes.py`, `tests/test_openai_url_security.py`, `tests/test_auto_refine_pipeline.py`, `tests/test_medium_difficulty_features.py`.
- 검증 게이트: `ruff check .` 0 에러, Windows `.venv`에서 `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest -q` 전체 통과(Linux VM에서는 비-Qt + Qt 스텁 단위 테스트 통과), 이관된 공통 테스트 6개 내 `google.genai`/`GeminiExplainer`/`GeminiFallbackExplainer`/`OpenAICompatExplainer` 참조 0건.

## Review Focus

1. **비정상/공백/0/음수 환경변수 (`OPENAI_TIMEOUT_MS=""|"  "|"abc"|"0"|"-500"`, `OPENAI_MODEL="  "`, `OPENAI_API_KEY=" sk-x "`)**: 예외 없이 `30000`, `"gpt-6-luna"`, `"sk-x"`로 안전 정규화 → Task 1 `test_config_openai_helpers_and_defaults`.
2. **`OPENAI_BASE_URL` 누출·명시 `base_url=""`·비양수 `timeout_sec<=0`**: `OpenAIExplainer(api_key="k")`는 `OPENAI_BASE_URL`을 무시해 공식 URL 고정, `base_url=""`은 `ValueError` 즉시 발생, `timeout_sec<=0`은 `get_openai_timeout_ms() / 1000.0` 폴백 → Task 2 `test_openai_explainer_endpoint_security_and_timeout_guards`.
3. **비정상 응답(`delta.refusal`, `[DONE]` 누락, `finish_reason="length"`, 빈 스트림, HTTP 400/429)**: `OpenAIExplainer`는 재전송·비스트림 폴백·캐시 저장 없이 1회 호출로 종료하고, `refine_words_batch`는 `length`에서만 `ResponseTruncatedError`를 전파하며 `refusal`/`content_filter`는 `{}` 반환 → Task 2 `test_openai_explainer_stream_and_error_guards`, `test_openai_explainer_refinement_truncation_and_refusal`.
4. **타임아웃 경계 및 compat 격리**: `OpenAIExplainer`와 `OpenAIVisionOcr`는 `GEMINI_VISION_TIMEOUT_MS`를 무시하고 `OPENAI_TIMEOUT_MS`만 반영하는 반면, 임시 `OpenAICompatExplainer(luna_fallback=False)`는 `GEMINI_TIMEOUT_MS`·`OPENAI_BASE_URL`·4인자 `post_openai_chat` 호출 시그니처를 유지하고 `base_url=""`는 `ValueError` 발생 → Task 2 `test_compat_subclass_preserves_legacy_timeout_and_empty_base_url_error`, Task 3 `test_openai_vision_ocr_uses_promoted_model_timeout_and_tokens`.
5. **인스턴스 딕셔너리 모킹 훅(`_chat`/`_call_text_llm`)과 Qt 스텁 호환**: 2인자 `_chat`/`_call_text_llm` 모킹이 `OpenAIExplainer` 전 경로에서 정상 동작하며, 이관된 UI 포함 테스트가 Qt 스텁 및 실제 `PySide6` 환경 모두에서 깨지지 않음 → Task 2 `test_openai_explainer_preserves_instance_mock_hooks`, Task 5 검증.

## File Structure

| 파일 | 변경 | 책임 |
|---|---|---|
| `config.py` | 수정 | `gpt-6-luna` 기본값, `DEFAULT_OPENAI_TIMEOUT_MS`, 동적 조회 헬퍼 3종(`get_openai_*`) 추가 |
| `llm/backend.py` | 수정 | 1급 상수·`LUNA_*` 임시 별칭, `openai_chat_payload` 기본값 승격, `OpenAIExplainer` 본체 신설, 임시 `OpenAICompatExplainer(OpenAIExplainer)` 격리 |
| `ocr/vision.py` | 수정 | `OpenAIVisionOcr`의 `get_openai_model()`, `get_openai_timeout_ms()`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS` 전환 |
| `tests/test_openai_backend.py` | 생성 | `config` 헬퍼·`OpenAIExplainer` 1급 계약·임시 compat 경계·`OpenAIVisionOcr` 승격 검증 |
| `tests/test_image_cache.py` | 수정 | `GeminiExplainer`/`mock_google` 제거, `OpenAIExplainer` 이미지 캐시 검증으로 이관 |
| `tests/test_prefetch.py` | 수정 | `mock_google` 제거, `OpenAIExplainer` + `_chat` 모킹으로 이관 |
| `tests/test_llm_refine.py` | 수정 | `Gemini*`/`mock_google` 제거, `OpenAIExplainer` 정제·파서 검증 유지 |
| `tests/test_low_difficulty_features.py` | 수정 | `test_needs_prefetch_and_skips_preexplained_words`를 `OpenAIExplainer`로 이관 |
| `tests/test_high_difficulty_features.py` | 수정 | `_fake_google_modules` 제거, `test_similar_dialogue_images_are_analyzed_separately`를 `OpenAIExplainer`로 이관 |
| `tests/test_korean_only_output.py` | 수정 | `Gemini*` 모킹 제거, `OpenAIExplainer` 1급 계약 및 영어 제거 단일 검증으로 통합 |

---

### Task 1: `config.py` 기본 모델 승격 및 동적 조회 헬퍼 추가

**Files:**
- Modify: `config.py:120-129`
- Test: `tests/test_openai_backend.py` (생성)

**Interfaces:**
- Consumes: `os.environ`, `collections.abc.Mapping` (기존 임포트)
- Produces:
  - `DEFAULT_OPENAI_MODEL = "gpt-6-luna"`
  - `DEFAULT_OPENAI_TIMEOUT_MS = 30000`
  - `get_openai_api_key(env: Mapping[str, str] | None = None) -> str`
  - `get_openai_model(env: Mapping[str, str] | None = None) -> str`
  - `get_openai_timeout_ms(env: Mapping[str, str] | None = None) -> int`
  - `OPENAI_API_KEY: str`, `OPENAI_MODEL: str`, `OPENAI_TIMEOUT_MS: int`
  - `LUNA_FALLBACK_MODEL = DEFAULT_OPENAI_MODEL` (세션 2까지 유지)

- [ ] **Step 1: `tests/test_openai_backend.py`에 실패 테스트 `TestOpenAIConfigHelpers.test_config_openai_helpers_and_defaults` 작성**

```python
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
```

- [ ] **Step 2: 테스트 실패 확인**

Run: `python3 -m unittest tests/test_openai_backend.py -v`
Expected: FAIL (`AssertionError: 'gpt-5.4-nano' != 'gpt-6-luna'` 또는 `AttributeError: module 'config' has no attribute 'DEFAULT_OPENAI_TIMEOUT_MS'`)

- [ ] **Step 3: `config.py:120-129` 구현**

`is_supabase_configured`와 동일하게 `source = os.environ if env is None else env` 패턴을 사용한다. `get_openai_timeout_ms`는 `str(source.get("OPENAI_TIMEOUT_MS") or "").strip()`을 `int()`로 파싱하되 `ValueError`이거나 `<= 0`이면 `DEFAULT_OPENAI_TIMEOUT_MS`를 반환한다. 모듈 상수 `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_TIMEOUT_MS`는 헬퍼 호출로 초기화하고 `LUNA_FALLBACK_MODEL = DEFAULT_OPENAI_MODEL`과 `OPENAI_BASE_URL`은 세션 2까지 유지한다.

- [ ] **Step 4: 테스트 및 린트 통과 확인**

Run: `python3 -m unittest tests/test_openai_backend.py -v && ruff check config.py tests/test_openai_backend.py`
Expected: `Ran 1 test ... OK` 및 `All checks passed!`

- [ ] **Step 5: 커밋**

```bash
git add config.py tests/test_openai_backend.py
git commit -m "feat(config): promote gpt-6-luna default and dynamic OpenAI helpers"
```

---

### Task 2: `llm/backend.py` 1급 상수·`OpenAIExplainer` 승격 및 임시 `OpenAICompatExplainer` 격리

**Files:**
- Modify: `llm/backend.py:37-48, 435-497, 1066-1104, 1322-1579`
- Test: `tests/test_openai_backend.py`

**Interfaces:**
- Consumes: Task 1의 `DEFAULT_OPENAI_MODEL`, `OPENAI_API_BASE_URL`, `GEMINI_TIMEOUT_MS`, `LUNA_FALLBACK_MODEL`, `get_openai_model`, `get_openai_timeout_ms`
- Produces:
  - `OPENAI_SCENE_MAX_COMPLETION_TOKENS = 4096`
  - `OPENAI_TEXT_MAX_COMPLETION_TOKENS = 2048`
  - `OPENAI_REFINE_MAX_COMPLETION_TOKENS = 8192`
  - `SCENE_RESPONSE_FORMAT: dict[str, object]` (기존 `LUNA_SCENE_RESPONSE_FORMAT`의 strict `json_schema` 정의)
  - 임시 별칭: `LUNA_SCENE_MAX_COMPLETION_TOKENS`, `LUNA_TEXT_MAX_COMPLETION_TOKENS`, `LUNA_REFINE_MAX_COMPLETION_TOKENS`, `LUNA_SCENE_RESPONSE_FORMAT`
  - `openai_chat_payload(model: str, messages: list[dict], *, temperature: float, luna_fallback: bool = True, max_completion_tokens: int | None = None, response_format: dict | None = None) -> dict`
  - `OpenAIExplainer(api_key: str, base_url: str | None = None, model: str | None = None, timeout_sec: float | None = None)`
  - 임시 `OpenAICompatExplainer(OpenAIExplainer)` (`__init__(..., *, luna_fallback: bool = False)`)

- [ ] **Step 1: `tests/test_openai_backend.py`에 실패 테스트 `TestOpenAIExplainerContract` 추가**

아래 6개 테스트 메서드를 추가한다(공통 헬퍼 `_completion(content, finish_reason="stop")` 및 `_stream(*chunks, finish_reason="stop", done=True)` 사용, `_OPENAI_URL_OPENER` 모킹):
- `test_openai_explainer_endpoint_security_and_timeout_guards`:
  - `OPENAI_BASE_URL="https://evil.example/v1"`, `GEMINI_VISION_TIMEOUT_MS="5000"`, `OPENAI_MODEL="gpt-6-custom"`, `OPENAI_TIMEOUT_MS="12000"` 환경에서 `OpenAIExplainer(api_key=" k ")` 생성 시 `_api_key == "k"`, `_base_url == "https://api.openai.com/v1"`, `_model == "gpt-6-custom"`, `_timeout == 12.0`.
  - `base_url=""` 및 `base_url="http://example.com/v1"` → `ValueError`.
  - `base_url="http://127.0.0.1:11434/v1"` → 허용.
  - `timeout_sec=0` 및 `timeout_sec=-1` → `12.0` (`get_openai_timeout_ms() / 1000.0`) 폴백.
- `test_openai_explainer_payload_contracts_all_paths`:
  - `openai_chat_payload("gpt-6-luna", [], temperature=0.2, max_completion_tokens=2048)`는 기본으로 `reasoning_effort == "none"`, `max_completion_tokens == 2048` 포함; `luna_fallback=False` 명시 시 `reasoning_effort`, `max_completion_tokens`, `response_format` 미포함.
  - `translate`, `explain_detail`: `temperature == 0.2`, `reasoning_effort == "none"`, `max_completion_tokens == 2048`, `response_format` 미포함.
  - `prefetch_explanations`: `max_completion_tokens == 4096`, `response_format == {"type": "json_object"}`.
  - `analyze_text`, `analyze_image`, `analyze_image_stream`: `max_completion_tokens == 4096`, `response_format == backend.SCENE_RESPONSE_FORMAT`.
  - `refine_words_batch`: `max_completion_tokens == 8192`, `response_format == {"type": "json_object"}`.
  - 비스트리밍 6경로 모두 `post_openai_chat` 호출 시 `require_complete=True` 전달 확인(특히 `refusal` + `finish_reason="stop"` 응답에서 `translate`가 `""` 반환).
- `test_openai_explainer_stream_and_error_guards`:
  - `analyze_image`, `analyze_image_stream` 각각 HTTP 400 및 429 발생 시 `opener.open.call_count == 1`로 `HTTPError` 그대로 전파.
  - 빈 스트림, `[DONE]` 누락, `finish_reason="length"`, `delta.refusal` 응답 시 각각 `SceneAnalysis()` 반환, `opener.open.call_count == 1`, 캐시 미저장(다음 호출 시 다시 요청).
  - `on_partial` 안에서 `cancelled=True`로 전환하면 `SceneAnalysis()` 반환 및 캐시 미저장.
- `test_openai_explainer_refinement_truncation_and_refusal`:
  - `finish_reason="length"` → `ResponseTruncatedError` 발생.
  - `message.refusal` 존재 및 `finish_reason="content_filter"` → `{}` 반환.
- `test_openai_explainer_preserves_instance_mock_hooks`:
  - 2인자 `_chat(messages, json_mode=False)` 인스턴스 모킹으로 `explain`, `analyze_text`, `analyze_image`, `analyze_image_stream`, `refine_words_batch` 성공.
  - 2인자 `_call_text_llm(prompt, json_mode=False)` 인스턴스 모킹으로 `prefetch_explanations`, `analyze_text`, `refine_words_batch` 성공.
- `test_compat_subclass_preserves_legacy_timeout_and_empty_base_url_error`:
  - `OPENAI_BASE_URL="https://compat.example/v1"`, `OPENAI_TIMEOUT_MS="12000"` 환경에서 `OpenAICompatExplainer("k", luna_fallback=False)`는 `_base_url == "https://compat.example/v1"`, `_timeout == backend.GEMINI_TIMEOUT_MS / 1000.0`, 4인자 `post_openai_chat(url, key, payload, timeout)` 호출(extra kwargs 없음), `base_url=""` 시 `ValueError`.
  - `OpenAICompatExplainer("k", luna_fallback=True)`는 `_base_url == "https://api.openai.com/v1"`, `_model == "gpt-6-luna"`, `_timeout == 12.0`이며 `analyze_image_stream`에서 `SCENE_RESPONSE_FORMAT` 및 HTTP 400 무재시도 동작(`super()` 위임 확인).

- [ ] **Step 2: 테스트 실패 확인**

Run: `python3 -m unittest tests/test_openai_backend.py -v`
Expected: FAIL (`AttributeError: module 'llm.backend' has no attribute 'OpenAIExplainer'`)

- [ ] **Step 3: `llm/backend.py` 구현**

1. `config` 임포트 블록(`llm/backend.py:37-48`)에 `get_openai_model`, `get_openai_timeout_ms` 추가(`DEFAULT_OPENAI_MODEL`, `GEMINI_TIMEOUT_MS`, `LUNA_FALLBACK_MODEL` 등은 세션 2까지 유지).
2. 상수 승격(`llm/backend.py:435-473`): `OPENAI_SCENE_MAX_COMPLETION_TOKENS`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS`, `OPENAI_REFINE_MAX_COMPLETION_TOKENS`, `SCENE_RESPONSE_FORMAT`를 정식 정의하고 `LUNA_*` 4개를 별칭으로 유지한다.
3. `openai_chat_payload` 시그니처(`llm/backend.py:476-496`): `luna_fallback: bool = True`를 기본값으로 변경.
4. `_CachedTextExplainer`(`llm/backend.py:1070, 1102`): `OPENAI_REFINE_MAX_COMPLETION_TOKENS`, `SCENE_RESPONSE_FORMAT` 참조로 교체.
5. `OpenAIExplainer(_CachedTextExplainer)` 구현:
   - `__init__`: `self._base_url = validate_openai_base_url(OPENAI_API_BASE_URL if base_url is None else base_url)` (`OPENAI_BASE_URL` 미참조), `self._model = (model or "").strip() or get_openai_model()`, `self._timeout = float(timeout_sec) if (timeout_sec is not None and timeout_sec > 0) else (get_openai_timeout_ms() / 1000.0)`.
   - `_call_text_llm`, `_chat`, `analyze_image`, `analyze_image_stream`: Spec §5.2 계약표 그대로 1급 동작(항상 `reasoning_effort="none"`, `temperature=0.2`, 용도별 `max_completion_tokens`, `SCENE_RESPONSE_FORMAT`/json_object/없음, `require_complete=True`, HTTP 400 재시도·비스트림 폴백 금지, 스트림 `delta.refusal`/`not done`/`finish_reason != "stop"`/빈 결과 → `SceneAnalysis()`, 예외는 취소 시에만 삼키고 나머지 전파) 구현. `"_chat" in self.__dict__` 테스트 훅 유지.
6. 임시 호환 서브클래스 `OpenAICompatExplainer(OpenAIExplainer)` 구현:
   - `luna_fallback=True`이면 `super().__init__(api_key, base_url=OPENAI_API_BASE_URL, model=LUNA_FALLBACK_MODEL, timeout_sec=timeout_sec)`로 초기화하고 `_chat()`·`analyze_image_stream()`은 `super()`로 그대로 위임한다(중복 구현 금지).
   - `luna_fallback=False`이면 `resolved_base_url = base_url if base_url is not None else os.environ.get("OPENAI_BASE_URL", OPENAI_API_BASE_URL)`, `resolved_model = (model or "").strip() or get_openai_model()`, `resolved_timeout = float(timeout_sec) if (timeout_sec is not None and timeout_sec > 0) else (GEMINI_TIMEOUT_MS / 1000.0)`로 `super().__init__()` 호출. `_chat()`은 `openai_chat_payload(..., luna_fallback=False)` + `json_object` + **4인자** `post_openai_chat(self._base_url, self._api_key, payload, self._timeout, **post_kwargs)`(`post_kwargs`는 `raise_on_truncated=True`일 때만 추가 — `test_release_fixes.py:1032` 호환) + HTTP 400 `response_format` 제거 재시도 수행. `analyze_image_stream()`은 `json_object` + HTTP 400·비-인프라 예외·빈 스트림 시 `analyze_image()` 폴백 수행.
7. `build_explainer()`는 수정하지 않는다(기존 `OpenAICompatExplainer` 반환 유지).

- [ ] **Step 4: 신규 계약 테스트 + 기존 회귀 테스트 + 린트 통과 확인**

Run: `python3 -m unittest tests/test_openai_backend.py tests/test_luna_fallback.py tests/test_openai_url_security.py tests/test_llm_parser.py tests/test_fallback.py -v && ruff check llm/backend.py tests/test_openai_backend.py`
Expected: 전 테스트 `OK` 및 `All checks passed!`

- [ ] **Step 5: 커밋**

```bash
git add llm/backend.py tests/test_openai_backend.py
git commit -m "feat(llm): promote first-class OpenAIExplainer with GPT-6 Luna contract"
```

---

### Task 3: `ocr/vision.py` (`OpenAIVisionOcr`) 승격 상수·동적 헬퍼 적용

**Files:**
- Modify: `ocr/vision.py:15-34, 83-146`
- Test: `tests/test_openai_backend.py`

**Interfaces:**
- Consumes: Task 1의 `get_openai_model`, `get_openai_timeout_ms`; Task 2의 `OPENAI_TEXT_MAX_COMPLETION_TOKENS`
- Produces: `OpenAIVisionOcr` — `luna_fallback=False` 기본 모델 `get_openai_model()`(`"gpt-6-luna"`), 공통 타임아웃 `get_openai_timeout_ms() / 1000.0`(`timeout_sec > 0`이 아닌 경우; `GEMINI_VISION_TIMEOUT_MS` 무시), `max_completion_tokens=OPENAI_TEXT_MAX_COMPLETION_TOKENS`. `luna_fallback` 분기와 `OPENAI_BASE_URL` compat, `GeminiVisionOcr`용 `GEMINI_TIMEOUT_MS` 임포트, `build_vision_ocr()`는 세션 2까지 유지.

- [ ] **Step 1: `tests/test_openai_backend.py`에 `TestOpenAIVisionOcrPromotion.test_openai_vision_ocr_uses_promoted_model_timeout_and_tokens` 추가**

검증 항목:
- `GEMINI_VISION_TIMEOUT_MS="5000"`, `OPENAI_TIMEOUT_MS="14000"`, `OPENAI_MODEL="  "` 환경에서 `OpenAIVisionOcr("k")`의 `_model == "gpt-6-luna"`, `_timeout == 14.0`, `timeout_sec=0`/`-2`도 `14.0` 폴백.
- `OPENAI_MODEL="gpt-6-alt"` 환경에서 `OpenAIVisionOcr("k")`의 `_model == "gpt-6-alt"`.
- `OPENAI_BASE_URL="https://compat.example/v1"` 환경에서 `OpenAIVisionOcr("k", luna_fallback=False)`는 `_base_url == "https://compat.example/v1"` 유지.
- `OpenAIVisionOcr("k", luna_fallback=True)`로 `ocr(image)` 호출 시 `_OPENAI_URL_OPENER` 페이로드에 `model == "gpt-6-luna"`, `temperature == 0.0`, `reasoning_effort == "none"`, `max_completion_tokens == 2048` 검증.

- [ ] **Step 2: 테스트 실패 확인**

Run: `python3 -m unittest tests/test_openai_backend.py -v`
Expected: FAIL (`_model == 'gpt-5.4-nano'` 또는 `_timeout == 30.0 != 14.0`)

- [ ] **Step 3: `ocr/vision.py:15-34, 83-146` 수정**

- `config` 임포트에서 미사용이 되는 `DEFAULT_OPENAI_MODEL`을 제거하고 `get_openai_model`, `get_openai_timeout_ms`를 추가한다(`GeminiVisionOcr` 56행이 사용하므로 `GEMINI_TIMEOUT_MS` 임포트는 유지).
- `llm.backend` 임포트에서 `LUNA_TEXT_MAX_COMPLETION_TOKENS`를 `OPENAI_TEXT_MAX_COMPLETION_TOKENS`로 교체하고 132행 사용처를 수정한다.
- `OpenAIVisionOcr.__init__`에서 `luna_fallback=False`일 때 `self._model = (model or "").strip() or get_openai_model()`, 공통으로 `self._timeout = float(timeout_sec) if (timeout_sec is not None and timeout_sec > 0) else (get_openai_timeout_ms() / 1000.0)`로 갱신한다.

- [ ] **Step 4: 테스트 및 린트 통과 확인**

Run: `python3 -m unittest tests/test_openai_backend.py tests/test_luna_fallback.py tests/test_openai_url_security.py -v && ruff check ocr/vision.py tests/test_openai_backend.py`
Expected: 전 테스트 `OK` 및 `All checks passed!`

- [ ] **Step 5: 커밋**

```bash
git add ocr/vision.py tests/test_openai_backend.py
git commit -m "refactor(ocr): adopt promoted OpenAI helpers and constants in OpenAIVisionOcr"
```

---

### Task 4: 순수 Python 공통 테스트 3개 이관

**Files:**
- Modify: `tests/test_image_cache.py`
- Modify: `tests/test_prefetch.py`
- Modify: `tests/test_llm_refine.py`

**Interfaces:**
- Consumes: Task 2의 `OpenAIExplainer`
- Produces: `google.genai`, `GeminiExplainer`, `GeminiFallbackExplainer`, `OpenAICompatExplainer` 참조가 0건인 순수 Python 공통 테스트 3종.

- [ ] **Step 1: 테스트 3개 파일 수정**

- `tests/test_image_cache.py`: `mock_google`/`mock_genai` 및 `test_identical_image_uses_cache` 삭제, `test_openai_compat_identical_image_uses_cache`를 `OpenAIExplainer` 기반 `test_openai_identical_image_uses_cache`로 갱신, `test_encode_image_for_vision_zero_dimension_guard` 유지.
- `tests/test_prefetch.py`: `mock_google`/`mock_genai` 삭제, 2개 테스트 모두 `OpenAIExplainer` + `explainer._chat = MagicMock(...)`로 이관하고 `test_prefetch_filters_particles_and_punctuation`에서 `prompt_called = explainer._chat.call_args[0][0][-1]["content"]`로 `"단어 목록: 本"` 검증.
- `tests/test_llm_refine.py`: `mock_google`/`mock_genai`, 미사용 `patch`/`RefinedEntry`, `test_gemini_refine_words_batch`, `test_gemini_fallback_refine_words_batch` 삭제, `OpenAICompatExplainer` 임포트 및 테스트를 `OpenAIExplainer`(`test_openai_refine_words_batch`)로 이관, 파서 및 기본 `Explainer` 테스트 4건 유지.

- [ ] **Step 2: 테스트, 금지 참조 0건, 린트 확인**

Run:
```bash
python3 -m unittest tests/test_image_cache.py tests/test_prefetch.py tests/test_llm_refine.py -v
ruff check tests/test_image_cache.py tests/test_prefetch.py tests/test_llm_refine.py
! rg -n "google\.genai|GeminiExplainer|GeminiFallbackExplainer|OpenAICompatExplainer" tests/test_image_cache.py tests/test_prefetch.py tests/test_llm_refine.py
```
Expected: 테스트 `OK`, `All checks passed!`, `rg` 매치 0건(종료 코드 0).

- [ ] **Step 3: 커밋**

```bash
git add tests/test_image_cache.py tests/test_prefetch.py tests/test_llm_refine.py
git commit -m "test: migrate image cache, prefetch, and refine tests to OpenAIExplainer"
```

---

### Task 5: Qt 포함 공통 테스트 3개 이관 및 세션 1 최종 검증 게이트

**Files:**
- Modify: `tests/test_low_difficulty_features.py:17-25, 55-74`
- Modify: `tests/test_high_difficulty_features.py:1-22, 45-83, 322-365`
- Modify: `tests/test_korean_only_output.py:1-95, 146-206, 333-369`

**Interfaces:**
- Consumes: Task 2의 `OpenAIExplainer`, `OPENAI_SCENE_MAX_COMPLETION_TOKENS`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS`, `SCENE_RESPONSE_FORMAT`
- Produces: 이관 완료된 공통 테스트 6개 파일 전체에서 `google.genai`, `GeminiExplainer`, `GeminiFallbackExplainer`, `OpenAICompatExplainer` 참조 0건.

- [ ] **Step 1: 테스트 3개 파일 수정**

- `tests/test_low_difficulty_features.py`: `GeminiExplainer` 임포트를 `OpenAIExplainer`로 교체하고, `test_needs_prefetch_and_skips_preexplained_words`에서 `mock_google`/`mock_genai`/`patch.dict` 제거 후 `explainer = OpenAIExplainer(api_key="fake-key")`, `explainer._chat = MagicMock(return_value='{"行く": "가다"}')`로 이관(`prompt_called = explainer._chat.call_args[0][0][-1]["content"]`).
- `tests/test_high_difficulty_features.py`: 미사용 `sys`, `types`, `_fake_google_modules` 삭제, `GeminiExplainer` 임포트를 `OpenAIExplainer`로 교체, `test_similar_dialogue_images_are_analyzed_separately`에서 `patch.dict(sys.modules, ...)` 제거 후 `OpenAIExplainer` + `explainer._chat = MagicMock(...)`로 이관(`explainer._chat.call_count == 1`).
- `tests/test_korean_only_output.py`: 미사용 `sys`, `types`, `_fake_google_modules_recording`, `GeminiExplainer`, `GeminiFallbackExplainer`, `OpenAICompatExplainer` 삭제; `OPENAI_SCENE_MAX_COMPLETION_TOKENS`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS`, `OpenAIExplainer`, `SCENE_RESPONSE_FORMAT` 임포트.
  - `test_parse_scene_json_and_refine_json_strip_english_glosses`: `OpenAIExplainer` + `_chat` 모킹으로 이관.
  - `test_prompts_and_system_instruction_forbid_english_and_set_temperature`: `post_openai_chat` 스파이(`def _fake_post(_url, _key, payload, _timeout, **kwargs):`)로 `translate("猫")`, `analyze_image(img)`, `analyze_image_stream(img)`(on_partial=None) 3건 호출을 기록해 모두 `kwargs.get("require_complete") is True`, `payload["temperature"] == 0.2`, `payload["reasoning_effort"] == "none"`, `payload["messages"][0] == {"role": "system", "content": SYSTEM_INSTRUCTION}` 및 경로별 `max_completion_tokens`(`OPENAI_TEXT_MAX_COMPLETION_TOKENS` / `OPENAI_SCENE_MAX_COMPLETION_TOKENS`)·`response_format`(미포함 / `SCENE_RESPONSE_FORMAT`) 단언.
  - `test_explain_detail_uses_structured_kanji_prompt_and_caches_separately`: `OpenAIExplainer` + `_chat` 모킹으로 이관하고 `GeminiFallbackExplainer` 위임 블록 삭제.

- [ ] **Step 2: 세션 1 최종 검증 게이트 실행**

Run (Linux 원격 VM):
```bash
ruff check .
! rg -n "google\.genai|GeminiExplainer|GeminiFallbackExplainer|OpenAICompatExplainer" \
  tests/test_image_cache.py tests/test_prefetch.py tests/test_low_difficulty_features.py \
  tests/test_high_difficulty_features.py tests/test_korean_only_output.py tests/test_llm_refine.py
QT_QPA_PLATFORM=offscreen python3 -m unittest \
  tests/test_openai_backend.py tests/test_image_cache.py tests/test_prefetch.py \
  tests/test_llm_refine.py tests/test_luna_fallback.py tests/test_openai_url_security.py \
  tests/test_llm_parser.py tests/test_fallback.py -v
QT_QPA_PLATFORM=offscreen python3 -m unittest \
  tests.test_low_difficulty_features.TestLowDifficultyFeatures.test_needs_prefetch_and_skips_preexplained_words \
  tests.test_high_difficulty_features.PerceptualDHashAndPersistentCacheTests.test_similar_dialogue_images_are_analyzed_separately -v
QT_QPA_PLATFORM=offscreen python3 -c "from tests.test_ui_fixes import _install_qt_stubs_if_needed; _install_qt_stubs_if_needed(); from PySide6.QtWidgets import QApplication; setattr(QApplication, 'instance', staticmethod(lambda: None)) if not hasattr(QApplication, 'instance') else None; import unittest; suite = unittest.defaultTestLoader.loadTestsFromNames(['tests.test_korean_only_output.KoreanOnlyOutputTests.test_parse_scene_json_and_refine_json_strip_english_glosses', 'tests.test_korean_only_output.KoreanOnlyOutputTests.test_prompts_and_system_instruction_forbid_english_and_set_temperature', 'tests.test_korean_only_output.KoreanOnlyOutputTests.test_explain_detail_uses_structured_kanji_prompt_and_caches_separately']); res = unittest.TextTestRunner(verbosity=2).run(suite); raise SystemExit(0 if res.wasSuccessful() else 1)"
```
Expected: `All checks passed!`, 금지 참조 `rg` 0건, 모든 `unittest` `OK`.

Windows `.venv` 환경 전체 게이트(실행 가능 환경에서 추가 검증):
```powershell
$env:QT_QPA_PLATFORM='offscreen'
.venv\Scripts\python.exe -m pytest -q
```

- [ ] **Step 3: 커밋**

```bash
git add tests/test_low_difficulty_features.py tests/test_high_difficulty_features.py tests/test_korean_only_output.py
git commit -m "test: migrate remaining shared tests to OpenAIExplainer"
```
