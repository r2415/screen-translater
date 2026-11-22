# Vocab Batch Refinement Dedicated Model Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Separate the vocabulary batch refinement model (`GEMINI_REFINE_MODEL` / `OPENAI_REFINE_MODEL`) from the capture/general model (`GEMINI_MODEL` / `OPENAI_MODEL`), defaulting Gemini vocabulary refinement to `gemini-4-hydrogen` while keeping screen capture on `gemini-3.5-flash-lite`.

**Spec:** `docs/superpowers/specs/2026-11-23-vocab-refine-model-separation-design.md`

### Task 0: Save Design Spec and Implementation Plan Documents
- [x] **Step 1: Write `docs/superpowers/specs/2026-11-23-vocab-refine-model-separation-design.md`**
- [x] **Step 2: Write `docs/superpowers/plans/2026-11-23-vocab-refine-model-separation.md`**

### Task 1: Add `DEFAULT_GEMINI_REFINE_MODEL`, `GEMINI_REFINE_MODEL`, and `OPENAI_REFINE_MODEL` (`config.py`, `.env.example`)
- [x] **Step 1: Update `config.py` and `.env.example`**

### Task 2: Route `refine_words_batch` to `_refine_model` in `llm/backend.py` and Add Tests in `tests/test_llm_refine.py`
- [x] **Step 1: Update `llm/backend.py` and `tests/test_llm_refine.py`**
- [x] **Step 2: Run full verification test suites**
