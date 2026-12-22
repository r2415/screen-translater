# Release Pre-Flight Defect Checklist (`P0` → `P1` → `P2`)

최종 릴리즈 전 결함 점검 목록([TODOLIST.md](TODOLIST.md) 및 전체 코드 감사 통합).  
**작업 원칙**: P0 → P1 순서로 **1건씩 수정 → 단위/회귀 테스트 검증 → 체크박스 갱신**을 반복한다.

---

## P0 — 릴리즈 차단급 (Critical)

- [ ] **Supabase v5 배포 전** 모든 기기의 동기화를 끄고 `supabase/schema.sql`을 재실행해 `explanation_updated_at`, `explanation_edited`, `pending_refinement`, `pending_refinement_at` 열을 확인합니다. 모든 기기의 앱을 업데이트한 뒤 동기화를 켭니다.

- [x] **P0-1** `dictionary/lookup.py`, `main.py` — `jamdict.db` 미설치·접근 불가 시 내장 한국어 한자 훈음(`hanja_kr.json`) 무력화 및 GUI 블로킹 수정
  - `Dictionary.available()`이 `self._jam.is_available()` 대신 `self._jam.ready`를 검사하도록 수정(파일 미존재 시 거짓 양성 제거).
  - `Dictionary.kanji_info()`가 `lookup()` 대신 `get_char(ch)` 우선 조회하고, `jamdict` 실패/미설치 시에도 `lookup_kanji_kr(ch)` 결과를 반환하며 장애 상태를 안전 처리.
  - 일시적인 SQLite 잠금 뒤 같은 인스턴스에서 사전 조회를 다시 시도.
  - `main.py`에서 `jamdict.db`가 없어도 `hanja_kr.json` 기반 오프라인 한자 풀이가 동작하도록 `Dictionary` 인스턴스 유지.
- [x] **P0-2** `main.py`, `ui/overlay.py` — 자동 감시(`auto_watch`) 자기 자신 캡처 무한 API 루프 + 창 닫은 뒤 백그라운드 전송(프라이버시) 수정
  - 오버레이를 닫을 때(`_on_close_clicked` / `closeEvent` / `on_cancelled`) 자동 감시를 자동 해제.
  - `poll_watch_region()`에서 오버레이가 감시 영역(`target`)과 겹치면 캡처하는 동안 숨기고 포커스 변경 없이 복원.
  - 감시 해제 시 열어 둔 오버레이를 복원하고, 창을 닫거나 감시를 다시 시작하면 이전 프레임을 폐기.
  - 자동 감시 시작 시 현재 영역의 dHash를 기준값으로 기록해 직후 불필요한 중복 캡처 차단.
- [x] **P0-3** `capture/region_select.py`, `main.py` — 영역 선택 중 `Alt+X`/트레이 종료 불가(화면 동결) 및 종료 시 리소스·훅 미정리 수정
  - 종료 시 `cancel_active_selection()`을 먼저 호출해 중첩 `QEventLoop` 탈출.
  - 종료 경로에서 `listener.stop()`, `_watch_timer.stop()`, `_tray.hide()`, `ReviewWindow`/`ReviewSession` 닫기, `vocab.close()`, 영속 캐시 `close()` 수행.
- [x] **P0-4** `review/store.py`, `review/view.py`, `ui/overlay.py` — 동일 단어 재저장 시 사용자 수동 편집·AI 정제 설명 덮어쓰기 방지 (`TODOLIST.md` P0)
  - `saved_words`에 `manual_edited INTEGER DEFAULT 0` 컬럼(멱등 마이그레이션) 추가 및 `WordEditDialog` 저장 시 `manual_edited=1` 기록.
  - `VocabStore.save()` UPSERT에서 `manual_edited=1`이거나 기존 구조화 설명(`[핵심]`/`[문맥]`/`[한자]`)이 있는데 비구조화 1줄 요약이 들어온 경우 기존 설명 보존.
  - v1의 미편집 AI 설명은 JLPT와 관계없이 정제 후보에 유지하고, 편집 이력을 판별할 수 없는 기존 설명은 사용자가 편집 창에서 개별적으로 정제를 허용할 수 있음.
- [x] **P0-5** `review/store.py`, `review/view.py` — JLPT `기타` 탭 필터 불일치 및 원샷 JLPT 단어의 AI 정제 영구 누락 수정
  - `VocabStore.all()`/`search()`의 `jlpt_filter == "기타"` 조건에 `jlpt IS NULL OR jlpt = ''` 포함(카드 배지 및 인플레이스 필터와 일치).
  - `VocabStore.get_unrefined_words()`가 `COALESCE(jlpt, '') = ''`뿐 아니라, 수동 편집되지 않았고 설명에 구조화 태그(`[핵심]`/`[문맥]`/`[한자]`)가 없는 항목도 포함하도록 개선.

---

## P1 — 고위험 결함 (High)

- [x] **P1-1** `main.py`, `llm/backend.py` — 취소(`Esc`) 신호 전파 및 연쇄 타임아웃·취소 후 유료 키 과금 차단 (`TODOLIST.md` P1)
  - 선택한 Luna 또는 Haiku의 스트리밍과 OCR에 취소 신호를 전달한다.
  - 스트리밍 도중 취소 시 즉시 루프 중단, 타임아웃/네트워크 오류 시 불필요한 3중 연쇄 재호출 방지.
  - OpenAI 스트리밍에서 일반 HTTP 400을 받으면 비스트리밍 분석으로 전환.
- [x] **P1-2** `config.py`, `main.py`, `ocr/vision.py` — `.env` 빈 값·오타 핫키/타임아웃 설정 크래시 및 비전 OCR 침묵 실패 수정
  - `config.py` 핫키 환경변수에 `.strip() or default` 적용, `main.py` `GlobalHotKeys` 등록 시 잘못된 핫키를 기본값 폴백 + 경고 출력.
  - `LLM_TIMEOUT_MS`가 비어 있거나 정수가 아니면 기본값 30000ms를 사용한다.
  - 명시적으로 등록된 키 조합을 우선하며 기본값 충돌 시 기존 콜백을 보존.
- [x] **P1-3** `review/view.py` — AI 일괄 정제 오류 시 즉시 중단·안내 표시, 실패 단어 무한 재호출 방지, 스크롤 위치 비동기 복원
  - 인증(401/403)/할당량(429)/네트워크 오류 시 즉시 청크 루프 중단 및 `_refine_status`에 오류 사유 표시.
  - 세션 내 정제 실패·누락을 행 ID, 표제어, 최초 저장 시각으로 추적해 동일 단어 반복 호출과 재사용된 행 ID 충돌을 방지.
  - 네트워크 오류와 공급자 과부하 시 단어장 정제의 남은 청크 호출을 중단한다.
  - 인증 오류 뒤 창을 다시 열어도 남은 청크의 자동 요청을 보류하고, 수동 일괄 정제가 응답을 받으면 자동 정제를 재개.
  - `_on_refine_finished`에서 `reload()` 후 레이아웃 반영 뒤 스크롤 위치 복원.
- [x] **P1-4** `review/view.py` — 페이지네이션(50개+) 상태에서 삭제/별표/수정 시 `_filtered_rows`·`_rendered_count`·총 개수 동기화
  - `_remove_card_widget()` 시 `_filtered_rows`와 `_rendered_count`를 함께 동기화하고 `_update_counts_and_due()`가 필터링된 전체 건수(`len(self._filtered_rows)`)와 `더 보기` 남은 개수를 정확히 갱신하도록 수정.
- [x] **P1-5** `review/store.py`, `review/view.py` — CSV 수식 주입 방어, CSV/Anki TSV 원자적 쓰기·UI 오류 처리, 복습 창 중복 생성 방지 (`TODOLIST.md` P1/P2)
  - `export_csv()` 셀 값에 `=`, `+`, `-`, `@`, `\t`, `\r` 접두 시 `'` 이스케이프 적용.
  - `export_csv()`/`export_anki_tsv()`를 동일 디렉터리 임시 파일에 기록 후 `os.replace()`로 원자적 교체.
  - `ReviewWindow._export_csv`/`_export_anki`에 `try/except` 오류 표시 추가, `_open_study()`에서 이미 열린 복습 창 재사용.
- [x] **P1-6** `llm/backend.py`, `main.py` — 영속 LLM 캐시(`PersistentLLMCache`) 프로덕션 연결 및 JLPT 파서 화이트리스트 정규화
  - 선택한 모델별로 `APP_DIR / "llm_cache_<모델 ID>.db"`를 사용한다.
  - `parse_scene_json()`/`parse_refine_json()`에서 JLPT를 `{"N1","N2","N3","N4","N5","기타"}`로 엄격 정규화.
- [x] **P1-7** `ui/overlay.py`, `main.py`, `capture/region_select.py` — 오버레이 `Alt+F4` 로딩 취소 누락, 트레이 `최근 번역` `busy` 우회, `RegionSelector` `screen is None` 가드
  - `Overlay.closeEvent()`에서 로딩 중 닫기 시 `_on_close_clicked()`와 동일하게 `cancelled` 시그널 발행.
  - 트레이 `최근 번역 다시 보기`가 `coordinator.busy`일 때 무시하도록 가드 추가.
  - `RegionSelector.__init__`에서 `self._screen is None`이면 즉시 안전 종료.
- [x] **P1-8** `ocr/fallback.py` — 로컬 `manga-ocr` 초기화 일시 실패 시 영구 비활성 대신 재시도 쿨다운 적용 (`TODOLIST.md` P1)
  - `ImportError`/`ModuleNotFoundError`만 영구 포기, 네트워크/다운로드 등 일시 실패는 쿨다운 후 재시도 허용.
  - 모델 초기화가 오래 걸리면 완료 직후 취소 여부를 다시 확인한 뒤 추론을 시작.
- [x] **P1-9** `tools/setup_jamdict_db.py` — 사전 DB 다운로드 타임아웃, PyPI SHA-256 검증, 임시 파일 압축 해제·SQLite 무결성 검사·원자적 교체 (`TODOLIST.md` P1/P2)
  - 기존 파일 존재 시 크기뿐 아니라 SQLite `PRAGMA quick_check`로 정상 DB 여부 확인.
  - 한자 데이터와 읽기·뜻이 연결된 JMdict 단어 데이터를 함께 검증.
  - `urlopen(..., timeout=...)`, PyPI `digests.sha256` 검증, 임시 파일 생성→무결성 검사→`os.replace()`.

---

## P2 — 중위험 / 릴리즈 품질 결함 (Medium, P1 완료 후 선택 작업)

- [x] **P2-1** `review/study.py` — Windows TTS(`speak_japanese`) `CREATE_NO_WINDOW` 플래그 적용 및 연타 시 이전 프로세스 정리
  - Windows 입력 전달과 재생 교체 테스트 통과.
- [x] **P2-2** `llm/backend.py`, `ui/overlay.py` — 빈 이미지(`b""`) 비전 전송 차단, OpenAI 스트리밍 `strip_english_glosses` 통일, 상세 풀이/자동 정제 병렬 중복 호출 방지
  - 빈 이미지 요청 차단, 영문 주석 제거, 상세 풀이 진행 중 중복 정제 차단 테스트 통과.
- [x] **P2-3** `ui/overlay.py`, `main.py` — 칩 드래그 범위 선택 마우스 이벤트 연결, 오버레이 인메모리 캐시 상한 적용, 최소화 `ReviewWindow` `showNormal()` 복원
  - Qt 마우스 드래그가 칩 범위를 한 번만 확정하는 테스트와 캐시 용량 초과 시 기존 항목을 제거하는 테스트 통과.
  - 실제 PySide6 오프스크린에서 결과 교체 중 이전 칩의 릴리스가 무시되고 새 칩의 클릭과 범위 선택이 동작하는 회귀 테스트 통과.
  - ST-043 로딩 전환·닫기 버튼·창 닫기 이후 이전 칩의 릴리스로 상세 풀이를 요청하지 않음을 확인.
- [x] **P2-4** `requirements.txt`, `tests/`, `ruff` — 미사용 `mss` 제거·`numpy` 명시, 테스트 `[WinError 32]`/Qt 이벤트 루프 안정화, ruff 경고 정리
  - SQLite 연결과 Qt 위젯의 종료 정리를 보완했습니다. Windows에서 pytest 220개 및 서브테스트 43개 통과, 종료 코드 0 확인. Ruff 전체 검사 통과.

## Luna와 Haiku 단일 선택 전환

- [x] ST-062·063·064 및 ST-061 설정·요청 테스트에서 폐기된 설정의 암묵적 전환 차단과 Luna 옵션 확인.
- [x] ST-050 동기화 시 정제 결과와 최신 정제 허용 시각 보존 확인.
- [x] ST-067 다른 기기의 일반 캡처 요약과 병합해도 정제된 설명 유지 확인.
- [x] ST-068 Luna·Haiku 스트림 조기 종료 시 추가 원격 요청 없이 로컬 OCR로 전환 확인.
- [x] ST-070 Haiku 이벤트 JSON·UTF-8 중간에 전송이 끊겨도 로컬 OCR로 전환됨을 확인.
- [x] ST-069 v4에서 편집한 N5 설명이 v5 업그레이드 후 다른 기기의 별표와 함께 유지됨을 확인.
- [x] ST-073 세 기기의 요약·정제 허용·AI 정제 결과를 6가지 순서로 병합해 동일한 설명과 정책 시각이 유지됨을 확인.
- [x] ST-072 기기 시계가 느리거나 같아도 정제 허용과 함께 편집한 설명이 별표 동기화 후 유지됨을 확인.
- [x] ST-071 v4 동일 등급 단어에서 정제 허용만 변경한 경우와 다시 정제한 경우를 구분해 확인.
- [x] ST-074 두 모델의 여러 줄 키 입력 시 원격 요청과 로그·번역 레이블 노출이 없음을 확인.
- [x] ST-075 과거 정제 이력이 있는 v4 단어의 새 편집과 다른 기기의 별표가 함께 유지됨을 확인.
- [x] ST-076 HTTP 상태 줄 오류·SSL 전송 중단 뒤 같은 캡처에서 추가 요청을 보내지 않음을 확인.
- [x] ST-077 세 기기의 수동 편집·정제 허용·정제 결과를 6가지 순서로 병합하고 모의 서버와 두 차례 더 동기화해 설명·시각 일치 및 미전송 행 0건을 확인.
- [x] ST-078 기존 설정에서도 모델 로드 없이 트레이 안내와 단어장 창이 열림을 확인.
- [x] 2026-12-22 Windows Python 3.11.8에서 오프스크린 pytest 344개 및 하위 테스트 110개, Ruff, 소스와 PyInstaller 실행 파일의 `--selftest` 통과. 임시 사용자 폴더에서 실행했고 번들에 `.env`와 `userdata.db`가 없음을 확인. 외부 API와 Supabase는 모의 요청으로 검증.
- [ ] 배포 공지에 무료 티어·호환 서버 종료, 기존 예비 모델의 첫 요청 과금 가능성 및 키 전환 방법 포함.
