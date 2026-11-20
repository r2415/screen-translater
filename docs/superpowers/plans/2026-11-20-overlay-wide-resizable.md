# 번역 오버레이 와이드 1단 UI & 자유 크기 조절 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `Overlay` 창이 항상 500px로 고정되고 세로로 화면 밖으로 잘리던 문제를 해결해, 원문·번역·단어 칩·상세 풀이까지 한눈에 들어오는 와이드 1단 크기 조절 가능 오버레이로 개선한다.

**Architecture:** `setFixedWidth()`와 숨겨진 칩 크기 측정 버그를 제거하고, 화면 폭(`55% ~ 88%`, `680px ~ 1480px`)과 내용(원문·번역·칩·캡처 영역)을 모두 반영해 창 폭을 자동 산출한다. 상단(원문+닫기 버튼·번역·툴바)은 고정하고 하단(단어 칩 + 상세 패널)은 투명 `QScrollArea`로 감싸 최대 높이(`85%`) 내에서 안전하게 표시하며, 4면 테두리/모서리 및 우하단 그립으로 자유롭게 크기를 조절할 수 있게 한다.

**Tech Stack:** Python 3.11, PySide6 (`QT_QPA_PLATFORM=offscreen` 검증 지원), `unittest` (실제 PySide6 + Qt 스텁 양립).

**Spec:** `docs/superpowers/specs/2026-11-20-overlay-wide-resizable-design.md`

## Global Constraints

- **자동 폭 범위**: `MIN_AUTO_WIDTH = 680`, `MAX_AUTO_WIDTH = 1480`, `MIN_AUTO_WIDTH_RATIO = 0.55`, `MAX_AUTO_WIDTH_RATIO = 0.88`, `SCREEN_MARGIN = 12`.
- **세로 높이 및 최소 크기**: `MAX_HEIGHT_RATIO = 0.85`, 최소 창 크기 `MIN_WINDOW_WIDTH = 460`, `MIN_WINDOW_HEIGHT = 120` (작은 화면에서는 화면 여백 안으로 안전 클램핑).
- **타이포그래피**: `#sentence` `19px`, `#transText` `16px`, `#surface` `19px`, `#reading` `12px`, 칩 여백 `(9, 4, 9, 4)`, `#detailTitle` `19px`, `#detailKanji` `15px`, `#detailLlm` `16px`. `box-shadow` 제거.
- **리사이즈 UX**: `RESIZE_MARGIN = 8` 4면 테두리/모서리 + 우하단 `"◢"` 그립 드래그 크기 조절, 가로 리사이즈 시 세션 동안 `_user_width` 유지, 그립 더블클릭/`reset_user_size()` 시 복원.
- **호환성**: 기존 공개 시그널(`cancelled`, `recapture_requested`, `auto_watch_toggled`), 단축키, 내부 위젯 속성명, `tests.test_ui_fixes._install_qt_stubs_if_needed()` 스텁 환경 모두 100% 호환 유지.

## Review Focus

1. **로딩 오버레이 직후 다수 칩 결과 표시 (`show_loading` → `show_result`)**: 숨겨진 자식 칩의 `sizeHint`가 `(0, 0)`으로 계산되어 폭이 500px로 고정되지 않고 55% 이상으로 확장되는지 검증.
2. **칩 수는 적은데 원문/번역 또는 캡처 영역만 넓은 경우**: 칩 너비만이 아니라 문장/번역/캡처 영역 폭을 함께 반영해 충분히 넓게 열리는지 검증.
3. **고DPI/노트북 작은 화면(`1280x680`, `640x480`)에서 많은 칩 + 긴 상세 패널 펼침**: 창 높이가 화면 85%를 넘지 않고, 창 위치가 화면 상/하/좌/우 밖으로 이탈하지 않는지 검증.
4. **스트리밍 부분 번역(`show_partial_translation`) 중 길이 증가**: 사용자 지정 폭이 없을 때 스트리밍 텍스트 길이에 맞춰 폭이 자연스럽게 넓어지는지 검증.
5. **로딩 중 닫기(`✕`) 버튼 클릭 vs 결과 표시 후 닫기 버튼 클릭**: 로딩 중에는 `cancelled` 시그널을 1회 방출하고 `_is_loading`을 해제하며, 일반 결과에서는 `cancelled` 없이 창만 닫히고 `_watch_btn`은 로딩 중 숨겨지는지 검증.

---

### Task 1: Qt 스텁 보강 (`tests/test_ui_fixes.py`)

**Files:**
- Modify: `tests/test_ui_fixes.py:71-645`

**Interfaces:**
- Produces: 스텁 환경(`PySide6` 미설치/비활성)에서도 `QScrollArea`, `QFrame.Shape.NoFrame`, `WA_Hover`, `Size*Cursor`, `ScrollBarPolicy`, `setMinimumSize`/`setMaximumSize`/`setGeometry`/`geometry`/`frameGeometry` 등이 동작하는 Qt 스텁.

- [ ] **Step 1: Update `_install_qt_stubs_if_needed()` in `tests/test_ui_fixes.py`**
  Add `QPoint.toPoint`, `QRect.topLeft/bottomRight/size/setLeft/setRight/setTop/setBottom`, `Qt.WidgetAttribute.WA_Hover`, `Qt.CursorShape` resize cursors, `Qt.ScrollBarPolicy`, `QWidget` size/geometry/cursor/eventFilter methods, `QFrame.Shape` + `setFrameShape`, `QScrollArea` scrollbar/frame/viewport methods, and `QLayout.activate/hasHeightForWidth/heightForWidth`.

- [ ] **Step 2: Run existing stub tests to confirm baseline intact**
  Run: `.venv\Scripts\python.exe -c "import sys, unittest; sys.modules['PySide6']=None; suite=unittest.defaultTestLoader.loadTestsFromName('tests.test_ui_fixes'); res=unittest.TextTestRunner(verbosity=2).run(suite); raise SystemExit(0 if res.wasSuccessful() else 1)"`
  Expected: PASS.

---

### Task 2: 와이드 리사이저블 오버레이 TDD 실패 테스트 작성 (`tests/test_overlay_layout.py`)

**Files:**
- Create: `tests/test_overlay_layout.py`

**Interfaces:**
- Consumes: `ui.overlay.Overlay`, `ui.overlay.RESIZE_MARGIN`, `ui.overlay._STYLE`, `Overlay._hit_test_edges`, `Overlay._apply_resize_drag`, `Overlay.reset_user_size`, `Overlay._close_btn`, `Overlay._body_scroll`, `Overlay._body_widget`

- [ ] **Step 1: Write failing layout, boundary, resize, and close-button tests in `tests/test_overlay_layout.py`**
  Cover all 5 Review Focus cases plus `box-shadow` check and manual resize persistence (`_user_width`).

- [ ] **Step 2: Run new tests to verify they fail before implementation**
  Run: `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m unittest tests.test_overlay_layout -v`
  Expected: FAIL (500px lock / missing `_body_scroll`, `_close_btn`, `_hit_test_edges`, `reset_user_size`).

---

### Task 3: `ui/overlay.py` 와이드 1단 레이아웃 · 스크롤 · 리사이즈 구현

**Files:**
- Modify: `ui/overlay.py:1-1101`

**Interfaces:**
- Consumes: `PySide6` (`QScrollArea`, `QFontMetrics`, `QGuiApplication`, `QEvent`)
- Produces: Updated `Overlay`, `_FlowLayout`, `_ResizeGrip` with screen-bounded wide auto-sizing, edge/corner/grip resizing, `_body_scroll`, `_close_btn`, `reset_user_size()`.

- [ ] **Step 1: Add layout constants and update `_STYLE` (typography, scrollbar, closeBtn, resizeGrip, remove `box-shadow`)**
- [ ] **Step 2: Fix `_FlowLayout._item_size_hint` for hidden widgets and tighten chip spacing/margins**
- [ ] **Step 3: Restructure `Overlay.__init__` with fixed header (`_text` + `_close_btn`, `_trans_label`, `trow`), `_body_scroll`/`_body_widget` (`_chip_host` + `_panel`), and `_resize_grip`**
- [ ] **Step 4: Implement `_compute_auto_width`, `_compute_desired_height`, `_apply_size_bounds`, `_place`, `_relayout`, `_clamp_to_screen`, and fix `show_loading`/`show_partial_translation`/`show_result`**
- [ ] **Step 5: Implement frameless edge/corner/grip drag resizing (`_hit_test_edges`, `_apply_resize_drag`, `reset_user_size`, `eventFilter`, mouse handlers) while preserving drag-to-move**
- [ ] **Step 6: Run tests, stub tests, ruff, and `--selftest`**
  Run:
  - `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m unittest tests.test_overlay_layout -v`
  - Subprocess stub test suite (`tests.test_ui_fixes`, `tests.test_low_difficulty_features`, `tests.test_medium_difficulty_features`, `tests.test_high_difficulty_features`)
  - `.venv\Scripts\ruff.exe check ui/overlay.py tests/test_overlay_layout.py tests/test_ui_fixes.py`
  - `.venv\Scripts\python.exe main.py --selftest`
  Expected: All PASS, 0 warnings, `SELFTEST OK`.

- [ ] **Step 7: Commit**
  ```bash
  git add docs/superpowers/specs/2026-11-20-overlay-wide-resizable-design.md docs/superpowers/plans/2026-11-20-overlay-wide-resizable.md ui/overlay.py tests/test_overlay_layout.py tests/test_ui_fixes.py
  git commit -m "feat(ui): make translation overlay wide, screen-bounded, and resizable"
  ```
