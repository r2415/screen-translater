# screen-translater 개발·유지보수 가이드

Windows 10/11 기반 일본어 화면 캡처 번역 + 형태소/한자 풀이 + SQLite SM-2 간격반복 단어장 도구(`PySide6` + OpenAI GPT API(`gpt-6-luna`) + `fugashi` + `jamdict`)의 유지보수 규칙.

## 1. 프로젝트 구조 맵
- `main.py`: 진입점, 트레이 아이콘(`_setup_tray`), 핫키-GUI 스레드 브리지(`Bridge`), 캡처/재캡처/자동감시 조율(`CaptureCoordinator`), 원샷/보조 비전 OCR 파이프라인(`_analyze_capture`), `--selftest`.
- `config.py`: `.env` 로드(`sys.frozen` 분기 포함), `APP_DIR` (`~/.screen-translater`), 핫키·OpenAI GPT(`OPENAI_API_KEY`, `gpt-6-luna` 기본)·이미지 최적화·Supabase 동기화 설정 및 레거시 키 경고(`get_legacy_env_warning`).
- `capture/region_select.py`: `RegionSelector`(Qt 전체화면 freeze + Spotlight 드래그), `select_and_capture`, `capture_rect`.
- `ocr/`: `build_ocr` 팩토리(`__init__.py`), 추상 인터페이스(`base.py`), OpenAI GPT 비전 OCR(`vision.py`, `OpenAIVisionOcr`/`build_vision_ocr`).
- `llm/backend.py`: `Explainer` 추상화, `_CachedTextExplainer`, `OpenAIExplainer`(공식 OpenAI API `gpt-6-luna` 기본, strict `SCENE_RESPONSE_FORMAT`, HTTPS/리다이렉트 차단), `build_explainer`, 원샷 JSON/스트리밍/정제 파서(`parse_scene_json`, `parse_refine_json`, `extract_partial_scene`), `PersistentLLMCache`, `compute_dhash`/`encode_image_for_vision`.
- `morph/tokenizer.py`: `fugashi`+`unidic-lite` 기반 `tokenize`, 활용형 병합(`merge_morphemes`), `Morpheme`, 루비/후리가나 포매터(`format_ruby_text`, `format_inline_furigana`).
- `dictionary/lookup.py`: `Dictionary` (`jamdict` JMdict + KANJIDIC2 조회 및 인스턴스 캐시).
- `review/`:
  - `store.py`: `VocabStore`, `Saved`, SQLite 스키마·멱등 마이그레이션(`_migrate`), `ORDER BY` 화이트리스트(`_ALLOWED_ORDERS`), CSV/Anki TSV 내보내기 및 AnkiConnect 동기화.
  - `srs.py`: SM-2 순수 함수(`CardState`, `schedule`).
  - `card.py`: `WordCardWidget`, `parse_card_explanation`.
  - `study.py`: `ReviewSession` (일→한, 빈칸 Cloze, 한→일 모드).
  - `view.py`: `ReviewWindow`, `WordEditDialog` (카드 리스트, JLPT 필터, 검색, 백그라운드 정밀화).
- `ui/overlay.py`: `Overlay`, `_FlowLayout` 반투명 오버레이 UI.
- `tools/`: `setup_jamdict_db.py` (사전 DB 1회 설치), `make_test_image.py`.
- `tests/`: `unittest` 기반 단위/UI 테스트 모음.
- `build.spec`: PyInstaller `onedir` 빌드 스펙 (`dist/screen-translater/screen-translater.exe`).

## 2. 개발·테스트·빌드 명령어
- **Python 표준**: python.org 64bit **Python 3.11** (`.venv\Scripts\python.exe`) 권장.
- **런타임 통합 자체검증** (PySide6/토크나이저/사전 DB/단어장 DB/OpenAI 비전·LLM/Supabase 설정):
  ```powershell
  .venv\Scripts\python.exe main.py --selftest
  ```
- **전체 단위 테스트 (헤드리스)**:
  ```powershell
  $env:QT_QPA_PLATFORM='offscreen'
  .venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
  (또는 `.venv\Scripts\pytest.exe -v`)
  > **알려진 테스트 베이스라인 주의**: 기존 UI 테스트(`tests/test_auto_refine_pipeline.py` 등)는 `PySide6` 미설치 환경의 Qt 스텁(`_install_qt_stubs_if_needed`)을 전제로 작성되어 `QApplication`을 생성하지 않으므로, 실제 `PySide6`가 설치된 `.venv`에서 `unittest discover -s tests`를 그대로 실행하면 `QWidget: Must construct a QApplication before a QWidget`로 종료된다. `QApplication`을 선행 생성해도 Windows/실제 Qt 환경에서는 98개 중 11건(Windows `VocabStore` 미종료 `[WinError 32]` 에러 4건 + Qt 이벤트 루프/`isVisible()`/`setText()` 차이 7건)이 실패한다.
- **린트 확인**:
  ```powershell
  .venv\Scripts\ruff.exe check .
  ```
- **오프라인 사전 DB 설치 (1회)**:
  ```powershell
  .venv\Scripts\python.exe tools\setup_jamdict_db.py
  ```
- **PyInstaller 패키징 및 검증**:
  ```powershell
  .venv\Scripts\pyinstaller.exe build.spec --noconfirm
  dist\screen-translater\screen-translater.exe --selftest
  ```

## 3. 핵심 유지보수 규칙
1. **Qt 스레드 안전성**: `pynput` 전역 핫키 리스너나 OCR/LLM 백그라운드 스레드에서 PySide6 위젯을 직접 조작하지 말고, 반드시 `main.py`의 `Bridge` Qt Signal(`capture`, `recapture`, `review`, `quit`, `partial_result`, `result`, `capture_failed`, `prefetch_done`)로 GUI 스레드에 전달한다.
2. **요청 세대(Generation) 및 `busy` 가드**: `CaptureCoordinator`의 `req_id` 비교와 `busy` 상태 관리를 깨뜨리지 않는다(Esc 취소 시 즉시 잠금 해제 및 지연 응답 무시).
3. **헤드리스 테스트 호환**: 신규 UI 테스트 작성 시 실제 `PySide6` (`QT_QPA_PLATFORM=offscreen`) 환경에서 `QApplication.instance() or QApplication(...)` 선행 생성, 이벤트 루프 처리(`processEvents`), `store.close()` 정리 및 `tests.test_ui_fixes._install_qt_stubs_if_needed()` 호환을 모두 보장한다.
4. **SQLite 동시성 및 보안**: `VocabStore`의 모든 DB 접근은 `self._lock`(`RLock`) 안에서 수행한다. 동적 정렬 절은 반드시 `_ALLOWED_ORDERS` 화이트리스트를 검증하며, 컬럼 추가 시 `_migrate()`의 멱등성을 유지한다.
5. **Windows·배포 환경 호환**:
   - 콘솔 `cp949` 깨짐 방지를 위해 `main.py` 상단 `sys.stdout.reconfigure(encoding="utf-8", ...)`를 유지한다.
   - 전역 핫키 기본값은 게임 스킵 키(`Ctrl`)와 Windows 입력기 전환(`Alt+Shift`)을 피한다.
   - `sys.frozen` 실행 환경에서는 번들 내부가 읽기 전용이므로 `.env`는 `ROOT`, 사용자 DB는 `APP_DIR` (`~/.screen-translater`) 경로 규칙을 유지한다.
6. **보안·저작권**: `.env` 실제 API 키, `*.db`, 상용 미연시/만화 캡처 이미지(`docs/*.png` 제외)는 절대 커밋하지 않는다.

## 4. 연동된 MCP 서버 및 플러그인 활용
- **`context7`**: `PySide6`, `PyInstaller`, `Pillow`, `pynput`, `fugashi`, `jamdict` 등 라이브러리 최신 API 확인 시 사용.
- **`serena`**: Python 심볼 정의/참조 추적 및 리팩토링 시 사용 (세션 시작 시 현재 프로젝트 활성화 후 활용).
- **`pyside6`**: `Overlay`, `ReviewWindow` 등 실제 실행 중인 PySide6 위젯 트리 검사, 스크린샷 캡처, UI 디버깅 시 사용.
- **`vocab-db`**: `~/.screen-translater/userdata.db`의 `saved_words` 스키마·데이터 조회 및 마이그레이션 검증 시 사용.
- **`git` / `github` / `fetch`**: 저장소 이력·diff 조회, `r2415/screen-translater` 이슈/PR 작업, 외부 문서 조회 시 사용.

## 5. Codex · Antigravity 협업

- 두 도구는 저장소 루트의 이 파일에서 공통 지침을 읽는다. 작업을 시작할 때 [TODOLIST.md](TODOLIST.md)에서 연결된 [미해결 문제 목록](docs/TODO.md)을 확인하고, 릴리즈 점검이 필요하면 [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)를 함께 읽는다.
- 리뷰 결과를 공유하거나 수정 작업을 인계할 때는 [미해결 문제 목록](docs/TODO.md) 또는 [해결 기록](docs/RESOLVED.md)의 기존 항목을 갱신한다. 새 항목에는 심각도, 기준 커밋과 대상 커밋, 관련 파일, 재현 조건, 실제 영향과 검증 결과를 적는다. 수정 후 재현 조건을 검증한 항목에 완료 표시를 한다.
- 코드 리뷰는 요청한 `기준..대상` 범위의 변경과 호출부를 확인한다. 기준을 이력에서 합리적으로 추정했다면 보고에 두 커밋을 명시한다. 새로 생긴 회귀나 깨진 호출부·타입, 수정이 막지 못한 엣지 케이스, 데이터 손실·인증/권한 누락·런타임 크래시 같은 결함을 심각도순으로 보고한다. 리팩토링·스타일·성능 제안은 별도 요청이 있을 때만 다룬다.
- `TODOLIST.md`는 공용 작업 목록의 진입점으로 유지한다. 개인 메모는 Git이 무시하는 `TODOLIST.local.md`에 둘 수 있다.

## 6. 문제 추적 관리

- 발견한 문제는 docs/TODO.md에 기록한다.
- 해결 및 검증을 마친 문제는 docs/RESOLVED.md로 이동한다.
- 문제마다 고유 ID, 우선순위, 관련 파일을 기록한다.
- 완료 기록에는 원인, 해결 방법, 검증 결과를 남긴다.
- 중복된 문제를 등록하지 않는다.
- RESOLVED.md와 LEARNING.md는 현재 작업에
  필요한 경우에만 읽는다.
- 기존 완료 기록의 불필요한 재작성은 금지한다.

## 7. 변경사항 설명 규칙

- 작업 완료 후 변경사항을 설명할 때는 테스트 파일(`tests/*`)의 세부 수정 내역을 기본으로 제외하고, 실제 동작 코드·설정·문서 변경사항 위주로 설명한다.
- 테스트 파일 변경 내역은 사용자가 명시적으로 요청한 경우에만 포함한다(단, 실행한 테스트 명령과 통과 여부 등 검증 결과 요약은 유지한다).