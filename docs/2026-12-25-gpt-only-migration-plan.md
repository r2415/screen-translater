# GPT 단일화(`gpt-6-luna` 기본) 및 Supabase 초기화 — 최종 세션 분할 보고서

> [!NOTE]
> **작성 기준 커밋**: `b82e49e` (`Merge branch 'feat/gpt6-luna-paid-fallback' into main`)
> **확정 정책**: **D1=A** (로컬 `manga-ocr`·`torch`·`numpy` 완전 제거) · **D2=A** (공식 OpenAI 엔드포인트 고정 + `OPENAI_MODEL` 기본 `gpt-6-luna` 오버라이드 허용) · **D3=A** (`OPENAI_API_KEY` 단일화 + 레거시 키 경고) + **Supabase 1회 초기화(Session 6)** 포함.

---

## 1. 확정 설계 결정 및 목표 아키텍처

| 항목 | 확정 내용 |
|---|---|
| **D1 (로컬 OCR 모델)** | **안 A 확정** — `manga-ocr`, `torch`, `numpy`, `ocr/manga.py`, `ocr/fallback.py`, `ocr/preprocess.py`, `ocr/segment.py`, `requirements-phase0.txt`, `spike.py` 전부 제거. OCR·번역 모두 GPT 단일 경로만 사용. |
| **D2 (엔드포인트/모델)** | **안 A 확정** — 런타임 엔드포인트는 공식 OpenAI API(`https://api.openai.com/v1`) 고정(테스트용 생성자 `base_url` 주입 및 HTTPS/리다이렉트 차단 보안 유지). 기본 모델 `gpt-6-luna`, `.env`의 `OPENAI_MODEL`로 타 GPT 모델 변경 허용. Groq·DeepSeek·Ollama·`OPENAI_BASE_URL` 제거. |
| **D3 (API 키 마이그레이션)** | **안 A 확정** — `OPENAI_API_KEY` 단일 키 사용. `OPENAI_API_KEY`가 비어 있고 `OPENAI_FALLBACK_API_KEY` 또는 `GEMINI_API_KEY`가 남아 있으면 앱 시작 시 1회 마이그레이션 안내 경고 출력. |
| **D4 (기존 이슈/캐시)** | [docs/TODO.md](TODO.md#L7)의 `ST-054`는 GPT 단일화 완료 후 별도 세션 처리. `~/.screen-translater/llm_cache.db`는 Session 6 클린 스타트 시 함께 초기화. |
| **Supabase 초기화** | **Session 6 추가** — Supabase `public.saved_words`·시퀀스·트리거·함수 초기화 후 [supabase/schema.sql](../supabase/schema.sql) 재적용 + 로컬 `userdata.db` / `sync_meta` / `supabase_session.json` 정리(시퀀스 역전 오류 방지). |

```mermaid
flowchart LR
    subgraph BEFORE["현재 구조 (다중 프로바이더 + 로컬 ML + 3중 폴백)"]
        B_CAP["화면 캡처"] --> B_DEC{"LLM_BACKEND / 키 조합"}
        B_DEC -->|"auto + GEMINI + FALLBACK"| B_GF["Gemini 무료\n(gemini-3.5-flash-lite)"]
        B_GF -->|"429/5xx/인증오류"| B_LUNA["GPT-6 Luna 폴백"]
        B_DEC -->|"GEMINI PAID"| B_GP["Gemini 유료"]
        B_DEC -->|"OPENAI_API_KEY"| B_COMPAT["OpenAI 호환\n(gpt-5.4-nano/Groq/DeepSeek/Ollama)"]
        B_GF -->|"원샷 실패"| B_VOCR["Vision OCR\n(Gemini ↔ Luna)"]
        B_VOCR -->|"실패/빈결과"| B_MANGA["로컬 manga-ocr\n(PyTorch ~400MB)"]
    end

    subgraph AFTER["목표 구조 (GPT 단일 · 기본 gpt-6-luna · 경량 번들)"]
        A_CAP["화면 캡처"] --> A_ONE["OpenAIExplainer\n원샷 비전 스트리밍\n(기본: gpt-6-luna)"]
        A_ONE -->|"ONE_SHOT_MODE=false\n또는 비-인프라 파싱 실패"| A_OCR["OpenAIVisionOcr\n(기본: gpt-6-luna)"]
        A_OCR --> A_TXT["OpenAIExplainer\nanalyze_text / fugashi"]
        A_ONE -->|"단어 클릭 / 단어장 정제"| A_REF["explain_detail /\nrefine_words_batch\n(기본: gpt-6-luna)"]
        A_REF --> A_SB["초기화된 Supabase\n(clean saved_words)"]
    end
```

---

## 2. 반드시 보존해야 할 GPT-6 Luna 1급 계약 (회귀 방지)

> [!WARNING]
> 최근 5개 커밋(`66d5839`..`78fc9ab`)으로 검증된 GPT-6 Luna 전용 방어 로직들이 현재 [llm/backend.py](../llm/backend.py)와 [ocr/vision.py](../ocr/vision.py)의 `if luna_fallback:` 분기 뒤에 묶여 있다. 분기를 제거할 때 아래 계약을 모두 **1급 기본 동작**으로 승격해야 한다.

| 계약 항목 | 현재 위치 | 승격 후 기본 동작 |
|---|---|---|
| `reasoning_effort = "none"` | [llm/backend.py:491](../llm/backend.py#L491) | 기본 페이로드에 상시 포함 (`gpt-6-luna` 기본) |
| `temperature` 유지 (`0.2` / OCR `0.0`) | [llm/backend.py:488](../llm/backend.py#L488), [ocr/vision.py:130](../ocr/vision.py#L130) | 그대로 기본 계약 유지 (`66d5839`) |
| 용도별 `max_completion_tokens` 분리 | [llm/backend.py:435-437](../llm/backend.py#L435-L437) | 장면 `4096` / 텍스트·OCR `2048` / 단어장 배치 정제 `8192` (`8afdf21`, `44103b5`) |
| Strict `json_schema` 응답 포맷 | [llm/backend.py:439-473](../llm/backend.py#L439-L473) | `SCENE_RESPONSE_FORMAT`으로 승격해 원샷 비전/텍스트 기본 적용 (`bf1ec11`) |
| `require_complete=True` & `refusal`/`length` 감지 | [llm/backend.py:405-432](../llm/backend.py#L405-L432), [llm/backend.py:1536-1575](../llm/backend.py#L1536-L1575) | 배치 정제 `finish_reason == "length"` 시 `ResponseTruncatedError` → [review/view.py](../review/view.py) 반분할 유지 (`78fc9ab`) |
| 불필요 재전송 차단 | [llm/backend.py:1407-1431](../llm/backend.py#L1407-L1431), [llm/backend.py:1551-1575](../llm/backend.py#L1551-L1575) | 구 호환용 HTTP 400 `response_format` 제거 재시도 및 임의 스트림→비스트림 재전송 제거 |
| HTTPS 강제 및 HTTP 3xx 리다이렉트 차단 | [llm/backend.py:317-385](../llm/backend.py#L317-L385) | `_NoRedirectHandler` 및 `validate_openai_base_url` 보안 레이어 유지 |

---

## 3. 확정 6개 세션 로드맵 (매 세션 Green CI 보장)

```mermaid
flowchart TD
    S1["Session 1\nGPT-6 Luna 코어 승격\n+ 공통 테스트 디커플링"]
    S2["Session 2\nGemini·멀티 폴백 완전 제거\n(config / llm / vision + 테스트 절단)"]
    S3["Session 3\n캡처 파이프라인·UI·정제 연동\n(GPT 중복 호출 방지 포함)"]
    S4["Session 4\n로컬 manga-ocr·torch·numpy 제거\n및 --selftest 개편"]
    S5["Session 5\n의존성·build.spec·문서 정비\n+ exe 빌드 검증"]
    S6["Session 6\nSupabase 완전 초기화\n+ 로컬 캐시 정리 + 실 API E2E 검증"]

    S1 --> S2 --> S3 --> S4 --> S5 --> S6
```

> [!TIP]
> **Supabase 초기화 시점**: 권장 순서는 GPT 단일화 완료 직후(**Session 6**)에 수행해 Gemini 시절 잔여 데이터가 다시 동기화되지 않게 하는 것입니다. 다만 원하신다면 **Session 6의 초기화 절차만 먼저(Session 0으로) 실행**해 원격을 비워 둔 뒤, 전환 완료 전까지 `.env`에서 `SUPABASE_SYNC_ENABLED=false`로 잠가 두고 진행할 수도 있습니다.

| 세션 | 핵심 목표 | 주요 대상 파일 | 난이도/위험도 | 세션 종료 게이트 |
|---|---|---|---|---|
| **Session 1** | `gpt-6-luna` 기본 코어 승격 & 공통 테스트의 Gemini 결합 사전 제거 | `config.py`, `llm/backend.py`, `ocr/vision.py`, 공통 테스트 6개 | 중 / 낮음 | `pytest` & `ruff` 통과 |
| **Session 2** | Gemini·키 폴백·비-GPT 호환 레이어 완전 삭제 (핵심 Cutover) | `config.py`, `llm/backend.py`, `ocr/vision.py`, 회귀 테스트 7개 | **상 / 중** | 코드 내 `gemini`/`google.genai` 0건, `pytest` & `ruff` 통과 |
| **Session 3** | 캡처 파이프라인 GPT-to-GPT 중복 호출 방지, UI/로그/정제 연동 정비 | `main.py`, `ocr/__init__.py`, `ui/overlay.py`, `review/view.py` | 중 / 중 | 오류 시 중복 호출 0회 검증, `pytest` & `ruff` 통과 |
| **Session 4** | 로컬 `manga-ocr`·`torch`·`numpy` 완전 제거 및 `ocr is None`·`--selftest` 개편 | `ocr/*` 삭제 4개, `ocr/__init__.py`, `main.py`, `spike.py`, `requirements-phase0.txt` | 중 / 낮음 | `torch`/`manga_ocr`/`numpy` 참조 0건, `--selftest`·`pytest` 통과 |
| **Session 5** | `requirements.txt`·`build.spec` 초경량화, `.env.example`·문서 동기화, `.exe` 빌드 | `requirements.txt`, `build.spec`, `.env.example`, `README.md`, `AGENTS.md` | 낮음 / 낮음 | 정적 잔재 0건, `ruff`·`pytest`·`pyinstaller`·`exe --selftest` 통과 |
| **Session 6** | Supabase 스키마·데이터·시퀀스 초기화, 로컬 DB/세션/캐시 정리 및 실 API E2E 검증 | [supabase/schema.sql](../supabase/schema.sql), `~/.screen-translater/*`, `.env` | 낮음 / **주의(데이터 삭제)** | 원격 0행·시퀀스 리셋 확인 + GPT-6 Luna 실 API & 첫 동기화 E2E 통과 |

---

## 4. 세션별 상세 실행 계획

### Session 1. GPT-6 Luna 단일 코어 계약 승격 및 공통 테스트 디커플링

- **목표**: Session 2의 대규모 삭제 전에 `gpt-6-luna`를 1급 기본 계약으로 정립하고, 공통 기능 테스트 6개 파일이 `GeminiExplainer`에 기대고 있는 결합을 먼저 끊는다.
- **작업 브랜치**: `feat/gpt-only-luna-default`
- **대상 파일**:
  - 코드: [config.py](../config.py), [llm/backend.py](../llm/backend.py), [ocr/vision.py](../ocr/vision.py)
  - 테스트: [test_image_cache.py](../tests/test_image_cache.py), [test_prefetch.py](../tests/test_prefetch.py), [test_low_difficulty_features.py](../tests/test_low_difficulty_features.py), [test_high_difficulty_features.py](../tests/test_high_difficulty_features.py), [test_korean_only_output.py](../tests/test_korean_only_output.py), [test_llm_refine.py](../tests/test_llm_refine.py)
- **작업 체크리스트**:
  1. `feat/gpt-only-luna-default` 브랜치 체크아웃 확인.
  2. [config.py](../config.py): `DEFAULT_OPENAI_MODEL = "gpt-6-luna"`, `OPENAI_TIMEOUT_MS = _env_int("OPENAI_TIMEOUT_MS", 30000)`, 동적 조회 헬퍼 `get_openai_api_key()`, `get_openai_model()`, `get_openai_timeout_ms()` 추가(구 Gemini 상수는 Session 2까지 임시 유지).
  3. [llm/backend.py](../llm/backend.py): `OPENAI_SCENE_MAX_COMPLETION_TOKENS`, `OPENAI_TEXT_MAX_COMPLETION_TOKENS`, `OPENAI_REFINE_MAX_COMPLETION_TOKENS`, `SCENE_RESPONSE_FORMAT` 상수 정비 및 `OpenAIExplainer` 1급 계약 준비.
  4. 공통 기능 테스트 6개 파일에서 `google.genai` 모킹과 `GeminiExplainer` 의존 코드를 `OpenAIExplainer` 기준으로 이관.
- **완료 조건**: `.venv\Scripts\python.exe -m pytest -q` 및 `.venv\Scripts\ruff.exe check .` 전체 통과.

---

### Session 2. Gemini 및 멀티-프로바이더 폴백 완전 제거 (핵심 Cutover)

- **목표**: `config.py` ↔ `llm/backend.py` ↔ `ocr/vision.py` 간 상호 의존된 Gemini·폴백·비-GPT 호환 레이어를 한 번에 원자적으로 제거한다.
- **대상 파일**:
  - 코드: [config.py](../config.py), [llm/backend.py](../llm/backend.py), [ocr/vision.py](../ocr/vision.py)
  - 테스트: [test_fallback.py](../tests/test_fallback.py) *(삭제)*, [test_luna_fallback.py](../tests/test_luna_fallback.py) *(→ `test_openai_backend.py` 재작성)*, [test_release_fixes.py](../tests/test_release_fixes.py), [test_medium_difficulty_features.py](../tests/test_medium_difficulty_features.py), [test_p2_regressions.py](../tests/test_p2_regressions.py), [test_auto_refine_pipeline.py](../tests/test_auto_refine_pipeline.py), [test_openai_url_security.py](../tests/test_openai_url_security.py)
- **작업 체크리스트**:
  1. [config.py](../config.py):
     - 삭제: `get_llm_backend`, `LLM_BACKEND`, `get_luna_fallback_key`, `DEFAULT_GEMINI_MODEL`, `GEMINI_MODEL`, `GEMINI_VISION_MODEL`, `GEMINI_TIMEOUT_MS`, `FREE_KEY_COOLDOWN_SEC`, `LUNA_FALLBACK_MODEL`, `OPENAI_BASE_URL` 환경변수 노출.
     - 유지: `OPENAI_API_BASE_URL = "https://api.openai.com/v1"`, `DEFAULT_OPENAI_MODEL = "gpt-6-luna"`, `OPENAI_MODEL`, `OPENAI_API_KEY`, `OPENAI_TIMEOUT_MS`.
     - 추가: `get_legacy_env_warning()` — `OPENAI_API_KEY`가 비어 있고 `OPENAI_FALLBACK_API_KEY` 또는 `GEMINI_API_KEY`가 설정된 경우 마이그레이션 안내 문자열 반환(D3=A).
  2. [llm/backend.py](../llm/backend.py):
     - 삭제: `GeminiExplainer`, `GeminiKeyFallback`, `GeminiFallbackExplainer`, `_SharedKeyState`, `SHARED_GEMINI_KEY_STATE`, `_is_gemini_truncated`, `_gemini_luna_fallback_reason`, `httpx`/`httpx2` 예외 분기, `luna_fallback` 플래그, 구 Compat HTTP 400 재시도·임의 스트림 폴백.
     - 단일화: `OpenAIExplainer` 기본 엔드포인트 `OPENAI_API_BASE_URL` 고정(생성자 `base_url`은 테스트 주입용 선택 인자로 유지 + `validate_openai_base_url`·`_NoRedirectHandler` 유지), 기본 모델 `gpt-6-luna`, `reasoning_effort="none"`, `temperature=0.2`, `max_completion_tokens`(4096/2048/8192), `SCENE_RESPONSE_FORMAT`, `require_complete=True`.
     - `build_explainer()`: `OPENAI_API_KEY`가 있으면 `OpenAIExplainer` 반환, 없으면 `None`.
     - `_is_auth_error`, `_is_quota_error`, `_is_timeout_or_network_error`를 OpenAI HTTP/stdlib 예외 기준으로 정리(`review/view.py` 계약 유지).
  3. [ocr/vision.py](../ocr/vision.py):
     - 삭제: `GeminiVisionOcr`, `GeminiVisionFallbackOcr`, `GeminiKeyFallback`·`SHARED_GEMINI_KEY_STATE` 임포트.
     - 단일화: `OpenAIVisionOcr`에서 `luna_fallback` 분기 제거, 기본 모델 `gpt-6-luna`, `OPENAI_TIMEOUT_MS`, `temperature=0.0`, `max_completion_tokens=2048`, `require_complete=True`.
     - `build_vision_ocr()`: `OPENAI_API_KEY`가 있으면 `OpenAIVisionOcr` 반환, 없으면 `None`.
  4. 부록 B 분류표에 따라 테스트 선별 삭제/재작성/이관(비-Gemini 회귀 테스트 절대 누락 금지).
- **완료 조건**: `config.py`, `llm/backend.py`, `ocr/vision.py`에 `gemini`, `google.genai`, `luna_fallback`, `LLM_BACKEND`, `httpx` 0건; `pytest` & `ruff` 통과.

---

### Session 3. 캡처 파이프라인·UI·단어장 정제 연동 정비

- **목표**: 단일 GPT 환경에서 원샷 실패 시 같은 GPT API를 2~3회 연쇄 호출하는 구조적 낭비를 막고, UI/로그/정제 연동을 GPT 단일 기준으로 통일한다.
- **대상 파일**: [main.py](../main.py), [ocr/__init__.py](../ocr/__init__.py), [ui/overlay.py](../ui/overlay.py), [review/view.py](../review/view.py)
- **작업 체크리스트**:
  1. [main.py](../main.py) `_analyze_capture()` 연쇄 중복 호출 차단:
     - 원샷 비전(`analyze_image_stream`)이 `_is_auth_error(e)` / `_is_quota_error(e)` / `_is_timeout_or_network_error(e)`로 실패했을 때, 동일한 GPT 엔드포인트(`OpenAIVisionOcr` → `analyze_text`)를 연달아 재호출하지 않고 즉시 실패 반환.
     - `ONE_SHOT_MODE=false`이거나 원샷이 빈 `sentence`/파싱 불가 결과를 반환한 경우에만 `call_ocr(ocr, image)` → `analyze_text` / `tokenize` 진행.
  2. [main.py](../main.py): 독스트링·주석·시작 콘솔 로그(`gpt-6-luna` 기본 모델, `OPENAI_API_KEY` 설정 안내) 정비 + 시작 시 `get_legacy_env_warning()`이 비어 있지 않으면 `stderr`로 1회 경고 출력.
  3. [ocr/__init__.py](../ocr/__init__.py): `"OCR: Gemini 비전 주력 ..."` 문구를 GPT 비전 기준으로 갱신.
  4. [ui/overlay.py](../ui/overlay.py): [L970](../ui/overlay.py#L970) 안내 문구를 `"한국어 설명: .env 에 OPENAI_API_KEY 를 넣으면 표시됨"`으로 수정.
  5. [review/view.py](../review/view.py): 단일 `OpenAIExplainer`에서 401/403 자동 정제 보류, 타임아웃 청크 중단, `ResponseTruncatedError` 반분할 회귀 검증.
  6. 원샷 401/429/Timeout 시 `OpenAIVisionOcr` 중복 호출 0회 회귀 테스트 추가.
- **완료 조건**: `main.py`, `ui/`, `review/`, `ocr/__init__.py`에 Gemini 문자열 0건; `pytest` & `ruff` 통과.

---

### Session 4. 로컬 `manga-ocr` · `torch` · `numpy` 완전 제거 *(D1=A 확정)*

- **목표**: 로컬 ML OCR 모델(`manga-ocr`, PyTorch ~400MB) 및 전용 전처리·분할 모듈을 완전히 제거해 "GPT 외 모든 모델 미사용" 요건을 완수하고, 키 미설정 상태와 `--selftest`를 안전하게 정비한다.
- **대상 파일**:
  - 삭제: [ocr/manga.py](../ocr/manga.py), [ocr/fallback.py](../ocr/fallback.py), [ocr/preprocess.py](../ocr/preprocess.py), [ocr/segment.py](../ocr/segment.py), [requirements-phase0.txt](../requirements-phase0.txt), [spike.py](../spike.py)
  - 수정: [ocr/__init__.py](../ocr/__init__.py), [main.py](../main.py)
  - 테스트 정리: [test_medium_difficulty_features.py](../tests/test_medium_difficulty_features.py) (`segment_lines` 2건), [test_release_fixes.py](../tests/test_release_fixes.py) (`OcrWithFallback` 3건), [test_p2_regressions.py](../tests/test_p2_regressions.py) (`OcrWithFallback` 1건)
- **작업 체크리스트**:
  1. `ocr/manga.py`, `ocr/fallback.py`, `ocr/preprocess.py`, `ocr/segment.py`, `requirements-phase0.txt`, `spike.py` 삭제.
  2. [ocr/__init__.py](../ocr/__init__.py): `build_ocr(verbose: bool = True) -> OcrEngine | None`로 단순화하여 `build_vision_ocr()` 결과 직접 반환. 키 미설정 시 `"OCR: OPENAI_API_KEY 미설정 (화면 캡처 번역 비활성 — 단어장/사전만 사용 가능)"` 출력.
  3. [main.py](../main.py):
     - `_analyze_capture()`에서 `ocr is None`일 때 `call_ocr()` 호출 없이 안전하게 빈 결과 반환(또는 명확한 실패 메시지 전달)하도록 가드 추가.
     - `_selftest()`([L162-187](../main.py#L162-L187))에서 `import manga_ocr`, `import torch` 및 `torch.__version__` 출력 제거 → `tokens | dict | vocab | llm | vision | supabase` 검증으로 개편.
  4. `ocr is None` 캡처 안전 처리 단위 테스트 추가 및 삭제 모듈 참조 테스트 정리.
- **완료 조건**: 코드베이스 전체에서 `manga_ocr`, `MangaOcrEngine`, `OcrWithFallback`, `torch`, `numpy` 참조 0건; `main.py --selftest`, `pytest`, `ruff` 통과.

---

### Session 5. 의존성·패키징 초경량화, 환경 템플릿·문서 동기화 및 EXE 빌드 검증

- **목표**: `google-genai`, `torch`, `manga-ocr`, `transformers`, `tokenizers`, `numpy`를 의존성·PyInstaller 스펙에서 제거해 배포 크기를 대폭 줄이고, `.env.example` 및 전체 문서를 GPT 단일(`gpt-6-luna`) 기준으로 동기화한다.
- **대상 파일**: [requirements.txt](../requirements.txt), [build.spec](../build.spec), [.env.example](../.env.example), [README.md](../README.md), [AGENTS.md](../AGENTS.md), [docs/TODO.md](TODO.md)
- **작업 체크리스트**:
  1. [requirements.txt](../requirements.txt): `google-genai`, `manga-ocr`, `torch`, `numpy` 4개 제거 → 초경량 런타임 의존성(`fugashi[unidic-lite]`, `PySide6`, `pynput`, `Pillow`, `python-dotenv`, `jamdict`)만 유지.
  2. [build.spec](../build.spec): `collect_all` 및 `hiddenimports`에서 `"google.genai"`, `"torch"`, `"manga_ocr"`, `"transformers"`, `"tokenizers"` 제거 및 상단 주석 정비.
  3. [.env.example](../.env.example):
     - 1번 섹션을 OpenAI GPT 단일 설정(`OPENAI_API_KEY=`, `# OPENAI_MODEL=gpt-6-luna`, `# OPENAI_TIMEOUT_MS=30000`)으로 개편.
     - Gemini·`LLM_BACKEND`·`FREE_KEY_COOLDOWN_SEC`·`OPENAI_FALLBACK_API_KEY`·Groq·DeepSeek·Ollama·`OPENAI_BASE_URL` 항목 전부 삭제.
  4. [README.md](../README.md) & [AGENTS.md](../AGENTS.md):
     - 기술 스택 표, 환경변수 표, `GPT-6 Luna 유료 폴백` 섹션, `manga-ocr`/`PyTorch` 요구사항 최신화.
     - `AGENTS.md` 구조 맵(L3, L9, L10) 및 MCP 안내(L63 `gemini-api` 정리) 동기화.
     - [docs/TODO.md](TODO.md#L7)의 `ST-054` 라인 참조 확인.
  5. **정적 감사 및 빌드 검증**:
     ```powershell
     .venv\Scripts\ruff.exe check .
     $env:QT_QPA_PLATFORM='offscreen'
     .venv\Scripts\python.exe -m pytest -q
     .venv\Scripts\python.exe main.py --selftest
     .venv\Scripts\pyinstaller.exe build.spec --noconfirm
     dist\screen-translater\screen-translater.exe --selftest
     ```
- **완료 조건**: 프로덕션 코드·설정·문서 내 비-GPT 잔재 0건, 린트·테스트·exe 자체검증 100% 통과.

---

### Session 6. Supabase 완전 초기화, 로컬 캐시 정리 및 실 API·동기화 E2E 검증

> [!CAUTION]
> **치명적 주의사항 — `server_revision` 시퀀스 역전 함정**
> [review/supabase_sync.py:345](../review/supabase_sync.py#L345)와 [L387-391](../review/supabase_sync.py#L387-L391)은 로컬 SQLite `sync_meta.last_pulled_revision`보다 큰 `server_revision`을 요구한다.
> Supabase만 `TRUNCATE ... RESTART IDENTITY` 또는 `DROP & CREATE`로 초기화하고 **로컬 `~/.screen-translater/userdata.db`의 `sync_meta`를 초기화하지 않으면**, 시퀀스가 1부터 다시 시작되어:
> 1. 다른 기기의 신규 단어를 **조용히 누락(Pull 실패)**하거나,
> 2. 로컬 업로드 시 `Supabase 업로드 변경 번호를 확인할 수 없습니다.` 오류로 **Push가 영구 실패**한다.
> 따라서 **반드시 모든 기기에서 앱을 종료한 뒤 원격 초기화와 로컬 초기화를 세트로 수행**해야 한다.

- **목표**: Supabase 원격 DB(`public.saved_words`·시퀀스·트리거·함수·RLS)와 로컬 데이터/캐시를 깨끗하게 초기화하고, 전환 완료된 `gpt-6-luna` 단일 앱으로 첫 캡처 → 저장 → AI 정제 → Supabase 양방향 동기화까지 실환경 E2E 검증을 마친다.
- **초기화 방식 선택 (실행 시 확인)**:
  - **방식 1 — 완전 백지 초기화 (권장)**: Supabase 원격 + 모든 PC의 로컬 `userdata.db` + `supabase_session.json` + `llm_cache.db` 전부 삭제 후 0개 단어부터 새로 시작.
  - **방식 2 — 원격만 초기화 후 현재 로컬 단어장으로 재시딩(Re-seed)**: 원격만 비우고 기준 PC의 `userdata.db` 활성 단어는 유지하되, `sync_meta`를 비우고 전체 `dirty = 1`로 마킹해 깨끗하게 다시 업로드.
- **실행 절차**:
  1. **사전 차단**: 연결된 모든 기기에서 `screen-translater` 완전 종료(백그라운드 자동 디바운스 재업로드 방지).
  2. **Supabase 원격 완전 초기화 (Supabase Dashboard → SQL Editor 실행)**:
     - **Step 2-A (기존 객체 완전 삭제)**:
       ```sql
       BEGIN;

       DROP TABLE IF EXISTS public.saved_words CASCADE;
       DROP SEQUENCE IF EXISTS public.saved_words_server_revision_seq CASCADE;
       DROP FUNCTION IF EXISTS public.set_saved_words_server_updated_at() CASCADE;
       DROP FUNCTION IF EXISTS public.lock_saved_words_write() CASCADE;

       NOTIFY pgrst, 'reload schema';

       COMMIT;
       ```
     - **Step 2-B (스키마·트리거·RLS 재설치)**: [supabase/schema.sql](../supabase/schema.sql) 전체 내용을 SQL Editor에서 1회 실행.
     - **Step 2-C (원격 초기화 검증 쿼리)**:
       ```sql
       SELECT count(*) AS row_count FROM public.saved_words;
       SELECT last_value, is_called FROM public.saved_words_server_revision_seq;
       SELECT policyname, cmd FROM pg_policies WHERE schemaname = 'public' AND tablename = 'saved_words';
       ```
       *(기대 결과: `row_count = 0`, `last_value = 1, is_called = false`, RLS 정책 4개 존재)*
     - *(선택)* Supabase Auth 계정 자체도 새로 만들고 싶다면 Dashboard → Authentication → Users에서 기존 유저 삭제 후 재생성하고 `.env`의 `SUPABASE_EMAIL`/`SUPABASE_PASSWORD` 갱신.
  3. **로컬 데이터 & 캐시 정리 (연결된 모든 PC)**:
     - **방식 1(완전 백지 초기화)** — PowerShell 실행:
       ```powershell
       $appDir = Join-Path $env:USERPROFILE ".screen-translater"
       Remove-Item -Force -ErrorAction SilentlyContinue `
         (Join-Path $appDir "userdata.db"), `
         (Join-Path $appDir "userdata.db-wal"), `
         (Join-Path $appDir "userdata.db-shm"), `
         (Join-Path $appDir "supabase_session.json"), `
         (Join-Path $appDir "llm_cache.db"), `
         (Join-Path $appDir "llm_cache.db-wal"), `
         (Join-Path $appDir "llm_cache.db-shm")
       ```
     - **방식 2(로컬 단어장 유지 후 원격 재시딩)** — 기준 PC에서 실행(다른 PC는 방식 1처럼 `userdata.db` 삭제):
       ```powershell
       .venv\Scripts\python.exe -c "
       import sqlite3, pathlib
       p = pathlib.Path.home() / '.screen-translater' / 'userdata.db'
       conn = sqlite3.connect(p)
       with conn:
           conn.execute('DELETE FROM sync_meta')
           conn.execute('DELETE FROM saved_words WHERE deleted_at IS NOT NULL')
           conn.execute('UPDATE saved_words SET dirty = 1')
       conn.close()
       print('Local sync_meta reset & active rows marked dirty=1')
       "
       ```
       *(이어서 `supabase_session.json`, `llm_cache.db` 삭제)*
  4. **`.env` 최종 정비**:
     - `GEMINI_API_KEY`, `GEMINI_API_KEY_PAID`, `GEMINI_MODEL`, `GEMINI_VISION_MODEL`, `GEMINI_VISION_TIMEOUT_MS`, `FREE_KEY_COOLDOWN_SEC`, `LLM_BACKEND`, `OPENAI_FALLBACK_API_KEY`, `OPENAI_BASE_URL` 제거.
     - `OPENAI_API_KEY=<실제 공식 OpenAI 키>` 설정 (`OPENAI_MODEL` 생략 시 기본 `gpt-6-luna`).
     - `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`, `SUPABASE_SYNC_ENABLED=true` 확인.
  5. **실 API(`gpt-6-luna`) + 초기화된 Supabase E2E 스모크 체크리스트**:
     - [ ] 앱 시작 콘솔에 `LLM:O`, `Supabase:O`, 레거시 키 경고 없음 확인
     - [ ] [docs/sample.png](sample.png) 캡처 → 원샷 비전 스트리밍(조기 번역 + 단어 칩 + JLPT + 후리가나)
     - [ ] `ONE_SHOT_MODE=false` 테스트 → 단독 비전 OCR(`OpenAIVisionOcr`) + 텍스트 분석(`analyze_text`)
     - [ ] 단어 클릭 상세 풀이(`[핵심]` / `[문맥]` / `[한자]`) → 단어장 저장(`S`) → 자동 정제 완료
     - [ ] 단어장(`Alt+V`) 열기 → `Supabase 동기화` 성공 확인 및 Supabase `public.saved_words`에 신규 행(`server_revision = 1..N`) 정상 적재 확인
     - [ ] 10개+ 미정제 단어 일괄 정제(`ResponseTruncatedError` 반분할 포함) 및 `Esc` 로딩 취소·잘못된 키(401) 중복 호출 0회 확인

---

## 부록 A. 전체 파일별 영향도 매트릭스

| 파일 | 세션 | 변경 유형 | 핵심 변경 내용 |
|---|---|---|---|
| [config.py](../config.py) | S1, S2 | 수정 | `DEFAULT_OPENAI_MODEL="gpt-6-luna"`, `OPENAI_TIMEOUT_MS`, `get_legacy_env_warning()` 추가; Gemini/폴백/`OPENAI_BASE_URL` 제거 |
| [llm/backend.py](../llm/backend.py) | S1, S2 | 대규모 축소 | Gemini/폴백/`httpx`/`luna_fallback` 분기 전부 삭제; `OpenAIExplainer` 1급 통합 |
| [ocr/vision.py](../ocr/vision.py) | S1, S2 | 대규모 축소 | `GeminiVisionOcr`/`GeminiVisionFallbackOcr` 삭제; `OpenAIVisionOcr` 기본 `gpt-6-luna` 단일화 |
| [main.py](../main.py) | S3, S4 | 수정 | `_analyze_capture` GPT 중복 호출 차단, `ocr is None` 가드, `--selftest`의 `torch`/`manga_ocr` 제거 |
| [ocr/__init__.py](../ocr/__init__.py) | S3, S4 | 수정 | `build_vision_ocr()` 직접 반환 및 GPT 로그 문구 정리 |
| [ui/overlay.py](../ui/overlay.py) | S3 | 경미 수정 | L970 안내 문구 `OPENAI_API_KEY` 단일화 |
| [review/view.py](../review/view.py) | S3 | 검증 | `ResponseTruncatedError`·`_is_auth_error` 연동 검증 |
| [ocr/manga.py](../ocr/manga.py), [fallback.py](../ocr/fallback.py), [preprocess.py](../ocr/preprocess.py), [segment.py](../ocr/segment.py) | S4 | **삭제** | 로컬 `manga-ocr` 파이프라인 및 `numpy` 사용처 완전 제거 |
| [spike.py](../spike.py), [requirements-phase0.txt](../requirements-phase0.txt) | S4 | **삭제** | Phase 0 `manga-ocr` 스파이크 제거 |
| [requirements.txt](../requirements.txt), [build.spec](../build.spec) | S5 | 수정 | `google-genai`, `manga-ocr`, `torch`, `transformers`, `tokenizers`, `numpy` 제거 |
| [.env.example](../.env.example), [README.md](../README.md), [AGENTS.md](../AGENTS.md) | S5 | 수정 | 설정 템플릿·문서·가이드 GPT 단일 구성으로 전면 동기화 |
| [supabase/schema.sql](../supabase/schema.sql) | S6 | 실행(재적용) | 원격 초기화 후 동일 멱등 스키마 재적용 |

---

## 부록 B. 테스트 스위트 선별 이관표 (핵심 회귀 보호)

| 테스트 파일 | 세션 | 처리 구분 | 세부 조치 |
|---|---|---|---|
| [test_image_cache.py](../tests/test_image_cache.py) | S1 | 이관 | Gemini 캐시 테스트 제거, `OpenAIExplainer` 이미지 캐시·`0x0` 방어 유지 |
| [test_prefetch.py](../tests/test_prefetch.py) | S1 | 이관 | `GeminiExplainer` 모킹 2건 → `OpenAIExplainer`로 전환 |
| [test_low_difficulty_features.py](../tests/test_low_difficulty_features.py) | S1 | 이관 | `test_needs_prefetch_and_skips_preexplained_words` → `OpenAIExplainer`로 전환 |
| [test_high_difficulty_features.py](../tests/test_high_difficulty_features.py) | S1 | 이관 | `test_similar_dialogue_images_are_analyzed_separately` → `OpenAIExplainer`로 전환 |
| [test_korean_only_output.py](../tests/test_korean_only_output.py) | S1 | 이관 | `GeminiExplainer`·`GeminiFallbackExplainer` 검증 → `OpenAIExplainer` 단일 검증 통합 |
| [test_llm_refine.py](../tests/test_llm_refine.py) | S1 | 이관 | Gemini/Fallback 테스트 제거, `OpenAIExplainer` 정제·파서 테스트 유지 |
| [test_fallback.py](../tests/test_fallback.py) | S2 | **삭제** | `GeminiKeyFallback` 전용 테스트 전체 삭제 |
| [test_luna_fallback.py](../tests/test_luna_fallback.py) | S2 | **재작성** | `tests/test_openai_backend.py`로 개편: GPT-6 Luna 기본 계약·팩토리·스트리밍·절단·취소·캐시 검증 |
| [test_auto_refine_pipeline.py](../tests/test_auto_refine_pipeline.py) | S2 | 경미 수정 | L400 `luna_fallback=True` 인자 제거 |
| [test_openai_url_security.py](../tests/test_openai_url_security.py) | S2 | 유지/보완 | 클래스명(`OpenAIExplainer`) 반영, HTTPS 강제 및 302/307 리다이렉트 차단 검증 유지 |
| [test_p2_regressions.py](../tests/test_p2_regressions.py) | S2, S4 | 선별 정리 | (S2) 구 Compat HTTP 400 스트림 폴백 → GPT 단일 오류 전파 검증 교체; (S4) `OcrWithFallback` 1건 제거 |
| [test_medium_difficulty_features.py](../tests/test_medium_difficulty_features.py) | S2, S4 | 선별 정리 | (S2) 스트리밍/미완성 스트림 2건 `OpenAIExplainer` 이관, 공유 쿨다운 1건 삭제; (S4) `segment_lines` 2건 제거 |
| [test_release_fixes.py](../tests/test_release_fixes.py) | S2, S4 | **정밀 이관** | **이관 필수**: `p1_1`(취소 전파), `p1_2`(빈 타임아웃 → `OPENAI_TIMEOUT_MS`), `p1_6`(영속 캐시+JLPT), `p1_review_3`(읽기전용 캐시 오류 무시), `p1_review_8`(취소 후 텍스트 분석 차단), `batch_network_timeout`(배치 타임아웃 중단)<br>**삭제 대상**: `gemini_transport_errors`(`httpx` 전용), 구 Compat HTTP 400 재시도 2건, (S4) `OcrWithFallback` 3건 |
