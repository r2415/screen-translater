# Code Review Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 코드 검수에서 발견된 백그라운드 정제 스레드와 SQLite 종료 간 레이스 컨디션, 활용형 `surface` 유실로 인한 예문 하이라이트·빈칸 채우기(Cloze) 마스킹 불능 버그, OpenAI 스트리밍 부분 번역의 영문 병기 필터 누락, 오버레이 캐시 키 불일치 및 실제 `PySide6` 환경의 단위 테스트 7건 실패를 모두 수정한다.

**Architecture:**
1. `ReviewWindow`의 비동기 정제 완료 핸들러(`_on_refine_finished`)와 `closeEvent`에 스레드 종료 대기 및 닫힌 DB(`sqlite3.ProgrammingError`) 방어 로직을 추가하고, 실제 `PySide6`의 `QueuedConnection`·위젯 가시성(`isHidden`)·검색 디바운스·스크롤바 범위 동작과 테스트를 일치시킨다.
2. `Overlay`에서 단어 저장 시 `Saved.lemma`는 사전 기본형(`base_word`), `Saved.surface`는 원문 표면형(`orig_surf or base_word`)을 보존하도록 복원하고, 예문 하이라이트(`_highlight_context`)와 Cloze 마스킹(`mask_cloze_context`)에 어간(한자 prefix) 폴백 매칭을 추가해 기본형 표제어 표시와 문맥 마스킹이 동시에 작동하게 한다.
3. `OpenAICompatExplainer.analyze_image_stream`의 `on_partial` 콜백에 `strip_english_glosses`를 적용하고, 이미지 캐시에서 사용하지 않는 `dHash` 계산·상태를 제거하며 `.env.example` 및 `README.md` 문서를 최신 기능과 동기화한다.

**Tech Stack:** Python 3.11 (`.venv\Scripts\python.exe`), PySide6, SQLite3, Pillow, unittest.

**Spec:** `docs/superpowers/specs/2026-11-23-deferred-batch-refine-and-lemma-ui-design.md`, `docs/superpowers/specs/2026-11-23-recapture-cache-fix-design.md`, `docs/superpowers/specs/2026-11-23-vocab-refine-model-separation-design.md`

## Global Constraints

- Test runner command: `.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v`
- 모든 테스트는 실제 `PySide6`(`QT_QPA_PLATFORM=offscreen`) 환경과 스텁 Qt 환경 양쪽에서 100% 통과해야 한다.
- 번역 오버레이 칩·상세 패널, 단어장 카드(`WordCardWidget`), 수정 창(`WordEditDialog`), 복습 창(`ReviewSession`), Anki 내보내기의 표제어는 모두 **사전 기본형(`lemma`)**을 표시해야 한다.
- `compute_dhash`와 `hamming_distance` 함수는 `main.py`의 `CaptureCoordinator.poll_watch_region`에서 사용하므로 삭제하지 않고 유지한다.

## Review Focus

1. **정제 작업 중 단어장 창 또는 `VocabStore`가 즉시 닫히는 경우**: 뒤늦게 메인 스레드 이벤트 루프(`QueuedConnection`)에 도착한 `_on_refine_finished`가 닫힌 SQLite 커넥션을 조회하더라도 `sqlite3.ProgrammingError`가 밖으로 전파되지 않아야 한다.
2. **활용형 동사/형용사(예: `surface="裏切った"`, `lemma="裏切る"`)를 저장한 뒤 단어장 카드 및 Cloze 복습을 여는 경우**: 표제어는 기본형(`裏切る`)으로 표시되면서도, 카드 하단 예문(`"仲間を裏切った。"`)의 하이라이트와 Cloze 모드의 `[ ___ ]` 빈칸 마스킹이 정상 작동해야 한다.
3. **재캡처(`bypass_cache=True`)로 동일 문장·단어에 새로운 1줄 요약 뜻(`meaning`)이 들어온 경우**: 이전에 캐시된 `_llm_cache[m_key]`가 남아 새 요약 뜻을 가리지 않도록 무효화되어야 한다.
4. **OpenAI 호환 스트리밍(`OpenAICompatExplainer.analyze_image_stream`) 중 영문 괄호 주석이 포함된 청크 수신**: `on_partial` 콜백에 전달되는 부분 번역문에서도 `(betrayal)` 같은 영문 주석이 즉시 제거되어야 한다.
5. **오프스크린(`show()` 미호출) 상태에서의 키보드 단축키 및 자식 위젯 가시성**: `Overlay.keyPressEvent`의 `S`/`Enter`/`T` 단축키가 `_widget_shown()`(`not w.isHidden()`)으로 판별하여 오프스크린 테스트에서도 동일하게 동작해야 한다.

---

### Task 0: Save Implementation Plan Document

**Files:**
- Create: `docs/superpowers/plans/2026-11-23-code-review-fixes.md`

- [x] **Step 1: Write `docs/superpowers/plans/2026-11-23-code-review-fixes.md`** with this implementation plan.

---

### Task 1: Fix Background Refine Race Condition on DB Close & Stabilize Real-PySide6 Widget Tests

**Files:**
- Modify: `review/view.py:723-758`
- Modify: `tests/test_auto_refine_pipeline.py:1-125`, `tests/test_auto_refine_pipeline.py:221-245`
- Modify: `tests/test_high_difficulty_features.py:335-375`
- Modify: `tests/test_modern_vocab_view.py:43-72`

**Interfaces:**
- Produces in `review/view.py`:
  - `ReviewWindow._on_refine_finished(self, _count: int) -> None`: resets `self._is_refining = False` and UI controls first; wraps `self.reload()` in `try ... except sqlite3.ProgrammingError: return`; before `scroll_bar.setValue(scroll_pos)`, ensures `if hasattr(scroll_bar, "maximum") and hasattr(scroll_bar, "setMaximum") and scroll_bar.maximum() < scroll_pos: scroll_bar.setMaximum(scroll_pos)`.
  - `ReviewWindow.closeEvent(self, e) -> None`: sets `self._cancel_refine = True` and joins `self._refine_thread` with `timeout=0.5` if alive.

- [x] **Step 1: Write the failing test in `tests/test_auto_refine_pipeline.py` and update real-PySide6 assertions**
- [x] **Step 2: Run tests to verify `test_on_refine_finished_after_store_closed_does_not_raise` and scroll test fail**
- [x] **Step 3: Implement closed-DB guard, scroll range preservation, and thread join in `review/view.py`**
- [x] **Step 4: Run tests to verify they pass**

---

### Task 2: Preserve Conjugated `surface` for Context Highlighting & Cloze Masking and Unify Overlay Cache Keys

**Files:**
- Modify: `ui/overlay.py:690-706`, `ui/overlay.py:928-938`, `ui/overlay.py:1141-1214`, `ui/overlay.py:1700-1709`
- Modify: `review/card.py:83-100`
- Modify: `review/study.py:50-61`
- Modify: `review/store.py:490-505`, `review/store.py:566-580`
- Modify: `tests/test_low_difficulty_features.py:118-135`, `tests/test_low_difficulty_features.py:185-195`

**Interfaces:**
- Produces:
  - `Overlay._open_detail_for_morph(self, m)`: sets `self._current_saved = Saved(lemma=base_word, surface=orig_surf or base_word, reading=base_reading, pos=m.pos, gloss="", explanation=(detailed or brief), context=self._sentence, jlpt=getattr(m, "jlpt", "") or "")`.
  - `Overlay.show_result`: computes `base_word, _ = self._base_word_and_reading(m)` and uses `m_key = f"{base_word}|{text}"`; when `pre_meaning` is not detailed, updates `self._brief_cache[m_key] = pre_meaning` and removes any stale `self._llm_cache.pop(m_key, None)`.
  - `Overlay.keyPressEvent`: uses `self._widget_shown(self._add_btn)` and `self._widget_shown(self._trans_btn)`.
  - `mask_cloze_context(context: str, surface: str, lemma: str = "") -> str` in `review/study.py` and `_highlight_context(context: str, targets: list[str]) -> str` in `review/card.py`: after checking exact `surface` and `lemma`, also check kanji stem prefix (`lemma[:-1]` when `len(lemma) >= 2` and `has_kanji(lemma[0])`).
  - `VocabStore.export_anki_tsv` and `VocabStore.sync_ankiconnect` in `review/store.py`: format the card front headword using `lemma or surface` (base form).

- [x] **Step 1: Write failing tests in `tests/test_low_difficulty_features.py`**
- [x] **Step 2: Run test to verify it fails**
- [x] **Step 3: Implement `surface` preservation, stem fallback matching, and cache eviction in `ui/overlay.py`, `review/card.py`, `review/study.py`, and `review/store.py`**
- [x] **Step 4: Run tests to verify they pass**

---

### Task 3: Strip English Glosses in OpenAI Streaming Partial Callback & Clean Up Config / Docs

**Files:**
- Modify: `llm/backend.py:216`, `llm/backend.py:610-681`, `llm/backend.py:911-938`, `llm/backend.py:1049-1086`, `llm/backend.py:1135-1142`
- Modify: `.env.example:58-61`
- Modify: `README.md:51-77`
- Test: `tests/test_korean_only_output.py`

**Interfaces:**
- Produces:
  - `OpenAICompatExplainer.analyze_image_stream`: applies `trans = strip_english_glosses(trans) if trans else ""` before `on_partial(sent, trans)`.
  - `_CachedTextExplainer._lookup_cached_scene(self, image, img_hash: str) -> tuple[SceneAnalysis | None, int]`: returns `(cached, 0)` without computing `compute_dhash(image)` on every lookup, and removes unused `self._image_dhashes` / `self._dhash_lock` / `DHASH_MAX_DISTANCE`.

- [x] **Step 1: Write failing test in `tests/test_korean_only_output.py`**
- [x] **Step 2: Run test to verify it fails**
- [x] **Step 3: Implement OpenAI stream English gloss stripping, remove dead image dHash cache state, and update `.env.example` & `README.md`**
- [x] **Step 4: Run full test suite to verify 100% pass**
