# GPT 단일화 세션 1 설계 — GPT-6 Luna 코어 승격 및 공통 테스트 디커플링

2026-12-25 · `feat/gpt-only-luna-default` · 기준 커밋 `5feb812` · 상위 계획: [docs/2026-12-25-gpt-only-migration-plan.md](../../2026-12-25-gpt-only-migration-plan.md)

**작업 규모**: 중규모 단일 세션 작업 (코어 모듈 3개 승격 + 공통 테스트 6개 이관 + 1급 계약 테스트 신설; 전체 6개 세션 마이그레이션의 1단계)

## 1. 의도와 배경

현재 코드베이스에서 검증된 GPT-6 Luna 전용 방어 로직(`reasoning_effort="none"`, 용도별 `max_completion_tokens`, strict `json_schema`, `require_complete=True`, `refusal`/`length` 감지, 불필요한 재전송 차단)은 `llm/backend.py`와 `ocr/vision.py` 내부의 `if self._luna_fallback:` 분기 뒤에 묶여 있다. 또한 공통 기능 테스트 6개 파일이 여전히 `GeminiExplainer`와 `google.genai` 모킹에 기대고 있다.

세션 2에서 Gemini·멀티 키 폴백·비-GPT 호환 레이어를 원자적으로 삭제하기 전에, **세션 1에서 `gpt-6-luna` 1급 계약을 독립된 본체 클래스(`OpenAIExplainer`)와 설정 헬퍼로 먼저 정립·검증**하고 공통 테스트의 Gemini 결합을 미리 끊어 **매 세션 Green CI(`pytest -q`, `ruff check .`)**를 보장한다.

## 2. 목표 · 비목표 · 금지사항

### 목표
1. `config.py`의 기본 OpenAI 모델을 `"gpt-6-luna"`로 승격하고 `OPENAI_TIMEOUT_MS` 및 동적 조회 헬퍼(`get_openai_api_key`, `get_openai_model`, `get_openai_timeout_ms`)를 추가한다.
2. `llm/backend.py`에서 GPT-6 Luna 상수(`OPENAI_SCENE_MAX_COMPLETION_TOKENS`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS`, `OPENAI_REFINE_MAX_COMPLETION_TOKENS`, `SCENE_RESPONSE_FORMAT`)와 1급 본체 클래스 `OpenAIExplainer`를 정립한다.
3. `ocr/vision.py`의 `OpenAIVisionOcr`가 승격된 상수·모델·타임아웃 헬퍼를 사용하도록 정리한다.
4. 공통 기능 테스트 6개 파일을 `OpenAIExplainer` 기준으로 이관하고, 1급 계약 검증 테스트(`tests/test_openai_backend.py`)를 선행 생성한다.

### 비목표 (세션 2~6 범위 — 세션 1에서 건드리지 않음)
- `GeminiExplainer`, `GeminiKeyFallback`, `GeminiFallbackExplainer`, `GeminiVisionOcr`, `GeminiVisionFallbackOcr` 및 `build_explainer()` / `build_vision_ocr()` 선택 로직 삭제.
- `config.py`의 구 Gemini/폴백/`OPENAI_BASE_URL` 상수 삭제 및 `get_legacy_env_warning()` 추가.
- `main.py`, `ocr/__init__.py`, `ui/overlay.py`, `review/view.py`, `ocr/manga.py`, `ocr/fallback.py`, `ocr/preprocess.py`, `ocr/segment.py`, `spike.py`, `requirements-phase0.txt` 수정 또는 삭제.
- 세션 2 전용 테스트(`test_fallback.py`, `test_luna_fallback.py`, `test_p2_regressions.py`, `test_release_fixes.py`, `test_openai_url_security.py`, `test_auto_refine_pipeline.py`, `test_medium_difficulty_features.py`) 수정.
- `docs/TODO.md`의 `ST-054` 수정.

### 금지사항 (Anti-Goals)
- 세션 2 대상 테스트를 깨뜨려 Green CI를 해치는 변경(`OpenAICompatExplainer` 또는 `LUNA_*` 별칭 조기 삭제, `luna_fallback=False` 호환 동작 조기 제거).
- `validate_openai_base_url()` 및 `_NoRedirectHandler`의 HTTPS 강제·HTTP 3xx 리다이렉트 차단 보안 레이어 약화.
- 기존 GPT-6 Luna 방어 계약(`reasoning_effort="none"`, `temperature`, 토큰 상한 분리, strict `json_schema`, `require_complete=True`, `refusal`/`length` 감지, HTTP 400/빈 스트림 재전송 금지) 누락.

## 3. 제약 조건

### 세션 1↔세션 2 호환 경계
세션 2까지 수정하지 않는 아래 테스트 파일들이 그대로 통과해야 한다.
- `tests/test_luna_fallback.py`
- `tests/test_p2_regressions.py`
- `tests/test_release_fixes.py`
- `tests/test_openai_url_security.py`
- `tests/test_auto_refine_pipeline.py`
- `tests/test_medium_difficulty_features.py`

이를 위해 세션 2 전까지 다음 호환 인터페이스를 유지한다.
- `OpenAICompatExplainer` 심볼과 `luna_fallback: bool = False` 기본값
- `LUNA_SCENE_MAX_COMPLETION_TOKENS`, `LUNA_TEXT_MAX_COMPLETION_TOKENS`, `LUNA_REFINE_MAX_COMPLETION_TOKENS`, `LUNA_SCENE_RESPONSE_FORMAT`, `LUNA_FALLBACK_MODEL` 별칭
- `openai_chat_payload(..., luna_fallback=False)` 호출 시 `reasoning_effort`, `max_completion_tokens`, `response_format` 미삽입
- `OpenAICompatExplainer(..., luna_fallback=False)`의 compat 동작(`OPENAI_BASE_URL` 허용, `GEMINI_TIMEOUT_MS` 기본 타임아웃, HTTP 400 `response_format` 제거 재시도 및 스트림→비스트림 폴백, `json_object`, `finish_reason` 미강제, 4인자 `post_openai_chat(base_url, api_key, payload, timeout)` 호출 시그니처)
- `OpenAIVisionOcr(..., luna_fallback=False)`의 `OPENAI_BASE_URL` 읽기 동작
- `build_explainer()` / `build_vision_ocr()`의 기존 선택 규칙

### 보안 유지
- `OpenAIExplainer`는 런타임 기본 엔드포인트로 공식 `OPENAI_API_BASE_URL`(`https://api.openai.com/v1`)을 고정하고 `OPENAI_BASE_URL` 환경변수를 읽지 않는다.
- 테스트 주입용 `base_url` 인자는 항상 `validate_openai_base_url()` 검증과 `_NoRedirectHandler`를 거친다.

### 테스트 환경
- 최종 기준은 Windows `.venv`의 `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest -q` 및 `.venv\Scripts\ruff.exe check .` 전체 통과다.
- UI 모듈을 가져오는 테스트는 `tests.test_ui_fixes._install_qt_stubs_if_needed()` 스텁 환경 호환을 유지한다.

## 4. 검토한 접근안 (Approaches)

| 접근안 | 내용 | 트레이드오프 | 결정 |
|---|---|---|---|
| **안 A** | `OpenAIExplainer`를 GPT-6 Luna 1급 계약이 기본 활성화된 본체 클래스로 신설·승격하고, 구 compat 기본값(`luna_fallback=False`, `OPENAI_BASE_URL` 허용, HTTP 400 재시도/스트림 폴백)은 임시 호환 서브클래스 `OpenAICompatExplainer(OpenAIExplainer)`에 격리한다. | 세션 1 동안 임시 서브클래스 1개가 공존하지만, 세션 1 시점에 최종 `OpenAIExplainer` 계약을 먼저 검증하고 세션 2 Cutover에서는 서브클래스·`luna_fallback`·Gemini 삭제만 남으므로 위험이 크게 줄어든다. | **채택** |
| **안 B** | 기존 클래스 이름과 상수 별칭만 승격하고 동작 전환은 전부 세션 2로 이연한다. | 세션 1 diff는 작지만, 세션 1이 끝나도 `OpenAIExplainer`가 구 compat 동작으로 남아 1급 계약 검증과 대규모 삭제가 세션 2에 한꺼번에 몰린다. | 기각 |
| 직접 덮어쓰기 | 기존 `OpenAICompatExplainer` 기본 동작을 세션 1에서 즉시 strict Luna로 변경한다. | 세션 2 대상 테스트 4개 파일(6건 이상)이 즉시 실패해 Green CI 원칙을 위반한다. | 제외 |

## 5. 상세 설계

### 5.1 `config.py`
- 상수:
  - `DEFAULT_OPENAI_MODEL = "gpt-6-luna"` (기존 `"gpt-5.4-nano"`에서 승격)
  - `DEFAULT_OPENAI_TIMEOUT_MS = 30000`
- 동적 조회 헬퍼 3종 — 기존 `is_supabase_configured(env: Mapping[str, str] | None = None)` 패턴에 맞춰 `env` 선택 인자를 지원한다.
  - `get_openai_api_key(env: Mapping[str, str] | None = None) -> str`: `OPENAI_API_KEY`의 앞뒤 공백을 제거해 반환(미설정/공백이면 `""`).
  - `get_openai_model(env: Mapping[str, str] | None = None) -> str`: `OPENAI_MODEL`의 앞뒤 공백을 제거해 반환(미설정/공백이면 `DEFAULT_OPENAI_MODEL`).
  - `get_openai_timeout_ms(env: Mapping[str, str] | None = None) -> int`: `OPENAI_TIMEOUT_MS`를 정수로 파싱. 미설정·빈 문자열·비정수·`<= 0`이면 `DEFAULT_OPENAI_TIMEOUT_MS`(`30000`) 반환 *(설계자 판단: `0`이나 음수 타임아웃으로 즉시 실패/무한대기하는 오설정을 방지)*.
- 모듈 상수:
  - `OPENAI_API_KEY = get_openai_api_key()`
  - `OPENAI_MODEL = get_openai_model()`
  - `OPENAI_TIMEOUT_MS = get_openai_timeout_ms()`
- 임시 유지(세션 2에서 제거): `LUNA_FALLBACK_MODEL = DEFAULT_OPENAI_MODEL`, `OPENAI_BASE_URL`, 구 Gemini/폴백 상수 및 헬퍼.

### 5.2 `llm/backend.py`

#### 상수 승격
- 1급 상수:
  - `OPENAI_SCENE_MAX_COMPLETION_TOKENS = 4096`
  - `OPENAI_TEXT_MAX_COMPLETION_TOKENS = 2048`
  - `OPENAI_REFINE_MAX_COMPLETION_TOKENS = 8192`
  - `SCENE_RESPONSE_FORMAT`: 기존 `LUNA_SCENE_RESPONSE_FORMAT`의 strict `json_schema` 정의를 그대로 승격.
- 세션 2 제거용 임시 별칭:
  - `LUNA_SCENE_MAX_COMPLETION_TOKENS = OPENAI_SCENE_MAX_COMPLETION_TOKENS`
  - `LUNA_TEXT_MAX_COMPLETION_TOKENS = OPENAI_TEXT_MAX_COMPLETION_TOKENS`
  - `LUNA_REFINE_MAX_COMPLETION_TOKENS = OPENAI_REFINE_MAX_COMPLETION_TOKENS`
  - `LUNA_SCENE_RESPONSE_FORMAT = SCENE_RESPONSE_FORMAT`
- `_CachedTextExplainer.refine_words_batch()`와 `analyze_text()`는 새 상수(`OPENAI_REFINE_MAX_COMPLETION_TOKENS`, `SCENE_RESPONSE_FORMAT`)를 참조한다.

#### `openai_chat_payload(...)`
- `luna_fallback: bool = True`를 기본값으로 승격한다(생략 시 1급 계약 적용: `reasoning_effort="none"`, 지정된 `max_completion_tokens`, 지정된 `response_format` 포함).
- `luna_fallback=False`를 명시 전달하는 호환 호출(`OpenAICompatExplainer`, `tests/test_luna_fallback.py`)은 기존 동작(`temperature`만 포함)을 그대로 유지한다.

#### `OpenAIExplainer(_CachedTextExplainer)` (1급 본체)
- 생성자 시그니처:
  ```python
  def __init__(
      self,
      api_key: str,
      base_url: str | None = None,
      model: str | None = None,
      timeout_sec: float | None = None,
  )
  ```
- 초기화 규칙:
  - `self._api_key = api_key.strip()`
  - `self._base_url = validate_openai_base_url(OPENAI_API_BASE_URL if base_url is None else base_url)` — `OPENAI_BASE_URL` 환경변수를 읽지 않는다 *(설계자 판단: `base_url=None`일 때만 공식 엔드포인트 기본값을 쓰고, 명시적으로 `""`나 원격 `http://`를 전달하면 즉시 `ValueError`로 차단)*.
  - `self._model = (model or "").strip() or get_openai_model()`
  - `self._timeout = float(timeout_sec) if (timeout_sec is not None and timeout_sec > 0) else (get_openai_timeout_ms() / 1000.0)`
- 1급 요청/응답 계약:

| 호출 경로 | `temperature` | `reasoning_effort` | `max_completion_tokens` | `response_format` | 완료/오류 정책 |
|---|---|---|---|---|---|
| `explain` / `explain_detail` / `translate` | `0.2` | `"none"` | `2048` | 없음 | `require_complete=True`; `refusal`/비-`stop` → `""`, 재전송 없음 |
| `prefetch_explanations` | `0.2` | `"none"` | `4096` | `{"type": "json_object"}` | `require_complete=True`; 실패 시 `{}` |
| `analyze_text` | `0.2` | `"none"` | `4096` | `SCENE_RESPONSE_FORMAT` | `require_complete=True`; 재전송 없음 |
| `analyze_image` | `0.2` | `"none"` | `4096` | `SCENE_RESPONSE_FORMAT` | `require_complete=True`; HTTP 400 재시도 없음 |
| `analyze_image_stream` | `0.2` | `"none"` | `4096` | `SCENE_RESPONSE_FORMAT` | `stream=True`; `delta.refusal`/미완료(`not done` 또는 `finish_reason != "stop"`)/빈 결과 → `SceneAnalysis()`(재시도·캐시 금지); 예외는 취소 시에만 `SceneAnalysis()`, 그 외 그대로 전파 |
| `refine_words_batch` | `0.2` | `"none"` | `8192` | `{"type": "json_object"}` | `require_complete=True`, `raise_on_truncated=True`; `finish_reason == "length"` → `ResponseTruncatedError` 전파, `refusal`/기타 비-`stop` → `{}` |

- 테스트 훅 보존:
  - `OpenAIExplainer._call_text_llm`, `analyze_image`, `analyze_image_stream`에서 `if "_chat" in self.__dict__:` 분기를 유지한다.
  - `_CachedTextExplainer`에서 `if "_call_text_llm" in self.__dict__:` 분기를 유지한다.

#### `OpenAICompatExplainer(OpenAIExplainer)` (세션 2 제거 예정 임시 호환 서브클래스)
- `__init__(self, api_key: str, base_url: str | None = None, model: str | None = None, timeout_sec: float | None = None, *, luna_fallback: bool = False)`:
  - `self._luna_fallback = luna_fallback`
  - `luna_fallback=True`: `base_url=OPENAI_API_BASE_URL`, `model=LUNA_FALLBACK_MODEL`, `timeout_sec=timeout_sec`로 `super().__init__()` 호출(`OPENAI_TIMEOUT_MS` 기본값 적용). `_chat()`과 `analyze_image_stream()`은 `super()`로 그대로 위임한다(중복 구현 금지).
  - `luna_fallback=False`: `resolved_base_url = base_url if base_url is not None else os.environ.get("OPENAI_BASE_URL", OPENAI_API_BASE_URL)`(단, `base_url == ""`면 빈 문자열 그대로 검증해 `ValueError` 발생), `resolved_model = (model or "").strip() or get_openai_model()`, `resolved_timeout = timeout_sec if (timeout_sec is not None and timeout_sec > 0) else (GEMINI_TIMEOUT_MS / 1000.0)`로 `super().__init__()` 호출 *(설계자 판단: 세션 2에서 삭제할 임시 호환 서브클래스에서만 `GEMINI_VISION_TIMEOUT_MS` 폴백을 유지해 §3의 compat 보존 약속을 지키고, 새 1급 본체 `OpenAIExplainer`와 `get_openai_timeout_ms()`에는 레거시 Gemini 타임아웃을 섞지 않음)*.
- `luna_fallback=False`일 때만 기존 compat `_chat()`(HTTP 400 `response_format` 제거 재시도, `require_complete=False`, `json_object`, 4인자 `post_openai_chat` 호출) 및 compat `analyze_image_stream()`(HTTP 400·비-인프라 예외·빈 스트림 시 `analyze_image` 폴백, `finish_reason` 미강제)을 수행한다.
- `build_explainer()`는 세션 2까지 기존처럼 `OpenAICompatExplainer`를 반환해 `tests/test_luna_fallback.py`의 팩토리 선택 계약을 보존한다.

### 5.3 `ocr/vision.py`
- `LUNA_TEXT_MAX_COMPLETION_TOKENS` 임포트 및 사용처를 `OPENAI_TEXT_MAX_COMPLETION_TOKENS`로 교체한다.
- `OpenAIVisionOcr.__init__`:
  - `luna_fallback=False`에서 `model` 미지정 시 `get_openai_model()`을 사용한다(기본 `"gpt-6-luna"`).
  - `self._timeout = float(timeout_sec) if (timeout_sec is not None and timeout_sec > 0) else (get_openai_timeout_ms() / 1000.0)`로 `GEMINI_TIMEOUT_MS` 의존을 즉시 제거한다 *(설계자 판단: `OpenAIVisionOcr`는 세션 2 이후에도 유지되는 1급 클래스이므로 세션 1부터 `OPENAI_TIMEOUT_MS` 단일 기준을 적용한다. 단, `GEMINI_VISION_TIMEOUT_MS`만 지정해 둔 환경에서는 기본 `30000ms`로 동작하며, `.env.example`/`README.md` 안내 갱신은 세션 5에서 수행한다)*.
  - `luna_fallback` 분기와 `OPENAI_BASE_URL` 호환, `build_vision_ocr()` 선택 규칙은 세션 2까지 유지한다.

### 5.4 테스트 이관 및 1급 계약 테스트 신설

#### 공통 테스트 6개 이관 (`google.genai` · `GeminiExplainer` · `GeminiFallbackExplainer` 결합 제거)
1. `tests/test_image_cache.py`: `GeminiExplainer` 캐시 테스트와 `mock_google` 제거, `OpenAIExplainer` 이미지 캐시 및 `0x0` 방어 유지.
2. `tests/test_prefetch.py`: `mock_google` 제거, 2건 모두 `OpenAIExplainer` + `_chat` 모킹으로 이관(`messages[-1]["content"]`에서 `"단어 목록: 本"` 검증).
3. `tests/test_low_difficulty_features.py`: `test_needs_prefetch_and_skips_preexplained_words`를 `OpenAIExplainer` + `_chat` 모킹으로 이관.
4. `tests/test_high_difficulty_features.py`: `_fake_google_modules` 제거, `test_similar_dialogue_images_are_analyzed_separately`를 `OpenAIExplainer` + `_chat` 모킹으로 이관.
5. `tests/test_korean_only_output.py`: `_fake_google_modules_recording` · `GeminiExplainer` · `GeminiFallbackExplainer` 제거, `OpenAIExplainer` 단일 검증으로 통합(`post_openai_chat` 스파이로 `SYSTEM_INSTRUCTION`, `temperature=0.2`, `reasoning_effort="none"`, `max_completion_tokens`, `SCENE_RESPONSE_FORMAT`, `require_complete=True`, 영어 괄호 제거, `explain_detail` 캐시 검증).
6. `tests/test_llm_refine.py`: `GeminiExplainer` / `GeminiFallbackExplainer` 테스트와 `mock_google` 제거, `OpenAIExplainer` 정제 및 파서 테스트 유지.

#### 신규 1급 계약 테스트 (`tests/test_openai_backend.py`)
*(설계자 판단: 세션 2에서 `test_luna_fallback.py`를 대체·확장할 파일명을 세션 1에 선행 생성하여 새 1급 본체 `OpenAIExplainer`의 계약을 세션 1에서 바로 고정)*
- `config.py` 기본값(`gpt-6-luna`, `30000`) 및 동적 헬퍼(`env` 주입, 공백/비정수/`0`/음수 폴백).
- `OpenAIExplainer`가 `OPENAI_BASE_URL` 환경변수를 무시하고 `https://api.openai.com/v1`을 기본으로 쓰며, 명시 `base_url` 검증(원격 `http://`·빈 문자열 `ValueError`, 루프백 `http://` 허용)을 유지함.
- 전 경로(`translate`, `explain_detail`, `prefetch_explanations`, `analyze_text`, `analyze_image`, `analyze_image_stream`, `refine_words_batch`) 페이로드 계약(`reasoning_effort="none"`, `temperature=0.2`, 토큰 상한 `2048`/`4096`/`8192`, `SCENE_RESPONSE_FORMAT`, `require_complete=True`).
- HTTP 400/429 재전송 금지, 빈 스트림·미완료 스트림(`not done` 또는 `finish_reason != "stop"`)·`delta.refusal` 무재시도/무캐시, 취소 시 스트림 중단, `refine_words_batch`의 `finish_reason == "length"` → `ResponseTruncatedError` 전파 및 `refusal`/비-`stop` → `{}`.
- `OpenAIVisionOcr`의 `get_openai_model()` / `get_openai_timeout_ms()` 적용 및 `OPENAI_TEXT_MAX_COMPLETION_TOKENS` 사용(`OpenAIExplainer`와 `OpenAIVisionOcr` 모두 `GEMINI_VISION_TIMEOUT_MS`를 무시하고 `OPENAI_TIMEOUT_MS`만 반영).

## 6. 빌더(구현 계획)에 위임하는 사항
- 테스트 파일 내 헬퍼 함수명·픽스처 구성 및 `ruff` 임포트 정리 순서.
- `docs/superpowers/plans/2026-12-25-gpt-only-session1.md`의 태스크 분할 및 커밋 단위 구성.

## 7. 검증 기준
- 정적 검사: `ruff check .` 0 에러.
- 테스트:
  - Windows `.venv`: `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest -q` 전체 통과.
  - Linux 원격 VM(`PySide6` 미설치): 순수 Python 단위 테스트(`test_image_cache.py`, `test_prefetch.py`, `test_llm_refine.py`, `test_openai_backend.py`, `test_luna_fallback.py`, `test_openai_url_security.py`, `test_llm_parser.py` 등) 전체 통과.
- 경계 확인: 이관 완료된 공통 테스트 6개 파일 내 `google.genai`, `GeminiExplainer`, `GeminiFallbackExplainer`, `OpenAICompatExplainer` 참조 0건.
