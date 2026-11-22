# Deferred Batch Refinement, Base-Form (Lemma) UI, and Context-Free Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop calling the LLM refinement API on each word save in the translation overlay (`＋ 단어장 추가 (S)`) and instead batch-refine all unrefined words when the vocabulary window (`Alt+V`) opens; display and save words in their dictionary base form (`lemma`) and base reading without extra LLM token usage; and exclude context sentences and `[문맥]` nuance lines from the SRS review session (`ReviewSession`).

**Spec:** `docs/superpowers/specs/2026-11-23-deferred-batch-refine-and-lemma-ui-design.md`

### Task 0: Save Design Spec and Implementation Plan Documents
- [x] **Step 1: Write `docs/superpowers/specs/2026-11-23-deferred-batch-refine-and-lemma-ui-design.md`**
- [x] **Step 2: Write `docs/superpowers/plans/2026-11-23-deferred-batch-refine-and-lemma-ui.md`**

### Task 1: Offline Base-Form Reading Helper & Overlay Base-Form Display (`morph/tokenizer.py`, `llm/backend.py`, `ui/overlay.py`)
- [x] **Step 1: Implement `get_lemma_reading(lemma: str, fallback_reading: str = "") -> str` in `morph/tokenizer.py`**
- [x] **Step 2: Update `ONE_SHOT_VISION_PROMPT` and `ONE_SHOT_TEXT_PROMPT` in `llm/backend.py`**
- [x] **Step 3: Update `Overlay._make_chip`, `Overlay._open_detail_for_morph`, and `Overlay._commit_save` in `ui/overlay.py`**

### Task 2: Deferred Batch Refinement Tracking in `VocabStore` (`review/store.py`)
- [x] **Step 1: Add `refined INTEGER DEFAULT 0` and update `save`, `update_word`, `update_refined`, `update_refined_by_lemma`, and `get_unrefined_words` in `review/store.py`**

### Task 3: Base-Form Display in Vocab Cards & Context-Free Review Session (`review/card.py`, `review/view.py`, `review/study.py`)
- [x] **Step 1: Update `WordCardWidget` (`review/card.py`) and `WordEditDialog` (`review/view.py`) to show base form**
- [x] **Step 2: Add `format_review_meaning` and exclude context in `ReviewSession` (`review/study.py`)**
- [x] **Step 3: Update and add unit tests in `tests/test_low_difficulty_features.py`, `tests/test_medium_difficulty_features.py`, `tests/test_vocab_store.py`, and `tests/test_card_widget.py`**
- [x] **Step 4: Run verification test suites**
