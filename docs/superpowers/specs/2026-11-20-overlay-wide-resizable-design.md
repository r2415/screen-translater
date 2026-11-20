# 번역 오버레이 와이드 1단 UI & 자유 크기 조절 설계

**Date:** 2026-11-20  
**Status:** Approved  
**Target:** `ui/overlay.py`, `tests/test_overlay_layout.py`, `tests/test_ui_fixes.py`

---

## 1. Intent and the Why

### 배경
현재 번역 오버레이(`Overlay`)는 캡처 후 결과 표시 시 가로 폭이 너무 좁게 열리고 세로로 길어져 화면 밖으로 벗어나는 문제가 있다.

원인 분석 결과:
1. `show_loading()`이 오버레이를 최소 폭(500px)으로 먼저 표시한 뒤, `show_result()`가 새 단어 칩을 추가하면 Qt에서 숨겨진 자식 위젯의 `sizeHint`가 `(0, 0)`으로 측정되어 `_chip_flow.naturalWidth()`가 실제보다 훨씬 작게 계산된다. 그 결과 `setFixedWidth(500)`이 호출되어 가로가 항상 500px로 잠긴다.
2. 폭 계산이 칩 너비만 보고 원문, 한국어 번역, 캡처 영역 폭을 반영하지 않으며, 스트리밍 중 번역이 길어질 때도 폭을 재계산하지 않는다.
3. 창 최대 높이나 내부 스크롤 제한이 없어 긴 문장·다수 칩·상세 패널이 겹치면 화면 하단으로 잘린다.
4. 프레임리스 창 크기 조절 수단이 없고, `setFixedWidth()`로 폭이 고정되어 사용자가 직접 크기를 조절할 수 없다.

### 목표
- 미연시 대사 캡처 시 **원문·번역·표현(단어) 버튼·상세 풀이까지 전부 펼쳐도 화면 폭에 꽉 차거나 살짝 좁게 한눈에 예쁘게** 표시한다.
- 사용자가 원할 때 **창 테두리 및 우하단 모서리 핸들 드래그로 크기를 자유롭게 조절**할 수 있게 하고, 폭을 바꾸면 단어 칩과 줄바꿈 텍스트가 즉시 재정렬되게 한다.
- 예외적으로 내용이 길더라도 창이 **화면 밖으로 절대 벗어나지 않도록** 최대 높이와 내부 스크롤 영역을 둔다.

### Non-Goals & Anti-Goals
- **Non-Goals (후속 단계에서 개별 진행)**:
  - 번역/사전 영어 혼입 제거 (2단계)
  - 사전 DB 오탐, 영속 캐시 연동, 후리가나 누락, 자동 감시 자가 캡처 수정 (3단계)
  - 단어장 창 개선 (4단계)
- **Anti-Goals**:
  - 500px 고정 폭 잠금 회귀
  - 상세 패널 확장 시 `＋ 단어장 추가` 버튼이 화면 아래로 잘려 클릭할 수 없는 상태
  - 기존 단축키(`1~9`, `←/→`, `S/Enter`, `T`, `F`, `R`, `W`, `[/]`, `Esc`), 창 이동 드래그, 칩 Shift+클릭/드래그 구절 병합, 기존 스텁 테스트 호환성 파괴

---

## 2. Approaches Considered

### 방식 A: 와이드 1단 배치 + 자유 크기 조절 + 안전 스크롤 *(Selected)*
- 상단 헤더(일본어 원문 + 닫기 `✕`, 한국어 번역, 툴바)는 고정하고, 하단 본문(단어 칩 FlowLayout + 상세 패널)은 투명 `QScrollArea` 안에 1단으로 배치한다.
- 자동 가로 폭을 화면의 `55% ~ 88%` 범위에서 내용에 맞게 넓게 잡고, 글자 크기와 칩 여백을 정돈해 한눈에 들어오도록 한다.
- **선택 이유**: 미연시 대사처럼 1~3문장 중심인 경우 위→아래 시선 흐름이 가장 자연스럽고, 단어를 클릭해도 위쪽 칩 배치가 흔들리지 않으며, 좁은 화면/예외적 장문에서는 내부 스크롤로 안전하게 보호된다.

### 방식 B: 상단 원문·번역 + 하단 좌/우 2단 분할 *(Rejected)*
- 단어 칩을 왼쪽, 상세 풀이를 오른쪽에 나란히 두는 방식.
- **미선택 이유**: 첫 단어 클릭 시 칩 영역 폭이 갑자기 줄며 줄바꿈이 흔들리거나 클릭 전 빈 영역이 남으며, 미연시 대사 길이에서는 과한 복잡도이다.

---

## 3. Detailed Design

### 3.1 자동 크기 계산 및 경계 상수 (`ui/overlay.py`)
- **가로 폭 자동 계산**:
  - `MIN_AUTO_WIDTH = 680`, `MAX_AUTO_WIDTH = 1480`
  - `MIN_AUTO_WIDTH_RATIO = 0.55`, `MAX_AUTO_WIDTH_RATIO = 0.88`
  - `SCREEN_MARGIN = 12` (화면 좌우 최소 여백; 양측 `24px`)
  - 칩 전체 한 줄 폭(`_chip_flow.naturalWidth()`), 원문 예상 폭, 번역 예상 폭, 캡처 영역 폭을 모두 반영하여 `[min_auto_w, max_auto_w]` 사이에서 결정한다.
  - `setFixedWidth()`를 제거하고 `setMinimumSize` / `setMaximumSize` + `resize()`로 전환한다.
  - 스트리밍(`show_partial_translation`) 중에도 사용자 지정 폭(`_user_width`)이 없으면 폭을 재계산해 확장한다.
- **세로 높이 및 화면 이탈 방지**:
  - `MAX_HEIGHT_RATIO = 0.85` (가용 화면 높이의 85% 상한, 최소 상한 floor `240px`)
  - 최소 창 크기 `MIN_WINDOW_WIDTH = 460`, `MIN_WINDOW_HEIGHT = 120` (작은 모니터에서는 화면 크기에 맞춰 안전 클램핑).
- **숨겨진 칩 크기 측정 버그 수정**:
  - `_FlowLayout._item_size_hint()`가 `item.sizeHint()`가 `(0, 0)`일 때 `item.widget().sizeHint()`를 참조해 숨겨진 상태에서도 실제 칩 크기를 계산한다.
  - `show_result()`에서 `addWidget(chip)` 직후 `chip.show()`를 호출한다.

### 3.2 와이드 화면 타이포그래피 & 칩 밀도 조정
- `#sentence`: `19px` (bold 600)
- `#transText`: `16px` (medium 500)
- `#surface`: `19px`, `#reading`: `12px`, 칩 내부 여백 `(9, 4, 9, 4)`, FlowLayout 간격 `(6, 6)`
- `#detailTitle`: `19px`, `#detailKanji`: `15px`, `#detailLlm`: `16px`
- Qt QSS 미지원 속성 `box-shadow` 제거 (`Unknown property box-shadow` 경고 제거)

### 3.3 스크롤 컨테이너 & 부수 UI 정리
- 상단 고정 헤더: 원문 라벨(`_text`) + 우상단 닫기 버튼(`_close_btn`, `"✕"`, 28×28, `Esc`와 동일 취소/닫기 동작), 한국어 번역 라벨(`_trans_label`), 툴바(`trow`).
- 하단 본문 스크롤(`_body_scroll: QScrollArea`): 프레임 없음, 투명 배경, 가로 스크롤바 항상 끔, 세로 스크롤바 필요 시만 슬림 스타일로 표시. 내부 `_body_widget`에 `_chip_host`와 `_panel` 배치.
- `show_loading()` 진입 시 `_watch_btn` 포함 모든 결과 버튼을 일관되게 숨기고 `_body_scroll`과 `_resize_grip`도 숨긴다.

### 3.4 프레임리스 자유 크기 조절 & 사용자 폭 기억
- 창 4면 테두리 및 4모서리(`RESIZE_MARGIN = 8`)와 우하단 코너 그립(`_resize_grip`, `"◢"`) 드래그로 가로·세로 크기 조절 지원.
- 카드 내부(테두리·그립 제외) 드래그는 기존처럼 창 위치 이동 유지.
- 사용자가 가로 크기를 직접 조절하면 세션 동안 `self._user_width`에 기억해 이후 캡처에서도 해당 폭을 유지한다.
- 코너 그립 더블클릭 또는 `reset_user_size()` 호출 시 `_user_width = None`으로 자동 폭 복원.

### 3.5 구현 단계 위임 사항
- QScrollBar 및 `_close_btn` / `_resize_grip` 세부 QSS 색상·여백
- 테두리 히트 테스트 및 호버 커서 `eventFilter` 구현 세부
- `tests/test_ui_fixes.py` Qt 스텁 보강 및 `tests/test_overlay_layout.py` 오프스크린 검증 테스트 작성
