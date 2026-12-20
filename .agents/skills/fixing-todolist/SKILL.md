---
name: fixing-todolist
description: >-
  Use when resolving unchecked items in TODOLIST.md, fixing P0/P1/P2 review
  findings handed off between Codex and Antigravity, or working through shared
  defect checklists in this repository.
---

# Fixing TODOLIST Items

Resolve unchecked (`- [ ]`) items in `TODOLIST.md` strictly by severity (`P0 -> P1 -> P2`), **one verified item at a time**, respecting any user priority ceiling (e.g., "P1까지").

## Per-Item Execution Contract

Finish Steps 1–5 for **one item** before starting the next. Never batch edits across multiple items before verifying.

1. **Scope & Order**
   - Read `TODOLIST.md` and `AGENTS.md`.
   - Select only unchecked (`- [ ]`) items within the requested priority ceiling (`P0`, `P1`, or all), ordered `P0 -> P1 -> P2`.
   - Do not bundle a lower-priority redesign into a higher-priority fix unless the single root cause strictly requires it.
2. **Reproduce First (RED)**
   - Read the cited files and call sites.
   - Add a targeted test (typically in `tests/test_release_fixes.py`) reproducing the exact scenario from `TODOLIST.md` and run it to confirm it fails before editing production code.
3. **Minimal Fix (GREEN)**
   - Apply the smallest root-cause fix preserving existing APIs, idempotent SQLite migrations, Qt `Bridge` thread safety, and `busy`/`req_id` guards.
4. **Verify Immediately**
   - Run targeted `pytest` and `ruff` on touched files (PowerShell 5.1: chain with `;`, never `&&`):
     ```powershell
     $env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest tests/test_release_fixes.py <related_tests> -v
     .venv\Scripts\ruff.exe check <changed_files>
     ```
   - Require **0 new lint warnings** on modified lines (and 0 total warnings in `tests/test_release_fixes.py`).
   - Every new UI/DB test must use `QApplication.instance() or QApplication([])`, pump `processEvents()` for Qt signals/timers, and close `VocabStore`/widgets in `finally:` to prevent Windows `[WinError 32]`.
5. **Update `TODOLIST.md` Immediately**
   - Change `- [ ]` to `- [x]` **only after** the item's reproduction test passes.
   - Keep the original wording intact; append a `- 수정 및 검증:` sub-bullet naming the fix and passing test.
   - If blocked or needing a decision, leave `- [ ]` and record the blocker.

## Final Gate (After All Target Items)

1. Run the full suite to verify **0 new regressions** beyond the `AGENTS.md` baseline (11 known Windows/Qt-stub failures):
   ```powershell
   $env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest -v
   ```
   Never add `@skip` or weaken pre-existing tests to fake green.
2. Sync `RELEASE_CHECKLIST.md` if any resolved item is tracked there.
3. Run `git status --short` and report modified files, test counts, and remaining unchecked items.

## Common Mistakes

| Mistake | Required Fix |
|---|---|
| Batch-editing all items before running tests | Complete reproduce -> fix -> verify -> `[x]` one item at a time |
| Running only `ruff check .` (new errors lost in baseline noise) | Run `ruff check <changed_files>` per item |
| Running `unittest discover` without `QApplication` | Use `.venv\Scripts\python.exe -m pytest` |
| Marking `[x]` before reproduction test passes | Mark `[x]` strictly after RED -> GREEN verification |
| Editing beyond user's ceiling (e.g., fixing P2 when asked "P1까지") | Stop at the requested ceiling and report remaining items |
