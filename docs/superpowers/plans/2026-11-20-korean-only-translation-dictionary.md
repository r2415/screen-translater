# 번역·사전 불필요한 영어 제거 (일본어·한국어 전용) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 번역문, 단어 풀이, 한자 분해, 복습 화면 전체에서 불필요한 영어 표현을 완전히 없애고 일본어와 한국어만으로 깔끔하게 표시한다.

**Architecture:** `llm/backend.py`에 `SYSTEM_INSTRUCTION`과 `temperature=0.2` 설정, 6개 프롬프트 영어 금지 규칙, 영문 괄호 후처리 `strip_english_glosses()`를 도입한다. `ui/overlay.py`에서는 영문 전용 `JMdict` `[사전]` 병합과 `KANJIDIC2` 영어 `meanings` 출력을 제거하고, `review/study.py`에서는 UI 영문 용어를 순수 한국어로 교체한다.

**Tech Stack:** Python 3.11, PySide6 (`QT_QPA_PLATFORM=offscreen`), `google-genai`, `unittest`.

**Spec:** `docs/superpowers/specs/2026-11-20-korean-only-translation-dictionary-design.md`

## Global Constraints

- **일본어·한국어 전용**: 번역·단어 풀이·한자 분해·복습 UI에서 영어 사전식 뜻, 괄호 영문 병기, 로마자를 출력하지 않는다.
- **원문 약어 및 한국어 괄호 보존**: `(친근한 호칭)`, `裏(속 리)`, `(N1)`~`(N5)`, 원문 약어 `HP`/`OK`/`(HP)` 등은 훼손하지 않는다.
- **기존 테스트 계약 보존**: `BATCH_EXPLAIN_PROMPT`의 마지막 줄은 `"단어 목록: {words}"`를 유지하고, `ONE_SHOT_*_PROMPT`는 `"m"`, `"j"` 필드를 유지하며, 깨진 JSON 폴백 동작을 유지한다.

## Review Focus

1. **전각/반각 영문 괄호 및 구두점 인접 케이스**: `"먹다 （to eat; casual）."`, `"裏(back, behind) · 切(cut)"`가 여분 공백 없이 `"먹다."`, `"裏 · 切"`로 정제되는지 검증.
2. **한국어 괄호, 한자 훈음, JLPT, 원문 약어 오삭제 방지**: `"너 (친근한 호칭)"`, `"裏(속 리)"`, `"체력(HP) (N1)"`, `"OK, HP 회복"`이 그대로 유지되는지 검증.
3. **Gemini & OpenAI 백엔드 시스템 지시 및 온도 전달**: `GeminiExplainer`의 `GenerateContentConfig`와 `OpenAICompatExplainer`의 `messages[0]` 모두 `SYSTEM_INSTRUCTION`과 `temperature=0.2`를 전달하는지 검증.
4. **오프라인/프리페치/정제 경로의 JMdict `[사전]` 완전 차단**: `_open_detail_for_morph`(캐시 있음/없음), `update_prefetched_explanations`, `_on_auto_refine_done`, `_format_kanji` 어느 경로에서도 영어 `meanings`나 `[사전]`이 섞이지 않는지 검증.
5. **복습 UI 한계 상태 문구**: `total_due > SESSION_CAP`일 때와 취약 단어(lapses >= `LEECH_LAPSE_THRESHOLD`) 카드일 때 `"due"`, `"Leech"`, `"Cloze"`, `"SRS"` 문자열이 노출되지 않는지 검증.

---

### Task 1: TDD 실패 테스트 작성 (`tests/test_korean_only_output.py`)

**Files:**
- Create: `tests/test_korean_only_output.py`

- [ ] **Step 1: Write failing tests covering all 5 Review Focus areas**
- [ ] **Step 2: Run tests to verify failure before implementation**
  Run: `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m unittest tests.test_korean_only_output -v`
  Expected: FAIL (`ImportError: cannot import name 'SYSTEM_INSTRUCTION'` / `'strip_english_glosses'`).

### Task 2: LLM 시스템 지시·프롬프트·온도·후처리 (`llm/backend.py`)

**Files:**
- Modify: `llm/backend.py:45-125, 328-415, 630-725, 800-965`

- [ ] **Step 1: Add `SYSTEM_INSTRUCTION`, update all 6 prompts, add `strip_english_glosses()`**
- [ ] **Step 2: Apply `strip_english_glosses()` in `parse_scene_json`, `parse_refine_json`, `explain`, `translate`, `prefetch_explanations`**
- [ ] **Step 3: Pass `system_instruction` and `temperature=0.2` in `GeminiExplainer` and `OpenAICompatExplainer`**

### Task 3: 오버레이 영문 사전 차단 & 복습 UI 한글화 (`ui/overlay.py`, `review/study.py`)

**Files:**
- Modify: `ui/overlay.py:815-985, 1085-1135`
- Modify: `review/study.py:33-37, 114, 329-337`

- [ ] **Step 1: Remove JMdict `[사전]` appending/`gloss` storage and KANJIDIC2 English `meanings` in `ui/overlay.py`**
- [ ] **Step 2: Replace `"빈칸(Cloze)"`, `"복습 (SRS)"`, `"Leech"`, `"due"` in `review/study.py`**

### Task 4: 통합 검증 & 커밋

- [ ] **Step 1: Run all unit tests (real PySide6 offscreen + Qt stubs), ruff check, and `--selftest`**
- [ ] **Step 2: Commit staged files cleanly**
