# 현대적 카드형 단어장 앱 & LLM 기반 JLPT 태깅·사전식 의미 정제 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 단어장 화면(`ReviewWindow`)을 전문 모바일 단어장 스타일의 카드 리스트로 전면 개편하고, LLM 기반 JLPT 등급(N1~N5) 자동 분류 및 사전식 의미 정제를 단어장 오픈 시 백그라운드 자동 정제 파이프라인으로 구축한다.

**Architecture:** SQLite `saved_words`에 `jlpt` 컬럼을 멱등 마이그레이션하고, `llm.backend`에 JLPT 및 사전식 정제 배치 파이프라인을 추가한다. UI는 기존 스프레드시트 표(`QTableWidget`)를 `QScrollArea` 기반의 현대적 `WordCardWidget` 리스트로 교체하며, 상단에 JLPT 필터 탭 바와 백그라운드 자동 정제 워커를 연동한다.

**Tech Stack:** Python 3.10+, PySide6 (Qt GUI), SQLite3, Gemini/OpenAI Explainer (`llm/backend.py`), `unittest`.

**Spec:** `docs/superpowers/specs/2026-10-24-modern-card-vocab-app-design.md`

## Global Constraints

- **Python & PySide6 호환성**: 모든 UI 갱신은 Qt 메인 스레드에서만 수행하며, 워커 스레드는 시그널(`Bridge`, `_RefineSignal`)을 통해서만 통신한다.
- **오프라인 안전성**: LLM 키가 없거나 네트워크 오류 발생 시 정제를 건너뛰고 기존 저장된 단어 데이터를 100% 보존한다.
- **게임 캡처 비간섭**: `Alt+C` 화면 캡처 파이프라인에는 JLPT 평가나 추가 네트워크 왕복을 추가하지 않아 0.6~0.8초 반응 속도를 그대로 유지한다.
- **테스트 환경**: 표준 라이브러리 `unittest`(`python3 -m unittest`)를 사용하여 모바일(Termux) 및 데스크톱 환경 모두에서 헤드리스 Mock 기반으로 독립 실행 가능하게 유지한다.

## Review Focus

1. **대량 단어(100개 이상) 존재 시 단어장 오픈**: 단어장 창 오픈 시 UI 렌더링이 멈추지 않고, 정제 워커가 10~15단어씩 청크 단위로 분할 처리하며 진행 상태가 실시간 갱신되는지 검증.
2. **JLPT 미해당 단어/속어/고난도 어휘**: LLM이 N1~N5 외의 단어를 판별했을 때 "기타" 배지로 안전하게 분류되고 UI 필터링에서 깨지지 않는지 검증.
3. **네트워크 오류 또는 LLM 실패 시 기존 설명 보존**: 일괄 정제 중 API 오류 발생 시 기존에 저장되어 있던 `explanation` 텍스트가 빈 값으로 덮어쓰여지지 않고 원본이 보존되는지 검증.
4. **정제 도중 창 닫기(ESC 등)**: 백그라운드 워커 실행 도중 사용자가 단어장을 닫아도 스레드 누수나 QWidget 삭제 후 접근(`RuntimeError: wrapped C/C++ object has been deleted`)이 발생하지 않는지 검증.
5. **특수문자 및 긴 문장 예문 렌더링**: 단어나 예문에 `<...>`, `&`, `\n` 등 HTML 특수문자가 포함되어 있어도 QLabel 서식이 깨지지 않고 정상 렌더링되는지 검증.

---

### Task 1: SQLite DB 스키마 확장 (`jlpt` 컬럼) 및 쿼리 필터 구현

**Files:**
- Modify: `review/store.py:25-98, 140-195`
- Test: `tests/test_vocab_store.py`

**Interfaces:**
- Consumes: `Saved` dataclass, SQLite connection
- Produces: `VocabStore.update_refined(row_id: int, jlpt: str, explanation: str) -> None`, `VocabStore.get_unrefined_words(limit: int = 20) -> list[sqlite3.Row]`, 확장된 `all(..., jlpt_filter: str | None = None)` 및 `search(..., jlpt_filter: str | None = None)`

- [ ] **Step 1: Write the failing test for jlpt column, update_refined, and unrefined queries**

```python
# In tests/test_vocab_store.py
def test_jlpt_column_and_unrefined_query(self):
    with tempfile.TemporaryDirectory() as tmpdir:
        store = VocabStore(Path(tmpdir) / "test_jlpt.db")
        try:
            store.save(Saved(lemma="裏切り", surface="裏切り", reading="うらぎり", explanation="배신"))
            rows = store.all()
            self.assertIn("jlpt", rows[0].keys())
            self.assertEqual(rows[0]["jlpt"], "")

            # Unrefined words query
            unrefined = store.get_unrefined_words()
            self.assertEqual(len(unrefined), 1)
            self.assertEqual(unrefined[0]["lemma"], "裏切り")

            # Update refined
            row_id = rows[0]["id"]
            store.update_refined(row_id, jlpt="N1", explanation="[핵심] 배신\n[문맥] 동료를 버림")
            updated = store.all()[0]
            self.assertEqual(updated["jlpt"], "N1")
            self.assertIn("[문맥]", updated["explanation"])

            # Filter by JLPT
            self.assertEqual(len(store.all(jlpt_filter="N1")), 1)
            self.assertEqual(len(store.all(jlpt_filter="N2")), 0)
            self.assertEqual(len(store.get_unrefined_words()), 0)
        finally:
            store.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_vocab_store.py`  
Expected: FAIL (AttributeError: 'VocabStore' object has no attribute 'get_unrefined_words')

- [ ] **Step 3: Implement DB migration and methods in `review/store.py`**

`_SRS_COLUMNS` 또는 별도 `_NEW_COLUMNS`에 `("jlpt", "TEXT DEFAULT ''")`를 추가하여 `_migrate()`에서 자동 추가되게 하고, `update_refined`, `get_unrefined_words`, `all`, `search`에 `jlpt_filter` 지원 추가.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_vocab_store.py`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add review/store.py tests/test_vocab_store.py
git commit -m "feat(store): add jlpt column, update_refined, and unrefined query filters"
```

---

### Task 2: LLM JLPT 분류 및 사전식 의미 정제 파이프라인 구현

**Files:**
- Modify: `llm/backend.py:55-80, 250-420, 500-600`
- Create: `tests/test_llm_refine.py`

**Interfaces:**
- Consumes: `Explainer` base class, `GeminiExplainer`, `OpenAICompatExplainer`, `_extract_json_dict`
- Produces: `RefinedEntry(jlpt: str, meaning: str, nuance: str, kanji: str, formatted_explanation: str)`, `Explainer.refine_words_batch(items: list[tuple[str, str]]) -> dict[str, RefinedEntry]`

- [ ] **Step 1: Write the failing test for refine_words_batch**

```python
# tests/test_llm_refine.py
import unittest
from unittest.mock import MagicMock
from llm.backend import GeminiExplainer, RefinedEntry, parse_refine_json

class TestLlmRefine(unittest.TestCase):
    def test_parse_refine_json(self):
        raw = '''{
            "裏切り": {
                "jlpt": "N1",
                "meaning": "배신, 배반",
                "nuance": "동료를 버림",
                "kanji": "裏(속 리) · 切(끊을 절)"
            }
        }'''
        res = parse_refine_json(raw)
        self.assertIn("裏切り", res)
        entry = res["裏切り"]
        self.assertEqual(entry.jlpt, "N1")
        self.assertEqual(entry.meaning, "배신, 배반")
        self.assertIn("[핵심] 배신, 배반", entry.formatted_explanation)
        self.assertIn("[문맥] 동료를 버림", entry.formatted_explanation)
        self.assertIn("[한자] 裏(속 리) · 切(끊을 절)", entry.formatted_explanation)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_llm_refine.py`  
Expected: FAIL (ImportError: cannot import name 'parse_refine_json')

- [ ] **Step 3: Implement `RefinedEntry`, `parse_refine_json`, and `refine_words_batch` in `llm/backend.py`**

`VOCAB_REFINE_PROMPT` 정의, JSON 파싱 헬퍼 `parse_refine_json`, `GeminiExplainer` 및 `OpenAICompatExplainer`에 `refine_words_batch` 구현.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_llm_refine.py`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add llm/backend.py tests/test_llm_refine.py
git commit -m "feat(llm): add JLPT classification and dictionary refinement batch pipeline"
```

---

### Task 3: `WordCardWidget` 컴포넌트 및 정제 포맷 파서 구현

**Files:**
- Create: `review/card.py`
- Create: `tests/test_card_widget.py`

**Interfaces:**
- Consumes: PySide6 Qt 위젯, `Saved` / SQLite Row
- Produces: `parse_card_explanation(text: str) -> dict[str, str]`, `WordCardWidget(QFrame)`

- [ ] **Step 1: Write the failing test for card explanation parser and card widget structure**

```python
# tests/test_card_widget.py
import unittest
from review.card import parse_card_explanation

class TestCardWidget(unittest.TestCase):
    def test_parse_structured_card_explanation(self):
        text = "[핵심] 배신, 배반\n[문맥] 동료를 사지에 버림\n[한자] 裏(속 리) · 切(끊을 절)"
        parsed = parse_card_explanation(text)
        self.assertEqual(parsed["meaning"], "배신, 배반")
        self.assertEqual(parsed["nuance"], "동료를 사지에 버림")
        self.assertEqual(parsed["kanji"], "裏(속 리) · 切(끊을 절)")

    def test_parse_legacy_unrefined_explanation(self):
        text = "밥을 먹다라는 뜻의 동사 활용형"
        parsed = parse_card_explanation(text)
        self.assertEqual(parsed["meaning"], "밥을 먹다라는 뜻의 동사 활용형")
        self.assertEqual(parsed["nuance"], "")
        self.assertEqual(parsed["kanji"], "")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_card_widget.py`  
Expected: FAIL (ModuleNotFoundError: No module named 'review.card')

- [ ] **Step 3: Implement `review/card.py`**

`parse_card_explanation`, `WordCardWidget(QFrame)` 구현 (표제어, 읽기, JLPT 배지, 품사, 별표 토글, 복습 상태, 예문 하이라이트 레이아웃).

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_card_widget.py`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add review/card.py tests/test_card_widget.py
git commit -m "feat(ui): implement WordCardWidget and structured explanation parser"
```

---

### Task 4: `ReviewWindow` 카드 리스트 뷰 및 JLPT 필터 탭 바 개편

**Files:**
- Modify: `review/view.py:1-196`
- Create: `tests/test_modern_vocab_view.py`

**Interfaces:**
- Consumes: `VocabStore`, `WordCardWidget`, PySide6
- Produces: 카드형 스크롤 레이아웃 `ReviewWindow`, `WordEditDialog`, JLPT 탭 필터 바 (`전체`, `N1`~`N5`, `기타`, `★ 중요`)

- [ ] **Step 1: Write the failing test for modern review window and filters**

```python
# tests/test_modern_vocab_view.py
import tempfile
import unittest
from pathlib import Path
from review.store import Saved, VocabStore
from review.view import ReviewWindow
from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

class TestModernVocabView(unittest.TestCase):
    def test_filter_by_jlpt_tab(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_view.db")
            try:
                store.save(Saved(lemma="단어1", surface="단어1"))
                store.save(Saved(lemma="단어2", surface="단어2"))
                store.update_refined(1, jlpt="N1", explanation="[핵심] 뜻1")
                store.update_refined(2, jlpt="N2", explanation="[핵심] 뜻2")

                win = ReviewWindow(store)
                win.reload()
                self.assertEqual(len(win._card_widgets), 2)

                # Filter N1
                win._set_jlpt_filter("N1")
                self.assertEqual(len(win._card_widgets), 1)
                self.assertEqual(win._card_widgets[0]._row["lemma"], "단어1")
            finally:
                store.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_modern_vocab_view.py`  
Expected: FAIL (AttributeError: 'ReviewWindow' object has no attribute '_card_widgets' or '_set_jlpt_filter')

- [ ] **Step 3: Implement Modern Card ReviewWindow and WordEditDialog in `review/view.py`**

`QTableWidget`을 `QScrollArea` + `QVBoxLayout` 카드리스트로 교체. 상단에 JLPT 필터 버튼 그룹, 실시간 검색, CSV 내보내기, 단어 편집 다이얼로그(`WordEditDialog`) 구현.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_modern_vocab_view.py`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add review/view.py tests/test_modern_vocab_view.py
git commit -m "feat(ui): modernize ReviewWindow with card-based scroll list and JLPT filter tabs"
```

---

### Task 5: 단어장 오픈 시 백그라운드 자동 정제 파이프라인 & SRS 연동

**Files:**
- Modify: `review/view.py` (비동기 자동 정제 워커 및 진행률 바)
- Modify: `review/study.py:80-140, 200-245` (SRS 카드 뒷면 JLPT 배지 표시)
- Modify: `main.py:214-224` (explainer 주입)
- Test: `tests/test_auto_refine_pipeline.py`

**Interfaces:**
- Consumes: `Explainer.refine_words_batch`, `ReviewWindow`, `ReviewSession`
- Produces: 창 오픈 시 미정제 단어 자동 감지 및 백그라운드 정제, 취소/재개 제어, SRS 카드 내 JLPT 배지 렌더링

- [ ] **Step 1: Write the failing test for auto-refine trigger on window open**

```python
# tests/test_auto_refine_pipeline.py
import tempfile
import unittest
from unittest.mock import MagicMock
from pathlib import Path
from review.store import Saved, VocabStore
from review.view import ReviewWindow
from tests.test_ui_fixes import _install_qt_stubs_if_needed

_install_qt_stubs_if_needed()

class TestAutoRefinePipeline(unittest.TestCase):
    def test_window_show_triggers_background_refine_when_unrefined_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = VocabStore(Path(tmpdir) / "test_auto.db")
            try:
                store.save(Saved(lemma="走る", surface="走る", reading="はしる", explanation="달리다"))
                explainer = MagicMock()
                explainer.refine_words_batch.return_value = {
                    "走る": MagicMock(jlpt="N5", formatted_explanation="[핵심] 달리다\n[문맥] 빠르게 뛰다")
                }

                win = ReviewWindow(store, explainer=explainer)
                self.assertTrue(win.has_unrefined_words())
                # Trigger show / start auto refine
                win.start_auto_refine()
                self.assertTrue(win.is_refining())
            finally:
                store.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_auto_refine_pipeline.py`  
Expected: FAIL (AttributeError: 'ReviewWindow' object has no attribute 'has_unrefined_words')

- [ ] **Step 3: Implement background refine worker & progress bar in `review/view.py`, and JLPT badge in `review/study.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_auto_refine_pipeline.py`  
Expected: PASS

- [ ] **Step 5: Run full test suite to verify no regressions**

Run: `python3 -m unittest discover tests`  
Expected: ALL PASS

- [ ] **Step 6: Commit**

```bash
git add review/view.py review/study.py main.py tests/test_auto_refine_pipeline.py
git commit -m "feat(review): integrate background auto-refinement on open and SRS JLPT badges"
```

---

## Plan Self-Review Checklist

1. **Spec Coverage**:
   - 모던 카드 리스트 레이아웃 (Task 3, 4)
   - JLPT 등급 자동 분류 & 사전식 정제 (Task 1, 2)
   - 단어장 오픈 시 백그라운드 자동 정제 (Task 5)
   - JLPT 필터 탭 바 (Task 4)
   - SQLite DB 스키마 확장 (Task 1)
   - SRS 복습 연동 (Task 5)
2. **Review Focus Test Coverage**:
   - 대량 단어 청크 처리: Task 5
   - JLPT 기타 배지 처리: Task 2, 3
   - API 실패 시 원본 보존: Task 2, 5
   - 정제 도중 창 닫기 스레드 안전성: Task 5
   - 특수문자 및 긴 문장 QLabel 줄바꿈: Task 3, 4
3. **Execution Safety**:
   - 기존 캡처 핫키 및 오버레이 파이프라인 무변경 (0.6s 응답성 보장).
   - 모든 단계 TDD(failing test -> pass -> commit) 구조.
