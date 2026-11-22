# 단어장 지연 일괄 정제 · 기본형 표시 · 복습 맥락 제외 설계

**Date:** 2026-11-23  
**Status:** Approved  
**Target:** `morph/tokenizer.py`, `llm/backend.py`, `ui/overlay.py`, `review/store.py`, `review/card.py`, `review/view.py`, `review/study.py`

## 1. 목적 및 배경 (Intent & Why)
- 번역 중 단어를 단어장에 등록(`＋ 단어장 추가 (S)`)할 때마다 단건 정제 API가 호출되어 토큰과 대기 시간이 낭비됨.
- 번역 오버레이와 단어장에 문장 내 활용형(예: `食べちゃった`, `食べた`)이 그대로 표시되어 사전 표제어 학습에 불편함.
- 단어 복습(`ReviewSession`) 시 캡처 당시의 맥락 설명(`[문맥]`)과 대사 예문이 함께 나와 단어 자체의 뜻이 아닌 문맥 힌트로 외우게 됨.

## 2. 목표 / 비목표 / 금지사항 (Goals, Non-Goals, Anti-Goals)
- **Goals**:
  1. **단어장 등록 시 즉시 API 호출 제거**: 오버레이에서 `＋ 단어장 추가 (S)` 시 API 호출 없이 즉시 DB에 저장하고, 단어장 창(`Alt+V`)을 열 때 미정제 단어를 10개씩 일괄 정제.
  2. **토큰 추가 소모 없는 기본형(`lemma`) 표시 및 저장**: 로컬 `fugashi`와 원샷 `lemma`를 이용해 번역 오버레이의 단어 칩·상세 패널과 단어장 카드·복습 카드 모두 **기본형 표제어와 기본형 읽기**로 표시.
  3. **복습에서 맥락 제외**: 복습 화면(`ReviewSession`)에서 `[문맥]` 해설과 원문 예문(`context`)을 숨기고 기본형 단어·읽기·`[핵심]` 뜻(및 `[한자]`)만 표시. (단어장 카드 목록에서는 참고용으로 유지)
- **Non-Goals**:
  - 오버레이에서 단어 칩 클릭 시 상세 풀이를 보여주는 기능 변경 없음.
  - 상단 일본어 원문 문장의 인라인 후리가나(`F`) 동작 변경 없음.
- **Anti-Goals**:
  - 기본형 변환을 위해 번역 중 추가 LLM API를 호출하거나 프롬프트 토큰을 늘리는 것.

## 3. 검토한 접근안 (Approaches)
- **접근안 A (선택됨)**: 로컬 오프라인 분석(`fugashi`) + 원샷 기본형(`l`)으로 토큰 추가 없이 기본형 표시·저장 + 저장 시 즉시 API 정제 제거 후 단어장 오픈 시 일괄 정제 + 복습 화면(`ReviewSession`)에서만 `[문맥]` 및 원문 예문 제외(단어장 목록에는 유지).
- **접근안 B (기각)**: 단어장 목록 카드와 일괄 정제 프롬프트에서도 `[문맥]`을 아예 삭제. (단어장 목록에서까지 맥락 참고가 불가능해져 A 선택)

## 4. 상세 설계 (Detailed Design)
1. **로컬 기본형 읽기 보정 및 오버레이 기본형 표시 (`morph/tokenizer.py`, `llm/backend.py`, `ui/overlay.py`)**
   - `morph/tokenizer.py`에 `get_lemma_reading(lemma: str, fallback_reading: str = "") -> str` 추가: 로컬 `fugashi`로 기본형(`lemma`)의 히라가나 읽기를 추출(추가 토큰 0). `ONE_SHOT_VISION_PROMPT` / `ONE_SHOT_TEXT_PROMPT`의 `r` 설명도 기본형의 히라가나 읽기로 명시.
   - `Overlay._make_chip`, `Overlay._open_detail_for_morph`에서 칩 라벨과 상세 패널 제목·한자 분해·`Saved` 저장 단어를 모두 기본형(`m.lemma or m.surface`)과 기본형 읽기로 표시·저장.
2. **저장 시 즉시 정제 제거 & 단어장 오픈 시 일괄 정제 (`ui/overlay.py`, `review/store.py`, `review/view.py`)**
   - `Overlay._commit_save()`에서 `self._maybe_auto_refine_saved(saved)` 호출 제거.
   - `saved_words` 테이블에 `refined INTEGER DEFAULT 0` 컬럼을 추가하고, `VocabStore.get_unrefined_words()`가 `COALESCE(jlpt, '') = ''`뿐 아니라 `refined = 0`이면서 구조화 태그(`[핵심]`/`[문맥]`/`[한자]`)가 없는 1줄 요약 단어도 포함하도록 확장해 단어장 창을 열 때(`ReviewWindow.showEvent`) 일괄 정제되게 함. 사용자가 `update_word`로 직접 편집하거나 `update_refined`가 완료된 단어는 `refined = 1`로 표시해 재정제를 방지.
3. **단어장 카드 기본형 표기 및 복습 맥락 제외 (`review/card.py`, `review/view.py`, `review/study.py`)**
   - `WordCardWidget`과 `WordEditDialog`의 단어 표기를 `lemma or surface` 단독(기본형)으로 표시.
   - `ReviewSession` (`review/study.py`): 표제어를 `row["lemma"] or row["surface"]` 기본형으로 표시하고, `format_review_meaning()`을 통해 `[문맥]` 줄을 제외한 `[핵심]` 뜻(및 `[한자]` 풀이)만 표시하며, 뒷면(`_reveal`)에서 원문 예문(`self._context`)을 숨김.
