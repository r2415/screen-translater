---
name: fixing-todolist
description: >-
  Use when resolving unchecked items in docs/TODO.md, fixing prioritized review
  findings handed off between Codex and Antigravity, or working through shared
  defect checklists in this repository.
---

# Fixing Tracked Issues

Resolve unchecked (`- [ ]`) items in `docs/TODO.md` strictly by severity (`P0 -> P1 -> P2 -> P3`), **one verified item at a time**, respecting any user priority ceiling (e.g., "P1까지").

## Per-Item Execution Contract

Finish Steps 1–5 for **one item** before starting the next. Never batch edits across multiple items before verifying.

1. **Scope & Order**
   - Read `AGENTS.md` and `docs/TODO.md`. Use `TODOLIST.md` as the navigation page.
   - Select only unchecked (`- [ ]`) items within the requested priority ceiling, ordered `P0 -> P1 -> P2 -> P3`.
   - Do not bundle a lower-priority redesign into a higher-priority fix unless the single root cause strictly requires it.
2. **Reproduce First (RED)**
   - Read the cited files and call sites.
   - Add a targeted test (typically in `tests/test_release_fixes.py`) reproducing the exact scenario from `docs/TODO.md` and run it to confirm it fails before editing production code.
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
5. **Move Verified Issues to `docs/RESOLVED.md`**
   - After the reproduction test passes, move the entry from `docs/TODO.md` to `docs/RESOLVED.md` and mark it `- [x]`.
   - Preserve the issue ID, priority, related files, and reproduction details. Record the cause, fix, and verification results under the existing ID, including the passing test.
   - If blocked or awaiting a decision, keep the entry unchecked in `docs/TODO.md` and record the blocker there.

## Final Gate (After All Target Items)

1. Run the full suite to verify **0 new regressions** beyond the `AGENTS.md` baseline (11 known Windows/Qt-stub failures):
   ```powershell
   $env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest -v
   ```
   Never add `@skip` or weaken pre-existing tests to fake green.
2. Sync `RELEASE_CHECKLIST.md` if any resolved item is tracked there.
3. Run `git status --short` and report modified files, test counts, and remaining unchecked items in `docs/TODO.md`.

## Common Mistakes

| Mistake | Required Fix |
|---|---|
| Batch-editing all items before running tests | Complete reproduce -> fix -> verify -> `[x]` one item at a time |
| Running only `ruff check .` (new errors lost in baseline noise) | Run `ruff check <changed_files>` per item |
| Running `unittest discover` without `QApplication` | Use `.venv\Scripts\python.exe -m pytest` |
| Marking `[x]` before reproduction test passes | Mark `[x]` strictly after RED -> GREEN verification |
| Editing beyond user's ceiling (e.g., fixing P2 when asked "P1까지") | Stop at the requested ceiling and report remaining items |
