# 속도 및 자원 최적화 & UI 현대화 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 비전 LLM 번역 파이프라인의 응답 속도를 0.6~0.8초대로 단축하고, 캡처 즉시 로딩 피드백, 1글자 조사 칩 필터링, 이미지 해시 캐시, 그리고 요미가나(루비) 기반 글래스모피즘 UI를 구현한다.

**Architecture:** 2단계 비동기 파이프라인을 채택한다. 드래그 캡처 즉시(0.1초) 오버레이 로딩 창을 표시하고, 1글자 조사를 제외한 경량 JSON으로 원문·번역·단어목록을 초고속 수신해 즉시 렌더링한 뒤, 문맥 단어 설명은 백그라운드 프리페치로 채운다. 중복 캡처는 이미지 해시 캐시로 네트워크 호출 없이 0초 처리한다.

**Tech Stack:** Python 3.10+, PySide6 (Qt GUI), Google GenAI SDK (`google.genai`), PIL/Pillow, `unittest`.

**Spec:** `docs/superpowers/specs/2026-10-19-speed-resource-optimization-design.md`

## Global Constraints

- **Python & PySide6 호환성**: 모든 UI 갱신은 Qt 메인 스레드에서만 수행하며, 워커 스레드는 시그널(`Bridge`, `_LlmSignal`)을 통해서만 통신한다.
- **오프라인 안전성**: LLM 키가 없거나 네트워크 오류 발생 시 기존 로컬 manga-ocr 및 fugashi + 사전 파이프라인으로 안전하게 폴백한다.
- **문맥 보존**: 단순 사전 뜻 대체가 아닌 문맥(`sentence`) 기반의 단어 뉘앙스/활용 설명을 백그라운드에서 유지한다.
- **테스트 환경**: 표준 라이브러리 `unittest`(`python3 -m unittest`)를 사용하여 모든 단위 테스트를 독립 실행 가능하게 유지한다.
- **모바일 리눅스(Termux) 제약**: X11 디스플레이 서버 부재, 전역 핫키 및 화면 캡처 권한 제한, 공유 저장소 권한 한계로 인해 모바일에서는 `qt_mock.py`를 활용한 헤드리스 테스트 및 비전/파서 로직 중심으로 검증한다.

## Review Focus

1. **빈 이미지 또는 텍스트 없는 화면**: 캡처 영역에 글자가 없을 때 로딩 오버레이가 멈추지 않고 안전하게 닫히는지 검증.
2. **API 실패/타임아웃 시 오버레이 처리**: 비전 원샷 호출 실패 시 로딩 상태가 풀리고 OCR 폴백으로 정상 전환되는지 검증.
3. **모든 단어가 조사인 문장**: 1글자 조사 필터링 후 단어 목록이 비어 있더라도 UI가 깨지지 않고 원문/번역이 정상 표시되는지 검증.
4. **프리페치 도중 단어 칩 광클릭**: 백그라운드 설명 도착 전에 단어를 클릭해도 스피너가 돌고 완료 시 안전하게 갱신되는지 검증.
5. **동일 이미지 연속 캡처**: 이미지 해시 캐시 히트 시 API 재요청 없이 0초 즉시 반환되는지 검증.

---

### Task 1: 프롬프트 경량화 및 1글자 조사 필터링 파서 구현

**Files:**
- Modify: `llm/backend.py:55-80, 180-218`
- Test: `tests/test_llm_parser.py`

**Interfaces:**
- Consumes: `Morpheme` dataclass from `morph/tokenizer.py`
- Produces: 경량화된 `ONE_SHOT_VISION_PROMPT`, 1글자 조사 필터링 및 `m` 필드 누락에도 안전한 `parse_scene_json(raw: str, fallback_sentence: str = "") -> SceneAnalysis`

- [ ] **Step 1: Write the failing test for particle exclusion and lightweight schema**

```python
# tests/test_llm_parser.py
import unittest
from llm.backend import parse_scene_json

class TestSceneJsonParser(unittest.TestCase):
    def test_excludes_single_char_particles_and_parses_without_m(self):
        raw_json = '''{
            "sentence": "君のことが好きだったんだ。",
            "translation": "너를 좋아했었어.",
            "words": [
                {"s": "君", "l": "君", "r": "きみ", "p": "名詞"},
                {"s": "の", "l": "の", "r": "の", "p": "助詞"},
                {"s": "こと", "l": "こと", "r": "こと", "p": "名詞"},
                {"s": "が", "l": "が", "r": "が", "p": "助詞"},
                {"s": "好きだった", "l": "好きだ", "r": "すきだった", "p": "形容動詞"}
            ]
        }'''
        scene = parse_scene_json(raw_json)
        self.assertEqual(scene.sentence, "君のことが好きだったんだ。")
        self.assertEqual(scene.translation, "너를 좋아했었어.")
        surfaces = [m.surface for m in scene.morphs]
        self.assertNotIn("の", surfaces)
        self.assertNotIn("が", surfaces)
        self.assertIn("君", surfaces)
        self.assertIn("好きだった", surfaces)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_llm_parser.py`
Expected: FAIL (1-char particles currently included)

- [ ] **Step 3: Update `ONE_SHOT_VISION_PROMPT` and `parse_scene_json` in `llm/backend.py`**

프롬프트에서 불필요한 단어 설명(`m`) 생성을 제거하고 1글자 조사 제외 지침을 명시. `parse_scene_json`에서 `p == "助詞"` 및 `len(surface) == 1`인 항목을 필터링하도록 수정.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_llm_parser.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add llm/backend.py tests/test_llm_parser.py
git commit -m "feat(llm): exclude single-character particles and lighten one-shot prompt"
```

---

### Task 2: 이미지 해시 인메모리 캐시 및 해상도 최적화

**Files:**
- Modify: `config.py:104-107`
- Modify: `llm/backend.py:113-140, 236-340`
- Test: `tests/test_image_cache.py`

**Interfaces:**
- Consumes: PIL Image, `SceneAnalysis`
- Produces: `_ImageHashCache` 및 `Explainer.analyze_image` 내 해시 캐시 조회/적재 로직

- [ ] **Step 1: Write the failing test for image caching**

```python
# tests/test_image_cache.py
import unittest
from PIL import Image
from unittest.mock import MagicMock
from llm.backend import GeminiExplainer, SceneAnalysis

class TestImageHashCache(unittest.TestCase):
    def test_identical_image_uses_cache(self):
        img = Image.new("RGB", (200, 50), color="white")
        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(return_value='{"sentence":"테스트","translation":"테스트","words":[]}')
        
        res1 = explainer.analyze_image(img)
        res2 = explainer.analyze_image(img)
        self.assertEqual(explainer._gen.call_count, 1)
        self.assertEqual(res1.sentence, res2.sentence)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_image_cache.py`
Expected: FAIL (`call_count` is 2)

- [ ] **Step 3: Implement MD5 image hash caching in `llm/backend.py` and tune defaults in `config.py`**

`encode_image_for_vision`에서 생성된 `img_bytes`의 MD5 해시를 키로 하는 LRU 캐시(`_image_cache = _LRUCache(64)`)를 `GeminiExplainer` 및 `OpenAICompatExplainer`에 구현. `config.py`의 `VISION_MAX_DIM`을 1080으로, `VISION_WEBP_QUALITY`를 80으로 조정.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_image_cache.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add config.py llm/backend.py tests/test_image_cache.py
git commit -m "feat(llm): add image hash LRU cache and optimize vision resolution"
```

---

### Task 3: 백그라운드 단어 문맥 설명 배치 프리페치 구현

**Files:**
- Modify: `llm/backend.py:220-338`
- Test: `tests/test_prefetch.py`

**Interfaces:**
- Consumes: `sentence: str`, `words: list[Morpheme]`
- Produces: `Explainer.prefetch_explanations(sentence: str, words: list[Morpheme]) -> dict[str, str]`

- [ ] **Step 1: Write the failing test for batch prefetch**

```python
# tests/test_prefetch.py
import unittest
from unittest.mock import MagicMock
from morph.tokenizer import Morpheme
from llm.backend import GeminiExplainer

class TestBatchPrefetch(unittest.TestCase):
    def test_prefetch_populates_text_cache(self):
        explainer = GeminiExplainer(api_key="fake-key")
        explainer._gen = MagicMock(return_value='{"君": "너 (친근한 호칭)", "好きだ": "좋아하다 (호감 표현)"}')
        words = [
            Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞"),
            Morpheme(surface="好きだった", lemma="好きだ", reading="すきだった", pos="形容動詞"),
        ]
        results = explainer.prefetch_explanations("君が好きだった", words)
        self.assertEqual(len(results), 2)
        # Verify text cache populated
        cached = explainer._text_cache.get("exp:君|君が好きだった")
        self.assertEqual(cached, "너 (친근한 호칭)")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_prefetch.py`
Expected: FAIL (`AttributeError: 'GeminiExplainer' object has no attribute 'prefetch_explanations'`)

- [ ] **Step 3: Implement `prefetch_explanations` with batch JSON prompt in `llm/backend.py`**

문장 내 단어 표제어 목록을 받아 1회 LLM 호출로 단어별 문맥 뜻(`{"단어": "설명"}`) JSON을 생성하고 `self._text_cache`에 일괄 적재하는 메서드 구현.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_prefetch.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add llm/backend.py tests/test_prefetch.py
git commit -m "feat(llm): add batch contextual explanation prefetch"
```

---

### Task 4: 캡처 즉시 로딩 오버레이(0.1s) 및 2단계 비동기 파이프라인 연동

**Files:**
- Modify: `ui/overlay.py:180-320`
- Modify: `main.py:66-74, 147-185`
- Test: `tests/test_progressive_flow.py`

**Interfaces:**
- Consumes: `Overlay`, `Bridge`, `Explainer.prefetch_explanations`
- Produces: `Overlay.show_loading(rect: QRect)` 및 캡처 즉시 표시 → 결과 수신 시 갱신 → 백그라운드 프리페치 연결

- [ ] **Step 1: Write the failing test for `show_loading` state**

```python
# tests/test_progressive_flow.py
import unittest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication
import sys

app = QApplication.instance() or QApplication(sys.argv)

from ui.overlay import Overlay

class TestOverlayLoading(unittest.TestCase):
    def test_show_loading_sets_loading_ui(self):
        overlay = Overlay()
        rect = QRect(100, 100, 400, 100)
        overlay.show_loading(rect)
        self.assertTrue(overlay.isVisible())
        self.assertTrue(overlay._is_loading)
        self.assertIn("번역 중", overlay._text.text())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_progressive_flow.py`
Expected: FAIL (`AttributeError: 'Overlay' object has no attribute 'show_loading'`)

- [ ] **Step 3: Implement `show_loading(rect)` in `ui/overlay.py` and decouple worker in `main.py`**

- `ui/overlay.py`: `show_loading(rect)` 추가. `_is_loading` 플래그 관리 및 펄스 로딩 라벨 표시. `show_result` 호출 시 로딩 해제.
- `main.py`: `do_capture`에서 영역 선택 직후 `overlay.show_loading(rect)`를 즉시 호출. `_analyze_capture`가 경량 결과를 반환하면 `bridge.result.emit`하고, 백그라운드 스레드로 `prefetch_explanations` 가동.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_progressive_flow.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add ui/overlay.py main.py tests/test_progressive_flow.py
git commit -m "feat(pipeline): implement immediate loading overlay and decoupled progressive prefetch"
```

---

### Task 5: 모던 글래스모피즘(Option A-v2) 스타일 및 본문 요미가나(루비) 렌더링

**Files:**
- Modify: `ui/overlay.py:35-56, 198-212, 330-450`
- Test: `tests/test_ruby_formatter.py`

**Interfaces:**
- Consumes: `sentence: str`, `morphs: list[Morpheme]`
- Produces: `format_ruby_text(sentence: str, morphs: list[Morpheme]) -> str`, `_STYLE` 갱신(글래스모피즘 다크블루), 단어 칩 클릭 시 로딩 스피너 UI

- [ ] **Step 1: Write the failing test for ruby text generation**

```python
# tests/test_ruby_formatter.py
import unittest
from morph.tokenizer import Morpheme
from ui.overlay import format_ruby_text

class TestRubyFormatter(unittest.TestCase):
    def test_adds_ruby_to_kanji_words(self):
        sentence = "君が好きだった。"
        morphs = [
            Morpheme(surface="君", lemma="君", reading="きみ", pos="名詞"),
            Morpheme(surface="が", lemma="が", reading="が", pos="助詞"),
            Morpheme(surface="好きだった", lemma="好きだ", reading="すきだった", pos="形容動詞"),
        ]
        html_out = format_ruby_text(sentence, morphs)
        self.assertIn("<ruby>君<rt>きみ</rt></ruby>", html_out)
        self.assertIn("<ruby>好きだった<rt>すきだった</rt></ruby>", html_out)
        self.assertIn("が", html_out)  # 조사에는 rt가 안 붙음
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_ruby_formatter.py`
Expected: FAIL (`ImportError: cannot import name 'format_ruby_text' from 'ui.overlay'`)

- [ ] **Step 3: Implement `format_ruby_text` and update stylesheet/spinner in `ui/overlay.py`**

- `format_ruby_text`: 한자가 포함된 어휘에만 `<ruby>{surf}<rt>{reading}</rt></ruby>`를 감싸고 HTML 반환.
- `_STYLE`: `Option A-v2` 스펙에 맞추어 `card` 배경을 `rgba(18, 22, 34, 240)`로 변경하고 네온 블루 테두리 및 칩 하이라이트 스타일 적용.
- 상세 패널: 백그라운드 설명 로딩 중 클릭 시 회전 스피너 아이콘/애니메이션과 "문맥 설명 생성 중…" 표시.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests/test_ruby_formatter.py`
Expected: PASS

- [ ] **Step 5: Run full test suite to verify overall regression**

Run: `python3 -m unittest discover -s tests`
Expected: ALL PASS

- [ ] **Step 6: Commit**

```bash
git add ui/overlay.py tests/test_ruby_formatter.py
git commit -m "feat(ui): apply modern glassmorphism styling, ruby furigana, and loading spinner"
```
