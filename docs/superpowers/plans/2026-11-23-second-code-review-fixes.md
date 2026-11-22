# Second Code Review Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 2차 코드 검수에서 발견된 대용량 단어장(`> 50개`) 페이지네이션 카운트·행 동기화 버그, 백그라운드 정제 워커 스레드의 DB 종료 예외 미방어, 오버레이 가시성 가드(`_widget_shown`) 및 `_call_analysis` 예외 범위 누락, 그리고 스텁 Qt(헤드리스 `PySide6` 미설치) 모드의 테스트 13건 실패를 모두 수정한다.

**Architecture:**
1. `ReviewWindow._remove_card_widget`에서 카드 삭제/필터 제외 시 `self._filtered_rows`와 `self._rendered_count`를 함께 동기화하고, `_update_counts_and_due`가 렌더링된 위젯 수가 아닌 필터링된 전체 행 수(`len(self._filtered_rows)`)를 표시하도록 수정하며, `start_auto_refine`의 백그라운드 `_worker` 내부 DB 호출에도 `sqlite3.ProgrammingError` 방어를 추가한다.
2. `Overlay`의 `update_prefetched_explanations`·`_on_auto_refine_done` 및 `Key_W` 단축키 가드를 `_widget_shown()`으로 통일하고, `main.py` `_call_analysis`의 `except TypeError:`가 `bypass_cache` 인자 미지원 에러만 폴백하도록 좁히며, `README.md`와 테스트 메서드명을 현행 동작에 맞게 정리한다.
3. `tests/test_ui_fixes.py`의 Qt 스텁(`QRect` 복사 생성자, `QPoint.__eq__`, `QWidget.x/y/size/windowTitle`, `_SignalInstance.disconnect`, `QPixmap`)을 보완하고 번역 워커 스레드 테스트에 동기화 게이트(`threading.Event`)를 적용해 실제 `PySide6`와 스텁 Qt 양쪽에서 전체 테스트가 100% 통과하도록 만든다.

**Tech Stack:** Python 3.11 (`.venv\Scripts\python.exe`), PySide6, SQLite3, unittest.

**Spec:** `docs/superpowers/specs/2026-11-23-deferred-batch-refine-and-lemma-ui-design.md`, `docs/superpowers/specs/2026-11-23-recapture-cache-fix-design.md`, `docs/superpowers/specs/2026-11-23-vocab-refine-model-separation-design.md`

## Global Constraints

- Real-PySide6 test command: `.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v`
- Stub-Qt test command: `.\.venv\Scripts\python.exe -c "import sys, unittest; sys.modules['PySide6'] = None; suite = unittest.defaultTestLoader.discover('tests', pattern='test_*.py'); res = unittest.TextTestRunner(verbosity=1).run(suite); sys.exit(0 if res.wasSuccessful() else 1)"`
- 위 두 명령 모두 실패·에러·트레이스백 0건(`OK`)으로 통과해야 한다.
- 워킹 트리에 기존 미커밋 변경 사항이 있으므로 사용자 요청 전까지 `git commit`은 실행하지 않는다.

## Review Focus

1. **65개 단어(`PAGE_SIZE=50` 초과)가 있는 단어장에서 첫 페이지 카드 1개를 삭제한 뒤 `더 보기`를 누르는 경우**: 삭제 직후 상단 카운트가 `"총 49개"`가 아니라 `"총 64개"`로 표시되어야 하고, `더 보기` 클릭 시 남은 15개 카드가 누락·중복 없이 로드되어 총 64개 카드 위젯이 렌더링되어야 한다.
2. **LLM 정제 API 호출이 0.5초 이상 걸리는 도중 창과 `VocabStore`가 닫히는 경우**: `closeEvent`의 `join(timeout=0.5)`가 먼저 끝난 뒤 워커 스레드가 깨어나 `update_refined` 또는 `get_unrefined_words`를 호출하더라도 `sqlite3.ProgrammingError`가 백그라운드 스레드에서 발생하지 않아야 한다.
3. **캡처 영역(`rect=None`)이 없어 `_watch_btn`이 숨겨진 상태에서 오버레이에서 `W` 키를 누르는 경우**: `toggle_auto_watch()`가 호출되지 않아야 한다.
4. **`_analyze_capture`에서 백엔드 내부 구현 버그로 `TypeError`(예: `"unsupported operand type"`)가 발생한 경우**: `_call_analysis`가 이를 `bypass_cache` 미지원으로 오인해 LLM API를 재호출하지 않고 즉시 원래 `TypeError`를 전파해야 한다.
5. **`PySide6`가 설치되지 않은 스텁 Qt 환경에서 전체 테스트 스위트를 실행하는 경우**: `test_capture_ux_and_single_instance.py`, `test_korean_only_output.py`, `test_overlay_layout.py`, `test_low_difficulty_features.py`를 포함한 전체 테스트가 100% 통과해야 한다.

---

### Task 0: Save Implementation Plan Document

**Files:**
- Create: `docs/superpowers/plans/2026-11-23-second-code-review-fixes.md`

- [x] **Step 1: Write `docs/superpowers/plans/2026-11-23-second-code-review-fixes.md`** with this implementation plan.

---

### Task 1: Fix Paginated Vocabulary Count / `_filtered_rows` Sync & Guard Refine Worker DB Calls

**Files:**
- Modify: `review/view.py:501-515`, `review/view.py:556-564`, `review/view.py:656-700`
- Modify: `tests/test_high_difficulty_features.py:335-376`
- Modify: `tests/test_auto_refine_pipeline.py:245-263`

**Interfaces:**
- Produces in `review/view.py`:
  - `ReviewWindow._remove_card_widget(self, row_id: int) -> None`: removes matching card from `self._card_widgets`, decrements `self._rendered_count = max(0, self._rendered_count - 1)`, removes matching row from `self._filtered_rows`, and updates `self._btn_load_more` text/visibility.
  - `ReviewWindow._update_counts_and_due(self, shown_count: int | None = None) -> None`: uses `shown = len(self._filtered_rows) if shown_count is None else shown_count`.
  - `ReviewWindow.start_auto_refine._worker`: wraps `self._vocab.get_unrefined_words(limit=0)` and `self._vocab.update_refined(row_id, jlpt, exp)` in `try ... except sqlite3.ProgrammingError:` to exit cleanly when the DB closes mid-flight.

- [x] **Step 1: Write failing tests in `tests/test_high_difficulty_features.py` and `tests/test_auto_refine_pipeline.py`**
- [x] **Step 2: Run tests to verify they fail**
- [x] **Step 3: Implement `_remove_card_widget`, `_update_counts_and_due`, and `_worker` DB guards in `review/view.py`**
- [x] **Step 4: Run tests to verify they pass**

---

### Task 2: Unify Overlay `_widget_shown` Checks, Narrow `main.py` `_call_analysis` `TypeError` Catch, and Polish Docs/Test Names

**Files:**
- Modify: `ui/overlay.py:1065`, `ui/overlay.py:1179`, `ui/overlay.py:1690`
- Modify: `main.py:463-469`
- Modify: `README.md:11`
- Modify: `tests/test_high_difficulty_features.py:250`
- Modify: `tests/test_low_difficulty_features.py`

**Interfaces:**
- Produces:
  - `Overlay.update_prefetched_explanations` and `Overlay._on_auto_refine_done`: check `self._widget_shown(self._panel)` instead of `self._panel.isVisible()`.
  - `Overlay.keyPressEvent`: on `Key_W`, checks `if self._widget_shown(self._watch_btn): self.toggle_auto_watch()`.
  - `_analyze_capture._call_analysis` in `main.py`: on `except TypeError as exc:`, re-raises `exc` unless `"bypass_cache" in str(exc) or "unexpected keyword" in str(exc)`.

- [x] **Step 1: Write failing tests in `tests/test_low_difficulty_features.py`**
- [x] **Step 2: Run tests to verify they fail**
- [x] **Step 3: Implement changes in `ui/overlay.py`, `main.py`, `README.md`, and `tests/test_high_difficulty_features.py`**
- [x] **Step 4: Run tests to verify they pass**

---

### Task 3: Complete Stub-Qt Compatibility for All Test Modules

**Files:**
- Modify: `tests/test_ui_fixes.py:33-200`, `tests/test_ui_fixes.py:300-515`, `tests/test_ui_fixes.py:915-925`
- Modify: `tests/test_capture_ux_and_single_instance.py:9-16`
- Modify: `tests/test_korean_only_output.py:13-19`
- Modify: `tests/test_overlay_layout.py:7-11`
- Modify: `tests/test_low_difficulty_features.py:420-445`

**Interfaces:**
- Produces in `tests/test_ui_fixes.py`:
  - `_SignalInstance.disconnect(self, slot=None) -> None`
  - `QPoint.__eq__`, `QPoint.__repr__`, `QSize.__eq__`, `QSize.__repr__`
  - `QRect.__init__` 1-arg copy constructor (`isinstance(args[0], QRect)`)
  - `QWidget.x()`, `QWidget.y()`, `QWidget.size()`, `QWidget.font()`, `QWidget.windowTitle()` / `setWindowTitle()`
  - `qt_gui.QPixmap` stub class (`width()`, `height()`, `toImage()`)

- [x] **Step 1: Run stub-Qt test command to observe failures**
- [x] **Step 2: Implement stub-Qt methods in `tests/test_ui_fixes.py`, add `_install_qt_stubs_if_needed()` to the 3 test files, and synchronize `test_overlay_keyboard_shortcuts_s_and_t_work_without_window_shown` with a `threading.Event` gate**
- [x] **Step 3: Run both Real-PySide6 and Stub-Qt test suites to verify 100% pass**
