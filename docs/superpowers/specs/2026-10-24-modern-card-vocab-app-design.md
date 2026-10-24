# 현대적 카드형 단어장 앱 & LLM 기반 JLPT 태깅·사전식 의미 정제 설계

**Date:** 2026-10-24  
**Status:** Approved  
**Target:** `review/view.py`, `review/store.py`, `review/study.py`, `llm/backend.py`, `tests/`

---

## 1. Intent and the Why

### 배경
현재 단어장 창(`ReviewWindow`)은 전통적인 스프레드시트 표(`QTableWidget`) 구조로 되어 있어, 많은 정보를 한 번에 볼 수는 있으나 모바일/현대적 플래시카드 앱(Anki, Todai, Drops 등)에 비해 시각적 매력과 암기 몰입도가 떨어집니다.  
또한 실시간 캡처 시 저장된 단어 설명에는 LLM 특유의 Markdown 기호(`*`, `**`, `//`), 장황한 문장형 서술("이 문맥에서는 ~라는 뜻으로 쓰였으며..."), 또는 JMdict 영문 사전 뜻이 그대로 남아 있어 직관적이지 못합니다.

### 목표
1. **모던 카드 리스트 UI (옵션 A)**: 표 형태를 탈피하여, 단어·요미가나·JLPT 등급·품사·사전식 뜻·원문 예문이 정돈된 아름다운 카드형 스크롤 뷰를 제공합니다.
2. **LLM 기반 JLPT 자동 분류**: 각 단어가 JLPT 몇 급(`N1`~`N5`, 미해당시 `외`)에 속하는지 AI가 자동 판별하여 직관적인 컬러 배지로 표시합니다.
3. **사전식 의미 정제 (Batch AI Refine)**: 군더더기 기호를 삭제하고 `[핵심 뜻]` + `[문맥 뉘앙스]` + `[한자 훈음]`의 2~3줄 정갈한 사전식 포맷으로 일괄 다듬습니다.
4. **캡처 속도 보존**: 게임 중 화면 캡처(`Alt+C`) 시점에는 0.6~0.8초의 초고속 응답을 유지하고, 정제와 JLPT 분류는 **단어장을 열 때** 또는 **일괄 정제 버튼**을 누를 때 백그라운드에서 비동기로 수행합니다.

---

## 2. Goals & Non-Goals

### Goals
- **카드형 리스트 레이아웃**:
  - 개별 카드: 표제어(큰 폰트), 읽기(히라가나), JLPT 배지(`N1`~`N5`), 품사 태그, 별표(★), SRS 복습 주기 배지, 정제된 대표 뜻, 문맥 뉘앙스, 한자 풀이, 원문 예문(단어 하이라이트).
  - 인라인 관리: 카드 내 삭제(✕), 별표(★) 토글 즉시 반영.
  - 단어 편집: 카드 더블클릭 또는 편집(✎) 클릭 시 `WordEditDialog` 팝업을 통해 읽기·설명·예문 수정 및 저장.
- **JLPT 필터 바**:
  - 상단 툴바에 `전체 | N1 | N2 | N3 | N4 | N5 | 기타 | ★ 중요` 빠른 탭 필터 제공.
- **`[✨ AI 일괄 정제]` 동작**:
  - 아직 정제되지 않은 단어(`jlpt` 부재 또는 미정제)만 자동 선별하여 LLM 배치 요청.
  - 이미 정제된 단어는 보존하며, 필요시 강제 전체 재정제 가능.
  - 진행 상태(예: `15/42개 정제 중…`)를 비동기로 안내하고 취소 가능.
- **SRS 복습 연동**:
  - `ReviewSession` 카드 뒷면에도 동일한 JLPT 컬러 배지와 정제된 사전식 뜻 표기.
- **DB 스키마 하위 호환**:
  - SQLite `saved_words`에 `jlpt` 컬럼 추가(멱등 마이그레이션). 기존 데이터 100% 보존.
  - `explanation` 컬럼에 `[핵심] ...\n[문맥] ...\n[한자] ...` 표준 태그 포맷으로 저장하고 파서 헬퍼를 통해 분리 렌더링. 미정제 텍스트는 일반 설명으로 안전하게 표시.

### Non-Goals & Anti-Goals
- **캡처 오버레이(`Overlay`) 지연 유발 금지**: 캡처 즉시 표시 파이프라인에 JLPT 판별을 동기적으로 끼워넣어 0.6초대 반응 속도를 저하시키지 않는다.
- **웹 기술 스택 도입 금지**: Electron/웹뷰를 쓰지 않고 기존 PySide6 네이티브 위젯 및 QSS 글래스모피즘 테마를 극대화한다.
- **기존 학습 이력 훼손 금지**: `seen_count`, `first_seen`, `last_seen`, `srs_*` 스케줄 데이터를 변경하지 않는다.

---

## 3. Architecture & Data Flow

```
[ 단어장 오픈 (ReviewWindow) ]
       │
       ├─► SQLite 조회: saved_words (jlpt, explanation, ...)
       │
       ├─► 미정제 단어 감지 시: 백그라운드 자동 정제 즉시 가동 (비동기)
       │      │
       │      ▼ (Worker Thread)
       │   llm.backend.refine_vocabulary_batch(words)
       │      │
       │      ├─► LLM 배치 요청 (단어, 문맥) -> JSON {lemma: {jlpt, meaning, nuance, kanji}}
       │      ├─► VocabStore.update_refined(id, jlpt, explanation)
       │      └─► Bridge 시그널 -> UI 진행률 프로그레스바 및 카드 실시간 갱신
       │
       └─► UI 렌더링: QScrollArea + Flow/VBox 카드 리스트 (옵션 A 모던 카드)
              ├─ JLPT 필터 탭 (전체 / N1 / N2 / N3 / N4 / N5 / 기타 / ★ 중요)
              ├─ 실시간 텍스트 검색 (단어, 읽기, 뜻, 예문)
              ├─ 카드 액션 (★ 즐겨찾기, ✕ 삭제, 더블클릭 수정 다이얼로그)
              └─ 수동 제어: [정지 / 재개], [✨ AI 일괄 정제] 버튼
```

---

## 4. Detailed Component Design

### 4.1 Database Layer (`review/store.py`)
`saved_words` 테이블에 `jlpt` 컬럼을 추가합니다.
- 컬럼 추가: `ALTER TABLE saved_words ADD COLUMN jlpt TEXT DEFAULT ''`
- 신규 메서드:
  - `update_refined(row_id: int, jlpt: str, explanation: str) -> None`
  - `all(order: str, starred_only: bool, jlpt_filter: str | None) -> list[sqlite3.Row]`
  - `search(q: str, starred_only: bool, jlpt_filter: str | None) -> list[sqlite3.Row]`
  - `get_unrefined_count() -> int` (jlpt가 비어있거나 정제 표식이 없는 행 개수)

### 4.2 LLM Backend (`llm/backend.py`)
JLPT 판별과 사전식 의미 정제를 수행하는 배치 프롬프트 및 파서를 추가합니다.
- **프롬프트**:
  ```
  다음 일본어 단어들의 문맥상 의미를 정제하고 JLPT 등급을 판별해 JSON으로 답해줘.
  규칙:
  1. jlpt: N1, N2, N3, N4, N5 중 하나 (급수 외/고난도/속어는 "기타").
  2. meaning: 불필요한 기호(*, **, 따옴표) 없이 1~2개 대표 한국어 사전 뜻.
  3. nuance: 문맥 대사에서의 구체적 뉘앙스 1줄 (불필요하면 빈 문자열).
  4. kanji: 한자 단어인 경우만 한자별 한국 한자음과 뜻 (예: "裏(속 리) · 切(끊을 절)").
  출력 JSON: {"단어": {"jlpt": "N1", "meaning": "배신, 배반", "nuance": "동료를 버림", "kanji": "裏(속 리) · 切(끊을 절)"}}
  ```
- **형식화된 최종 설명 문자열**:
  ```
  1. 배신, 배반  [문맥] 동료를 사지에 버려두고 홀로 달아남
  裏 (속 리) · 切 (끊을 절)
  ```

### 4.3 UI Layer (`review/view.py`)
기존 `QTableWidget`을 스크롤 가능한 카드형 컨테이너(`QScrollArea` + `QVBoxLayout`)로 교체합니다.
- **`WordCardWidget(QFrame)`**:
  - 상단바: 단어(22px Bold), 요미가나(13px 블루), JLPT 배지(등급별 컬러), 품사 배지, ★ 토글, SRS 상태 배지.
  - 본문: 정제된 의미(15px 그린), 문맥 뉘앙스(13px 시안), 한자 풀이(12px 옐로우).
  - 하단바: 원문 예문(단어 부분 하이라이트) + ✕ 삭제 버튼.
- **JLPT 컬러 코드**:
  - `N1`: 퍼플 (`#bb9af7`)
  - `N2`: 블루 (`#7aa2f7`)
  - `N3`: 그린 (`#73daca`)
  - `N4`: 옐로우/오렌지 (`#e0af68`)
  - `N5`: 그레이 (`#9aa5ce`)
  - `기타`: 딤 그레이 (`#565f89`)
- **상단 툴바**:
  - `[복습 시작 (N)]`
  - 검색창 (`QLineEdit`)
  - JLPT 필터 탭 세그먼트 (`전체`, `N1`, `N2`, `N3`, `N4`, `N5`)
  - `★ 중요만` 토글
  - `[✨ AI 일괄 정제]` 버튼 및 진행률 바(`QProgressBar`)
  - `[CSV 내보내기]`

### 4.4 SRS Review Layer (`review/study.py`)
- `ReviewSession` 정답 공개 시, 단어의 JLPT 등급 배지를 상단에 함께 렌더링하여 학습자가 단어의 체감 난이도를 즉시 인지할 수 있도록 보강.

---

## 5. Constraints & Edge Cases

1. **대량 단어(100개 이상) 일괄 정제 시 타임아웃 방지**:
   - 한 번에 10~15단어씩 청크(chunk) 단위로 LLM 호출하여 진행 상황을 점진적으로 갱신.
2. **API 실패 또는 오프라인 상태**:
   - 정제 실패 시 기존 설명과 빈 JLPT 값을 유지하며 에러를 부드럽게 무시하고 진행.
3. **가변 창 크기 반응형 대응**:
   - 카드는 `QScrollArea` 폭에 맞춰 유연하게 확장되며, 텍스트 줄바꿈(`WordWrap`) 적용.
4. **모바일 리눅스(Termux) 환경 호환**:
   - `tests/test_ui_fixes.py`의 Qt Stub 환경에서도 신규 카드 위젯 및 필터가 독립적으로 테스트 가능하도록 설계.
