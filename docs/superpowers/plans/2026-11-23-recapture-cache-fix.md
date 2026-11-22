# Recapture Cache Fix & New Capture Button Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the re-capture bug where re-capturing (`🔄 재캡처 (R)` / `Alt+R`) or capturing a dialogue box with changed text returns the stale previous translation from the dHash fuzzy image cache, ensure the overlay is fully hidden before grabbing the screen, and add a dedicated `✂ 새 영역 (C)` button (`C` shortcut) to the overlay toolbar.

**Architecture:**
1. Remove the 9×8 `dHash` near-duplicate fuzzy match from `PersistentLLMCache.get_scene` and `_CachedTextExplainer._lookup_cached_scene` so normal image cache hits only occur on exact MD5 `img_hash` matches, and add `bypass_cache: bool = False` across `Explainer.analyze_image`, `Explainer.analyze_image_stream`, and `Explainer.analyze_text` (`GeminiExplainer`, `OpenAICompatExplainer`, `GeminiFallbackExplainer`) so explicit re-captures always force fresh analysis and overwrite the cache.
2. Update `CaptureCoordinator` (`main.py`) so `do_recapture` passes `bypass_cache=True` to `_start_analysis` / `_analyze_capture`, connect `overlay.capture_requested` to `coordinator.do_capture`, and add a short DWM settle delay (`HIDE_OVERLAY_SETTLE_SEC = 0.035`, skipped when `QT_QPA_PLATFORM == "offscreen"`) in `_hide_overlay_for_capture` after hiding a visible overlay.
3. Add `capture_requested = Signal()` and `self._new_capture_btn = QPushButton("✂ 새 영역 (C)")` (plus `C` key shortcut in `keyPressEvent`) to `Overlay` (`ui/overlay.py`), and always overwrite `self._trans_cache[text]`, `self._brief_cache`, and `self._llm_cache` when a fresh translation/result arrives.

**Tech Stack:** Python 3.11 (`.venv\Scripts\python.exe`), PySide6, Pillow, unittest.

**Spec:** `docs/superpowers/specs/2026-11-23-recapture-cache-fix-design.md`

## Global Constraints

- Test runner command: `.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
- Keep `compute_dhash` and `hamming_distance` intact for `CaptureCoordinator.poll_watch_region` (`👁 자동 감시 (W)`).
- Maintain backwards compatibility with 1-argument mock functions in existing unit tests (e.g., `explainer.analyze_image.side_effect = lambda _img: ...`): in `_analyze_capture`, only pass `bypass_cache=True` when `bypass_cache` is True, and fall back to calling without `bypass_cache` if `TypeError` is raised by a test mock.
- Do not sleep in `_hide_overlay_for_capture` when `os.environ.get("QT_QPA_PLATFORM") == "offscreen"` or when the overlay was not visible, keeping offscreen unit tests instant.

## Review Focus

1. **Same dialogue box, new dialogue line (different image bytes, similar 9×8 dHash `hamming_distance <= 4`)**: `analyze_image` and `analyze_image_stream` must NOT return the previous line's cached `SceneAnalysis`; they must call the vision LLM and return the new translation.
2. **Explicit re-capture (`do_recapture`) on identical image bytes**: even when the captured image has the exact same MD5 `img_hash`, `do_recapture` passes `bypass_cache=True` so `analyze_image` / `analyze_image_stream` / `analyze_text` bypasses in-memory and SQLite caches, calls the LLM fresh, and overwrites the cache with the new result.
3. **Overlay `✂ 새 영역 (C)` button and `C` hotkey**: clicking `_new_capture_btn` or pressing `C` while the overlay has focus (and is not loading) emits `capture_requested`, which triggers `CaptureCoordinator.do_capture()`.
4. **Overlay hide before capture (`_hide_overlay_for_capture`)**: hides the overlay, processes Qt events, and waits `hide_settle_sec` (when not offscreen) before `select_fn` or `capture_rect_fn` grabs the screen.
5. **1-arg test mocks on `explainer.analyze_image` / `analyze_text`**: if a mock in existing tests does not accept `bypass_cache`, `_analyze_capture` catches `TypeError` and calls it without the keyword argument so no existing test breaks.

---

### Task 0: Save Design Spec and Implementation Plan Documents

**Files:**
- Create: `docs/superpowers/specs/2026-11-23-recapture-cache-fix-design.md`
- Create: `docs/superpowers/plans/2026-11-23-recapture-cache-fix.md`

- [x] **Step 1: Write `docs/superpowers/specs/2026-11-23-recapture-cache-fix-design.md`** with the approved design specification from the conversation.
- [x] **Step 2: Write `docs/superpowers/plans/2026-11-23-recapture-cache-fix.md`** with this implementation plan.

---

### Task 1: Fix Image Cache False-Positives and Add `bypass_cache` in `llm/backend.py`

**Files:**
- Modify: `llm/backend.py:511-522`, `llm/backend.py:604-697`, `llm/backend.py:818-832`, `llm/backend.py:909-975`, `llm/backend.py:1026-1125`, `llm/backend.py:1233-1241`
- Test: `tests/test_high_difficulty_features.py`, `tests/test_image_cache.py`

**Interfaces:**
- Produces:
  - `Explainer.analyze_image(self, image, *, bypass_cache: bool = False) -> SceneAnalysis`
  - `Explainer.analyze_image_stream(self, image, on_partial=None, *, bypass_cache: bool = False) -> SceneAnalysis`
  - `Explainer.analyze_text(self, sentence: str, *, bypass_cache: bool = False) -> SceneAnalysis`
  - `PersistentLLMCache.get_scene(self, img_hash: str) -> SceneAnalysis | None` (exact `img_hash` lookup only; optional unused `dhash: int | None = None, max_dist: int = 0` parameters may be kept for signature compatibility if needed, but fuzzy dHash fallback when `img_hash` misses must be removed)
  - `_CachedTextExplainer._lookup_cached_scene(self, image, img_hash: str) -> tuple[SceneAnalysis | None, int]` (only returns cached scene when `img_hash` matches in `self._image_cache` or `self._persistent_cache.get_scene(img_hash)`)

- [x] **Step 1: Update tests in `tests/test_high_difficulty_features.py` and `tests/test_image_cache.py`**
- [x] **Step 2: Run the test to verify it fails before implementation**
- [x] **Step 3: Implement exact-hash-only lookup and `bypass_cache` in `llm/backend.py`**
- [x] **Step 4: Run tests to verify they pass**

---

### Task 2: Add `✂ 새 영역 (C)` Button & Shortcut to `Overlay` and Refresh Cache on Re-Translation

**Files:**
- Modify: `ui/overlay.py:282-286`, `ui/overlay.py:391-452`, `ui/overlay.py:546-704`, `ui/overlay.py:1240-1244`, `ui/overlay.py:1348-1358`, `ui/overlay.py:1639-1689`
- Modify: `tests/test_ui_fixes.py:241-261`
- Test: `tests/test_low_difficulty_features.py`

**Interfaces:**
- Produces on `Overlay`:
  - `capture_requested = Signal()`
  - `self._new_capture_btn = QPushButton("✂ 새 영역 (C)")`
  - `Overlay._on_new_capture_clicked(self) -> None`
  - Key `C` (`getattr(Qt.Key, "Key_C", 67)`) in `Overlay.keyPressEvent` calls `self._on_new_capture_clicked()`

- [x] **Step 1: Add `Key_C = 67` to `tests/test_ui_fixes.py` stub and write failing test in `tests/test_low_difficulty_features.py`**
- [x] **Step 2: Run the test to verify it fails**
- [x] **Step 3: Implement `capture_requested`, `_new_capture_btn`, and `C` key handling in `ui/overlay.py`**
- [x] **Step 4: Run test to verify it passes**

---

### Task 3: Wire `bypass_cache=True` on Re-Capture, Connect `capture_requested`, and Settle Overlay Hide in `main.py`

**Files:**
- Modify: `main.py:51-55`, `main.py:190-294`, `main.py:324-345`, `main.py:436-471`
- Test: `tests/test_capture_ux_and_single_instance.py`, `tests/test_low_difficulty_features.py`

**Interfaces:**
- Consumes:
  - `Explainer.analyze_image(..., bypass_cache=...)`, `Explainer.analyze_image_stream(..., bypass_cache=...)`, `Explainer.analyze_text(..., bypass_cache=...)`
  - `Overlay.capture_requested`
- Produces:
  - `HIDE_OVERLAY_SETTLE_SEC = 0.035`
  - `_analyze_capture(image, ocr, explainer, one_shot: bool, on_partial=None, bypass_cache: bool = False)`
  - `CaptureCoordinator._start_analysis(self, image, rect, *, bypass_cache: bool = False) -> None`
  - `CaptureCoordinator._ocr_worker(self, req_id: int, image, rect, bypass_cache: bool = False) -> None`
  - `CaptureCoordinator.do_recapture(self, rect=None) -> None` calls `self._start_analysis(image, captured_rect, bypass_cache=True)`

- [x] **Step 1: Write failing tests in `tests/test_low_difficulty_features.py`**
- [x] **Step 2: Run the test to verify it fails**
- [x] **Step 3: Implement `bypass_cache` wiring, `capture_requested` connection, and overlay hide settle in `main.py`**
- [x] **Step 4: Run the full test suite to verify all tests pass**
