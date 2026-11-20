# 번역·사전 불필요한 영어 제거 (일본어·한국어 전용) 설계

**Date:** 2026-11-20  
**Status:** Approved  
**Target:** `llm/backend.py`, `ui/overlay.py`, `review/study.py`, `tests/test_korean_only_output.py`

---

## 1. Intent and the Why

### 배경
현재 번역 결과, 단어 풀이, 한자 분해, 복습 화면 곳곳에 불필요한 영어가 노출되는 문제가 있다.
1. 오프라인 사전(`JMdict` 단어 뜻, `KANJIDIC2` 한자 `meanings`)이 영어로만 구성되어 있어, 한국어 AI 설명이 있어도 상세 패널 하단에 `[사전] <영어 뜻>`이 덧붙고 한자 풀이에도 `뜻 <영어>`가 출력된다.
2. `llm/backend.py`의 6개 프롬프트와 Gemini/OpenAI 호출 설정에 "영어·로마자 금지" 규칙 및 `system_instruction`·낮은 `temperature`가 없어 경량 모델이 한국어 설명 중간에 `(betrayal)` 같은 영문 사전식 괄호 주석이나 로마자를 섞어 출력한다.
3. 복습 창(`review/study.py`) UI 문구에 `"빈칸(Cloze)"`, `"⚠ 취약 단어(Leech)"`, `"오늘 due ..."` 등 영어 단어가 혼재되어 있다.

### 목표
- 번역문, 단어 풀이, 한자 분해, 복습 화면 전체에서 불필요한 영어 표현을 제거하고 **일본어와 한국어만으로 구성**한다.

### Non-Goals & Anti-Goals
- **Non-Goals**: 사전 DB 유무 오탐/영속 캐시/후리가나 누락/자동 감시 자가 캡처(3단계), 단어장 정제 누락·동형어 덮어쓰기(4단계), 오프라인 한국어 상용한자 훈음 데이터 내장(방식 B).
- **Anti-Goals**:
  - 일본어 원문 대사에 원래 적혀 있는 영문 약어(`HP`, `MP`, `OK` 등)를 훼손하는 것
  - 한국어 괄호 설명(`(친근한 호칭)`, `裏(속 리)`)이나 JLPT 등급(`N1`~`N5`)을 훼손하는 것
  - 기존 JSON 파싱 폴백 및 프리페치 프롬프트 계약(`단어 목록:` 등) 파괴

---

## 2. Approaches Considered

### 방식 A: 영어 출력 전면 차단 + AI 한국어 전용 강화 *(Selected)*
- 영문 오프라인 사전 노출을 차단하고, AI 시스템 지시·프롬프트·온도(0.2) 설정과 영문 괄호 후처리를 결합하며, 복습 UI 영문 문구를 한국어로 통일한다.
- **선택 이유**: 외부 데이터 추가 없이 가볍고 깔끔하며, 온라인 원샷 모드에서는 AI가 문맥에 맞는 한국어 한자 훈음까지 바로 생성한다.

### 방식 B: 오프라인 한국어 한자 훈음 사전 내장 *(Rejected)*
- 완전 오프라인에서도 한자 뜻을 볼 수 있으나, 외부 데이터·라이선스 관리 부담이 늘고 온라인 AI 한자 풀이와 역할이 겹친다.

---

## 3. Detailed Design

### 3.1 AI 시스템 지시·프롬프트·온도 & 후처리 (`llm/backend.py`)
- 공통 `SYSTEM_INSTRUCTION` 추가: 일본어·한국어만 사용, 영어·영문 사전식 뜻·괄호 영문 병기·로마자 절대 금지, 한자어는 한국어 훈음(`裏(속 리)`) 표기, 원문 대사의 영문 약어(`HP`, `OK` 등)만 예외 유지.
- `GeminiExplainer`: `_gen()`과 `analyze_image_stream()`에서 `types.GenerateContentConfig(system_instruction=SYSTEM_INSTRUCTION, temperature=0.2, ...)` 전달.
- `OpenAICompatExplainer`: `_call_text_llm()`, `analyze_image()`, `analyze_image_stream()`에서 첫 메시지로 `{"role": "system", "content": SYSTEM_INSTRUCTION}` 추가(`temperature: 0.2`).
- 6개 프롬프트(`PROMPT`, `TRANSLATE_PROMPT`, `BATCH_EXPLAIN_PROMPT`, `ONE_SHOT_VISION_PROMPT`, `ONE_SHOT_TEXT_PROMPT`, `VOCAB_REFINE_PROMPT`)에 영어·로마자 금지 규칙 명시.
- `strip_english_glosses(text)`: 전각·반각 괄호 안에 한글/일본어 없이 영어 사전식 설명(`(betrayal)`, `（to eat; casual）`, `裏(back, behind)`)만 들어있는 경우 줄 단위로 제거하고 공백을 정리(한국어 괄호, `(HP)`, `(N1)`~`(N5)` 등은 보존). `parse_scene_json`, `parse_refine_json`, `explain`, `translate`, `prefetch_explanations`에 적용.

### 3.2 오프라인 영어 사전 노출 차단 (`ui/overlay.py`)
- `_format_kanji()`: `KANJIDIC2`의 영어 `meanings`(`뜻 ...`) 출력 제거 → 한국어 음(`음 ...`), 음독(`音 ...`), 훈독(`訓 ...`)만 표시.
- `_open_detail_for_morph()`, `update_prefetched_explanations()`, `_on_auto_refine_done()`: 영어 전용 JMdict `[사전]` 병합 및 신규 `Saved.gloss` 저장 제거.

### 3.3 복습 UI 문구 한글화 (`review/study.py`)
- `STUDY_MODES`: `("cloze", "빈칸(Cloze)")` → `("cloze", "빈칸 채우기")`
- 창 제목: `"복습 (SRS)"` → `"단어 복습"`
- 노트 라벨: `"⚠ 취약 단어(Leech) · ★ 자동 중요 표시"` → `"⚠ 자주 틀린 단어 · ★ 자동 중요 표시"`, `"오늘 due ..."` → `"오늘 복습 대상 ..."`
