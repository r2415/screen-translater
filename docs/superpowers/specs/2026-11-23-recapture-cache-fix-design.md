# 재캡처 캐시 오작동 수정 및 새 영역 캡처 버튼 분리 설계

**Date:** 2026-11-23  
**Status:** Approved  
**Target:** `llm/backend.py`, `main.py`, `ui/overlay.py`, `tests/test_high_difficulty_features.py`, `tests/test_low_difficulty_features.py`, `tests/test_image_cache.py`, `tests/test_capture_ux_and_single_instance.py`, `tests/test_ui_fixes.py`

## 1. 목적 및 배경 (Intent & Why)
- **문제**: 고정된 대사창에서 대사가 다음 줄로 바뀌었을 때 `🔄 재캡처 (R)`(또는 `Alt+R`)를 눌러도 새 대사가 번역되지 않고 이전 번역이 그대로 다시 표시됨. 또한 오버레이에서 마우스로 새 영역을 다시 드래그 캡처할 수 있는 버튼이 없어 재캡처 버튼을 영역 재선택으로 오인하기 쉬움.
- **원인**:
  1. `llm/backend.py`의 `_lookup_cached_scene` 및 `PersistentLLMCache.get_scene`이 9×8 픽셀 `dHash` 해밍 거리(`<= 4`)로 캐시 히트를 판정해, 배경·테두리가 같은 대사창의 새 대사를 이전 이미지로 오판함.
  2. 사용자가 명시적으로 재캡처를 요청했을 때도 캐시 우회(`bypass_cache`) 없이 기존 캐시를 그대로 반환함.
  3. 캡처 직전 오버레이를 숨길 때(`_hide_overlay_for_capture`) Windows DWM 합성 대기 없이 즉시 화면을 캡처해 잔상이 찍힐 수 있음.

## 2. 목표 / 비목표 / 금지사항 (Goals, Non-Goals, Anti-Goals)
- **Goals**:
  - `🔄 재캡처 (R / Alt+R)` 시 캐시를 강제 우회(`bypass_cache=True`)하여 직전 영역을 무조건 새로 캡처·번역하고 캐시를 최신 결과로 갱신.
  - 일반 캡처에서도 이미지 캐시는 **정확히 동일한 이미지(MD5 해시 일치)**일 때만 히트하도록 변경하고, 9×8 `dHash` 퍼지 캐시 히트를 제거.
  - 오버레이 툴바에 **`✂ 새 영역 (C)`** 버튼(단축키 `C`)을 추가해 마우스 클릭이나 `C` 키로도 드래그 영역 캡처(`do_capture`)를 즉시 실행.
  - 캡처 전 오버레이가 화면에서 완전히 사라지도록 DWM 프레임 대기 보강.
- **Non-Goals**:
  - `👁 자동 감시 (W)`의 주기 폴링 알고리즘 자체 변경 (`poll_watch_region`의 `compute_dhash` 변화 감지는 그대로 유지).
- **Anti-Goals**:
  - 기존 단축키(`1~9`, `←/→`, `S/Enter`, `T`, `F`, `R`, `W`, `[/]`, `Esc`)나 히스토리 탐색 동작 깨뜨리기.

## 3. 제약 사항 (Constraints)
- 오프스크린/스텁 기반 단위 테스트에서 캡처 대기 지연으로 테스트가 느려지지 않도록 오프스크린(`QT_QPA_PLATFORM == "offscreen"`)에서는 대기를 생략하고 안전하게 동작해야 함.
- `GeminiExplainer`, `OpenAICompatExplainer`, `GeminiFallbackExplainer` 모두 동일한 `bypass_cache` 인터페이스를 지원해야 함.

## 4. 검토한 접근안 (Approaches)
- **접근안 A (선택됨)**: 재캡처 시 `bypass_cache=True` 강제 우회 + 이미지 캐시 조회에서 dHash 퍼지 매칭 제거(정확한 MD5 해시만 허용) + 오버레이 `✂ 새 영역 (C)` 버튼 추가 + 캡처 전 DWM 숨김 대기.
  - *선택 이유*: 재캡처와 일반 캡처 모두에서 같은 대사창의 다른 문장이 이전 번역으로 덮이는 버그를 근본적으로 해결함.
- **접근안 B (기각)**: 재캡처만 캐시를 우회하고 일반 캡처는 dHash 임계값만 축소(`4 → 1`).
  - *기각 이유*: 9×8 해상도에서는 글자 몇 개가 바뀌어도 해시 거리가 0~1이 나와 일반 캡처 시 오판 가능성이 남음.
- **접근안 C (기각)**: 이미지 캐시 완전 제거.
  - *기각 이유*: 완전히 동일한 정지 이미지를 중복 요청할 때의 캐시 이점까지 불필요하게 사라짐.

## 5. 상세 설계 (Detailed Design)
1. **LLM 백엔드 캐시 정책 (`llm/backend.py`)**
   - `Explainer.analyze_image(image, *, bypass_cache: bool = False)`, `Explainer.analyze_image_stream(image, on_partial=None, *, bypass_cache: bool = False)`, `Explainer.analyze_text(sentence, *, bypass_cache: bool = False)`에 `bypass_cache: bool = False` 키워드 인자 추가 (`GeminiExplainer`, `OpenAICompatExplainer`, `GeminiFallbackExplainer` 모두 전달).
   - `bypass_cache=True`이면 `_lookup_cached_scene` / 텍스트 `scene:` 캐시 조회를 건너뛰고 LLM을 호출한 뒤 새 결과를 `_store_cached_scene` / 캐시에 덮어씀.
   - `_lookup_cached_scene` 및 `PersistentLLMCache.get_scene(img_hash)`에서 기본 캐시 조회는 **`img_hash`(MD5) 정확 일치만 허용**하도록 변경하여 대사 변경 시 퍼지 매칭 오작동을 차단.
   - 오버레이(`Overlay.show_result`)에서도 새 번역이 들어오면 `self._trans_cache[text] = translation`으로 최신 번역을 항상 갱신.
2. **캡처 코디네이터 및 DWM 숨김 타이밍 (`main.py`)**
   - `_analyze_capture(..., bypass_cache: bool = False)` 및 `CaptureCoordinator._start_analysis(image, rect, *, bypass_cache: bool = False)` 지원.
   - `do_recapture()`는 `_start_analysis(image, captured_rect, bypass_cache=True)`로 호출해 항상 새로 인식·번역.
   - `overlay.capture_requested` 시그널을 `coordinator.do_capture`에 연결.
   - `_hide_overlay_for_capture()`에서 오버레이가 실제로 보이는 상태(`isVisible()`)였다면 `hide()` + `QApplication.processEvents()` 후 짧은 대기(`HIDE_OVERLAY_SETTLE_SEC = 0.035`, `QT_QPA_PLATFORM == "offscreen"`이 아닐 때)를 수행해 캡처 영역에 오버레이 잔상이 남지 않게 함.
3. **오버레이 UI 및 단축키 (`ui/overlay.py`)**
   - `Overlay`에 `capture_requested = Signal()` 시그널과 `self._new_capture_btn = QPushButton("✂ 새 영역 (C)")` 버튼 추가.
   - 툴바 우측(`◀`, `▶`, `✂ 새 영역 (C)`, `🔄 재캡처 (R)`)에 배치하고 결과 표시 시 함께 노출(`show_loading` 시 숨김).
   - 오버레이 포커스 상태에서 `C` 키 입력 시 `_on_new_capture_clicked()` 호출 → `capture_requested.emit()`.
4. **구현 시 빌더 위임 사항**
   - 기존 테스트 중 dHash 퍼지 캐시 히트를 전제로 한 테스트(`test_explainer_dhash_near_duplicate_hit_and_persistent_sqlite_cache`)를 정확한 이미지 해시 히트 + 다른 이미지 캐시 미스 + `bypass_cache=True` 강제 재분석 검증으로 업데이트.
