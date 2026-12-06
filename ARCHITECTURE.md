# screen-translater 아키텍처 및 병목 정리

일본어 미연시(비주얼노벨)·만화·게임 화면 영역을 캡처해 **원문 전사 + 한국어 번역 + 어절(단어·구절) 분해 + 한자 훈음/음독/훈독 풀이**를 반투명 오버레이에 즉시 표시하고, 모르는 단어를 SQLite 단어장에 저장해 **SM-2 간격반복(SRS)**으로 복습하는 Windows 데스크톱 학습 도구.

---

## 1. 아키텍처 개요 & 파이프라인

```
전역 핫키(pynput: Alt+C / Alt+R) 또는 자동 감시(1.2s dHash 폴링)
  └─> 영역 캡처 (capture/region_select.py)
        └─> CaptureCoordinator (main.py) 워커 스레드 분석 (_analyze_capture)
              ├─ [1순위: 원샷 모드] 비전 LLM 1회 호출 (llm/backend.py)
              │     └─ 스트리밍(analyze_image_stream)으로 원문·번역 조기 표시
              └─ [2순위: 폴백 모드] 오프라인/실패 시 ocr.ocr() → analyze_text() / fugashi
                    └─> Qt Signal Bridge → 반응형 오버레이 (ui/overlay.py)
                                             └─> 단어장 저장 & SRS 복습 (review/)
```

### 계층별 주요 모듈

| 계층 | 모듈 | 핵심 역할 |
|---|---|---|
| 진입·제어 | `main.py`, `config.py` | 단일 인스턴스 가드(`SingleInstanceGuard`), 요청 세대(`req_id`) 기반 비동기 코디네이터(`CaptureCoordinator`), `.env` 런타임 설정 |
| 화면 캡처 | `capture/region_select.py` | Spotlight 드래그 영역 선택(`select_and_capture`) 및 직전 영역 재캡처(`capture_rect`) |
| LLM 백엔드 | `llm/backend.py` | 원샷 비전/텍스트 JSON 분석(`Gemini 3.5 Flash-Lite` 주력, OpenAI 호환 API 지원), 스트리밍 부분 추출(`extract_partial_scene`), 무료→유료 키 쿨다운 폴백(`GeminiKeyFallback`), 메모리 LRU + SQLite 영속 캐시(`llm_cache.db`), 단어장 일괄 정제(`refine_words_batch`) |
| OCR | `ocr/vision.py`, `ocr/fallback.py`, `ocr/manga.py`, `ocr/preprocess.py`, `ocr/segment.py` | 비전 단독 OCR(`GeminiVisionOcr` / `OpenAIVisionOcr`) 및 `manga-ocr` 지연 로드 폴백(`OcrWithFallback`), 2x 업스케일·대비 보정(`enhance`), 세로 열·다중 가로줄 분할(`segment_lines`, `chunk_wide`) |
| 형태소 분석 | `morph/tokenizer.py` | `fugashi` + `unidic-lite` 토크나이징, 용언+조동사·보조용언 활용형 단일 칩 병합(`_should_merge_with_prev`), 인라인 후리가나(`format_inline_furigana`) 생성 |
| 오프라인 사전 | `dictionary/lookup.py` | `JMdict` 단어 뜻 + `KANJIDIC2` 음독/훈독(`jamdict`) 및 한국어 한자 훈음(`hanja_kr.json`) 조회 |
| UI 오버레이 | `ui/overlay.py` | PySide6 반투명 반응형 오버레이, `_FlowLayout` 단어 칩, 인접 구절 병합(`Shift+클릭`/드래그), 최근 10개 히스토리(`self._history`) 탐색 |
| 단어장·복습 | `review/store.py`, `review/srs.py`, `review/view.py`, `review/study.py`, `review/card.py` | SQLite 단어장(`vocab.db`), 창 열림 시 20개 단위 AI 정제, SM-2 플래시카드 복습, CSV/Anki 내보내기 및 AnkiConnect 동기화 |

---

## 2. 현재 겪고 있는 주요 병목 및 구조적 원인

### ① 느린 응답 속도 (Latency)
- **원샷 출력 토큰 비대화**: `ONE_SHOT_VISION_PROMPT`(`llm/backend.py`)가 1회 호출에서 `sentence`, `translation`뿐 아니라 문장 내 모든 핵심 단어의 구조화 배열(`words`: `s`, `l`, `r`, `p`, `m`, `j`)까지 JSON으로 생성하므로 전체 응답 완료(TTLT)가 길어진다. `analyze_image_stream()`으로 상단 원문·번역을 조기 표시하더라도, 단어 칩 렌더링은 전체 JSON 수신 완료까지 대기한다.
- **다단계 직렬 폴백 및 재시도 지연**: `_analyze_capture()`(`main.py`)에서 원샷 비전 분석이 실패하면 `ocr.ocr()`(비전 OCR 재시도 또는 최초 1회 ~400MB `manga-ocr` 모델 지연 로드) 후 `analyze_text()`를 순차 호출한다. 여기에 무료 키 429 발생 시 `GeminiKeyFallback`의 실패 후 유료 키 전환 대기, 단어 클릭 시 상세 풀이(`explain_detail`) 온디맨드 추가 호출, 자동 감시 모드(`AUTO_WATCH_INTERVAL_MS = 1200ms`) 폴링 주기가 겹쳐 체감 지연이 커진다.

### ② 세로쓰기 오인식 (Vertical Text Misrecognition)
- **주력 원샷 비전 프롬프트의 읽기 순서 지침 누락**: 단독 OCR용 `ocr/vision.py`의 `OCR_PROMPT`에는 `"세로쓰기는 오른쪽 열→왼쪽 열"` 지침이 있으나, 기본 주력 경로인 `llm/backend.py`의 `ONE_SHOT_VISION_PROMPT`(`ONE_SHOT_MODE=True`)에는 세로쓰기 우→좌 전사 규칙이 명시되어 있지 않아 다중 열 만화 말풍선에서 열 순서가 뒤섞이기 쉽다.
- **오프라인 분할 휴리스틱 한계 (`ocr/segment.py`)**: `segment_lines()`가 캡처 이미지 전체 종횡비 `h / w >= 2.2`일 때만 세로쓰기로 판정한다. 여러 세로 열이 나란히 있어 폭이 넓은 만화 말풍선(`h / w < 2.2`)은 세로쓰기 분기를 타지 못하고 가로 다중 줄 분할(`h >= 60`)이나 통짜 인식으로 넘어가 글자가 가로로 절단되거나 열 순서가 무너진다. 또한 `_find_valley_cuts()`의 단순 밝기 변화량 골짜기 검출은 후리가나, 말풍선 테두리, 스크린톤 배경이 겹치면 열 분리에 실패한다.

### ③ 문맥 단절 (Context Discontinuity)
- **무상태(Stateless) 단건 번역 호출**: `ui/overlay.py`가 최근 10개 캡처 기록(`self._history`)을 보관하고 있음에도, `analyze_image`, `analyze_text`, `translate` 호출 시 직전 대사 문맥을 프롬프트에 전혀 전달하지 않는다.
- **생략어·인칭·어투 불일치**: 일본어 대사 특유의 주어·목적어 생략, 지시대명사, 화자 간 관계(반말/존댓말·캐릭터 말투)가 매 캡처마다 초기화되어 연속 대사에서 인칭과 어투가 흔들린다.
- **단일 문장/이미지 기반 캐시 고정**: 캐시 키(`tr:{sentence}`, `exp:{word}|{sentence}`, 이미지 MD5 해시)가 이전 대사 맥락을 구분하지 않으므로, 다른 장면에서 동일한 짧은 대사(예: `"いいよ"`, `"どういうこと？"`)가 다시 등장해도 문맥과 무관하게 이전 캐시 번역이 그대로 반환될 수 있다.

---

## 3. 향후 개선 방향 요약

- **응답 속도**: 원문·번역과 단어 분해 스키마의 경량화 또는 2단계 비동기 스트리밍 분리, 경량 로컬 OCR/전처리 파이프라인 검토.
- **세로쓰기**: `ONE_SHOT_VISION_PROMPT`에 세로쓰기 우→좌 전사 규칙 명시, 연결 요소(Connected Component)/열 프로젝션 기반 세그멘테이션으로 개선.
- **문맥 유지**: 오버레이의 최근 N개 대사(`self._history`)를 슬라이딩 윈도우 문맥(`prev_context`)으로 원샷/번역 프롬프트에 선택 주입.
