# 단어장 일괄 정제 전용 모델 분리 설계

**Date:** 2026-11-23  
**Status:** Approved  
**Target:** `config.py`, `.env.example`, `llm/backend.py`, `tests/test_llm_refine.py`

## 1. 목적 및 배경 (Intent & Why)
- 실시간 화면 캡처 번역은 저지연·초저가 모델(`gemini-3.5-flash-lite`)이 적합하지만, 단어장 창을 열 때 백그라운드로 20개씩 묶어 실행하는 **단어장 일괄 정제(`refine_words_batch`)**는 최신 4세대 Flash 모델(`gemini-4-hydrogen`)을 사용해 뜻·뉘앙스·JLPT 등급·한자 풀이 품질을 높이고자 함.
- 또한 캡처 모델과 정제 모델을 분리하면 모델별 무료 할당량(RPM/RPD)이 분산되어 캡처 번역 할당량을 보호할 수 있음.

## 2. 목표 / 비목표 (Goals & Non-Goals)
- **Goals**:
  - `config.py` 및 `.env.example`에 단어장 정제 전용 모델 설정(`DEFAULT_GEMINI_REFINE_MODEL`, `GEMINI_REFINE_MODEL`, `OPENAI_REFINE_MODEL`)을 추가하고 Gemini 기본 정제 모델을 `gemini-4-hydrogen`으로 지정.
  - `GeminiExplainer`와 `OpenAICompatExplainer`에서 `refine_words_batch()` 호출 시 일반 `self._model` 대신 `self._refine_model`로 요청하도록 분리.
- **Non-Goals**:
  - 실시간 캡처(`analyze_image_stream`)나 단건 번역(`translate`)의 기본 모델(`gemini-3.5-flash-lite`)은 변경하지 않음.

## 3. 검토한 접근안 (Approaches)
- **접근안 A**: `refine_words_batch()`가 `self._refine_model` 실패 시 동일 키의 `self._model`로 모델 간 폴백.
- **접근안 B (선택됨)**: `refine_words_batch()`는 항상 `self._refine_model`로 직접 호출하고, 무료키 할당량 소진 시 `GeminiKeyFallback`을 통해 유료키의 동일 정제 모델로 전환하여 정제 품질을 일정하게 유지.

## 4. 상세 설계 (Detailed Design)
1. **설정 추가 (`config.py`, `.env.example`)**
   - `DEFAULT_GEMINI_REFINE_MODEL = "gemini-4-hydrogen"`
   - `GEMINI_REFINE_MODEL = os.environ.get("GEMINI_REFINE_MODEL", "").strip() or DEFAULT_GEMINI_REFINE_MODEL`
   - `OPENAI_REFINE_MODEL = os.environ.get("OPENAI_REFINE_MODEL", "").strip() or OPENAI_MODEL`
2. **백엔드 정제 모델 라우팅 (`llm/backend.py`)**
   - `_CachedTextExplainer`에 `_call_refine_llm(self, prompt: str, json_mode: bool = True) -> str` 추가 및 `refine_words_batch()`에서 호출.
   - `GeminiExplainer`에 `refine_model: str | None = None` 및 `_call_refine_llm()` 구현(`model=self._refine_model`).
   - `OpenAICompatExplainer`에 `refine_model: str | None = None`, `_chat(..., model: str | None = None)`, `_call_refine_llm()` 구현.
