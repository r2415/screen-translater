# 공유 작업 목록

Codex와 Antigravity가 함께 사용하는 작업 목록입니다. 공통 개발·리뷰 지침은 [AGENTS.md](AGENTS.md)에, 릴리즈 점검은 [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)에 있습니다.

## 최신 리뷰 — `6c36211..170755e`

원격 추적 브랜치 `origin/main`(`6c36211`, 코드 기준 `e64119a`)부터 `HEAD`(`170755e`, `3469474` + `170755e`)까지의 커밋을 검토했습니다.

- [x] **P2 · 기본 GeminiExplainer에서 오프라인/DNS 네트워크 오류가 일괄 정제에서 삼켜짐** ([llm/backend.py](llm/backend.py#L940), [llm/backend.py](llm/backend.py#L1130), [llm/backend.py](llm/backend.py#L1566))
  `google-genai`의 `httpx2` 클라이언트가 오프라인 DNS 실패 시 발생시키는 `httpx2.ConnectError('[Errno 11001] getaddrinfo failed')`(및 빈 메시지 `httpx2.ReadTimeout('')`/`ConnectTimeout('')`, `RemoteProtocolError`)가 `_is_timeout_or_network_error()`에서 `False`로 판정됩니다. 실제 `genai.Client`로 `http://nonexistent.invalid` 호출 시 `httpx2.ConnectError`가 `False`로 분류되었고, 25개 단어와 `GeminiFallbackExplainer(GeminiExplainer, paid)` 구성의 실제 `ReviewWindow`에서 `refine_words_batch()`가 `{}`를 반환해 남은 청크까지 3회 모두 호출되고 `_refine_status` 오류 안내도 표시되지 않는 것을 확인했습니다(`_last_refine_error == ''`, `_refine_status.isVisible() == False`). 같은 누락으로 `GeminiExplainer.analyze_image_stream()`도 오프라인 DNS 실패 시 `analyze_image()`로 재시도합니다.
  - 수정 및 검증: `httpx`와 `httpx2`의 `TransportError` 계층을 네트워크 오류로 처리합니다. `test_gemini_transport_errors_stop_batch_and_stream_without_retry`에서 DNS 실패 시 첫 요청에서 중단·오류 표시·유료 요청 생략과 타임아웃 및 프로토콜 오류의 비스트리밍 재요청 차단을 확인했습니다. 관련 테스트 44개 통과.
- [x] **P2 · 스키마 v1에서 저장된 무등급 AI 단어가 v2 마이그레이션에서 수동 편집으로 분류됨** ([review/store.py](review/store.py#L196), [ui/overlay.py](ui/overlay.py#L894))
  `0c1403e`(v1)에서 이미 구버전의 비어 있지 않은 비구조화 설명(무등급 포함)에 `manual_edited = 1`을 백필했음에도 v1→v2 마이그레이션에 `OR COALESCE(TRIM(jlpt), '') = ''` 조건이 포함되어, v1에서 새로 저장된 무등급 AI/온디맨드 단어(`jlpt=''`, `manual_edited=0`)까지 `manual_edited = 1`로 바뀌어 정제 후보에서 누락됩니다. `user_version = 1` 임시 DB에 무등급 AI 단어(`猫`)와 유등급 원샷 단어(`犬`, `N5`)를 넣어 `VocabStore`로 열었을 때 `猫`가 `manual_edited = 1`로 전환되어 `get_unrefined_words()`에서 빠지는(`['犬']`) 것을 확인했습니다.
  - 수정 및 검증: v1에서 미편집 상태로 남은 비구조화 AI 설명을 JLPT와 무관하게 정제 후보로 유지합니다. `test_migration_preserves_v1_ai_candidates_and_legacy_manual_opt_in`에서 무등급·유등급 AI 단어가 재오픈 뒤에도 후보에 남고 수동 설명은 보호되는 것을 확인했습니다. 관련 테스트 9개 통과.
- [x] **P2 · 겹친 감시 영역 숨김 캡처 중 자동 감시 해제 시 오버레이 미복원 및 캡처 중 닫기 후 분석 시작** ([main.py](main.py#L342))
  `poll_watch_region()`이 `_hide_overlay_for_capture()` 내부 `QApplication.processEvents()`를 수행하는 동안 오버레이를 닫지 않고 자동 감시 토글(`toggle_auto_watch(False)`)만 끄면 `finally`의 `if hide_overlay and self.auto_watch_enabled:` 때문에 열어 둔 오버레이가 숨겨진 채 복원되지 않습니다. 또한 `_capture_rect_fn()` 이후 `_start_analysis()` 진입 전에 `auto_watch_enabled`/`req_id`를 다시 검사하지 않아, 캡처 중 `overlay._on_close_clicked()`가 호출되어도 분석이 시작됩니다. 실제 `Overlay`와 `CaptureCoordinator`에서 각각 `overlay.isVisible() == False` 잔류 및 `auto_watch_enabled == False` 상태에서 `_start_analysis()` 1회 호출(`busy=True`)을 확인했습니다.
  - 수정 및 검증: 임시 숨김 상태를 관리해 감시만 끄면 오버레이를 복원하고, 닫힌 창은 그대로 유지합니다. 캡처 전에 확인한 감시 세대와 요청 ID를 캡처 뒤 다시 검사합니다. `test_watch_interruption_restores_only_open_overlay_and_skips_analysis`에서 감시 해제·재시작, Esc, 닫기 버튼, 창 닫기 모두 기존 캡처의 분석이 시작되지 않는 것을 확인했습니다. 관련 테스트 12개 통과.

## 직전 리뷰 — `2f2d10c..e64119a`

원격 추적 브랜치와 직전 리뷰의 공통 기준 `2f2d10c`부터 `e64119a`까지의 커밋을 검토했습니다.

- [x] **P2 · 인증 오류 뒤 단어장을 다시 열면 미시도 청크가 자동 요청됨** ([review/view.py](review/view.py#L750))
  전체 요청에 해당하는 401 오류가 나도 실패한 청크의 ID만 기록됩니다. 미정제 단어 25개와 모의 401 응답으로 단어장 최초 열기에서 1회, 닫았다 다시 열기에서 추가 1회 호출되는 것을 확인했습니다.
  - 수정 및 검증: 인증 오류 뒤에는 창을 다시 열어도 자동 정제를 보류하고, 수동 일괄 정제가 응답을 받으면 자동 정제를 재개합니다. `test_auth_error_blocks_auto_refine_on_reopen_until_manual_retry`에서 수정 전 재개 시 누적 2회 호출로 실패했고, 수정 후 누적 1회 유지·수동 정제·새 단어 자동 정제를 확인했습니다. 관련 테스트 34개가 모두 통과했습니다.
- [x] **P2 · 삭제한 단어의 ID를 재사용하면 새 단어가 자동 정제에서 누락됨** ([review/view.py](review/view.py#L692), [review/store.py](review/store.py#L32))
  자동 정제 응답에 빠진 마지막 단어를 삭제하고 새 단어를 저장하면 SQLite가 같은 ID를 할당할 수 있습니다. 임시 DB와 실제 `ReviewWindow`로 두 단어의 ID가 `1`이고 새 단어가 수동 일괄 정제 후보에만 남는 것을 확인했습니다.
  - 수정 및 검증: 실패 기록을 행 ID, 표제어, 최초 저장 시각으로 구분합니다. `test_reused_row_id_does_not_skip_new_word`에서 같은 ID를 받은 새 단어의 자동 정제를 확인했습니다.
- [x] **P2 · 시작 시 사전 DB가 잠겨 있으면 잠금 해제 뒤에도 조회가 복구되지 않음** ([dictionary/lookup.py](dictionary/lookup.py#L96))
  최초 SQLite 검증의 일시 오류를 인스턴스에 `False`로 저장합니다. 임시 DB의 배타 잠금을 해제한 뒤 새 인스턴스는 같은 DB를 정상으로 판정했지만 기존 인스턴스는 계속 한자 음독·훈독과 단어 뜻 조회를 생략했습니다.
  - 수정 및 검증: 일시적인 SQLite 잠금과 이때의 한자 폴백 결과를 캐시하지 않습니다. `test_dictionary_recovers_after_initial_db_lock`에서 같은 인스턴스의 한자 읽기와 단어 뜻 조회가 복구되는 것을 확인했습니다.

기존 미해결 항목 7건을 `e64119a`에서 재현해 아래에 결과를 갱신했습니다.

## 추가 리뷰 항목 — `2f2d10c..0c1403e`

- [x] **P1 · 구버전의 구조화된 수동 설명과 의도적으로 비운 설명이 덮어써짐** ([review/store.py](review/store.py))
  구조화 태그를 쓴 무등급 수동 설명은 백필에서 빠진 뒤 자동 정제에 포함되고, 비워 둔 설명은 같은 단어를 다시 저장하면 채워집니다. `2f2d10c`에서 만든 임시 단어장 DB를 HEAD에서 열어 두 경우의 덮어쓰기를 확인했습니다.
  - 수정 및 검증: `_SCHEMA_VERSION`을 `2`로 상향하고 `_migrate()`가 구버전(`user_version < 2`, `2f2d10c` 직행 및 `2d2143d`/`0c1403e` 경유 포함)의 모든 기존 행(`COALESCE(manual_edited, 0) = 0`)에 `manual_edited = 1`을 1회성 멱등 백필하도록 수정해 구조화 태그 무등급 수동 설명과 의도적으로 비운 설명 모두 자동 정제·재저장 덮어쓰기에서 보호(마이그레이션 이후 신규 저장 단어는 정상 정제 대상 유지). `test_p1_review_7_legacy_structured_ungraded_and_cleared_explanations_are_protected` 및 `tests/test_release_fixes.py`·`tests/test_vocab_store.py` 25/25 통과 확인.
- [x] **P1 · OCR 이후 텍스트 분석 중 취소해도 유료 키 호출** ([main.py](main.py), [llm/backend.py](llm/backend.py))
  OCR 결과를 텍스트 원샷으로 정제하는 경로에서 취소 콜백을 전달하지 않습니다. 무료 텍스트 요청 도중 취소한 뒤 타임아웃을 반환하도록 모의 호출을 구성했을 때 유료 텍스트 요청이 한 번 실행됐습니다.
  - 수정 및 검증: `Explainer.analyze_text()`, `_CachedTextExplainer.analyze_text()`/`_call_text_llm()`, `GeminiExplainer._call_text_llm()`, `OpenAICompatExplainer._call_text_llm()`, `GeminiFallbackExplainer.analyze_text()`에 `is_cancelled` 전달·가드를 추가하고 `main._analyze_capture()`의 OCR 후 텍스트 원샷 경로에서도 시그니처 호환 헬퍼(`_accepts_is_cancelled`)로 `is_cancelled`를 전파하도록 수정(동시에 `ONE_SHOT_TEXT_PROMPT`의 미이스케이프 중괄호로 인한 `KeyError`도 수정). `test_p1_review_8_cancelled_post_ocr_text_analysis_does_not_call_paid_key` 및 관련 38개 테스트 전체 통과 확인.
- [x] **P2 · 로컬 OCR 초기화 중 취소해도 기존 이미지 추론 시작** ([ocr/fallback.py](ocr/fallback.py))
  로컬 모델 초기화가 끝난 뒤 취소를 다시 확인하지 않아, 다음 캡처 처리에 앞서 취소된 캡처의 추론이 실행됩니다. 모의 초기화 중 취소를 전환해 확인했습니다.
  - `e64119a` 재검증: 초기화 중 취소해도 추론 1회.
  - 수정 및 검증: 모델 초기화가 끝나면 추론 직전에 취소 상태를 다시 확인합니다. `test_cancelled_local_ocr_initialization_skips_inference`에서 취소한 이미지를 건너뛰고 다음 이미지에 모델을 재사용하는 것을 확인했습니다.
- [x] **P2 · 설치 도구가 JMdict 단어 데이터가 없는 SQLite 파일을 정상 설치로 판정** ([tools/setup_jamdict_db.py](tools/setup_jamdict_db.py))
  `character` 테이블만 있는 임시 DB가 검증을 통과해 다운로드를 건너뛰는 것을 확인했습니다.
  - `e64119a` 재검증: `character` 테이블에 한 행만 넣은 임시 DB에서 재설치 다운로드 0회.
  - 수정 및 검증: 읽기와 뜻이 연결된 JMdict 단어 항목도 검사합니다. `test_installer_rejects_kanji_only_database`와 기존 설치 테스트에서 재설치 시도, 실패 시 기존 파일 보존, 정상 DB 교체를 확인했습니다.

이 범위에서 아래 미완료 5건도 재현했습니다. 마이그레이션은 JLPT가 비어 있는 기존 원샷 요약까지 수동 편집으로 표시해 정제 후보에서 제외합니다. OpenAI 스트리밍은 HTTP 400에서 폴백을 호출하지 않았고, 겹친 자동 감시 영역은 캡처가 0회였습니다. 일괄 정제는 타임아웃에도 청크를 3회 호출했으며, 기본 핫키 충돌은 기존 콜백을 덮어썼습니다.

## 이전 리뷰 항목 — `2f2d10c..19d1559`

- [x] **P1 · 업그레이드 경로에 따라 수동 설명이 자동 정제로 덮어써짐** ([review/store.py](review/store.py))
  `2f2d10c`에서 직접 작성한 무등급 설명은 백필 대상에서 빠집니다. `2d2143d`를 거쳐 업그레이드하면 `manual_edited` 열이 이미 있어 JLPT가 지정된 수동 설명도 백필에서 빠집니다. 두 버전에서 만든 임시 DB를 HEAD로 열어 AI 결과가 수동 설명을 덮어쓰는 것을 확인했습니다.
  - 수정 및 검증: `_migrate()`에 `PRAGMA user_version` (`_SCHEMA_VERSION = 1`) 기반 1회성 멱등 마이그레이션을 도입해 `2f2d10c` 직행 및 `2d2143d` 경유 업그레이드 모두에서 기존 비어 있지 않은 비구조화 설명(무등급 포함)에 `manual_edited = 1`을 백필하도록 수정. `test_p1_review_5_upgrade_paths_protect_ungraded_and_intermediate_manual_explanations` 및 `tests/test_release_fixes.py`·`tests/test_vocab_store.py` 23/23 통과 확인.
- [x] **P1 · Esc 취소 뒤 Gemini OCR이 유료 키를 호출함** ([main.py](main.py), [ocr/vision.py](ocr/vision.py), [llm/backend.py](llm/backend.py))
  무료 Gemini 비전 OCR 요청 중 취소한 뒤 429가 오면 OCR 경로가 취소 콜백 없이 유료 키로 재호출합니다. 모의 무료·유료 OCR로 결과가 폐기되기 전에 유료 키가 한 번 호출되는 것을 확인했습니다.
  - 수정 및 검증: `ocr/base.py`에 `is_cancelled` 지원 시그니처 호환 호출 헬퍼(`call_ocr`)를 추가하고 `main._analyze_capture()`, `OcrWithFallback.ocr()`, `GeminiVisionFallbackOcr.ocr()`, `GeminiVisionOcr.ocr()`, `OpenAIVisionOcr.ocr()`까지 `is_cancelled`를 전파해 `GeminiKeyFallback.run()`의 취소 가드가 OCR 경로에도 적용되도록 수정(취소 후 유료 키 호출·쿨다운 오염·로컬 `manga-ocr` 폴백 진입 모두 차단). `test_p1_review_6_cancelled_gemini_vision_ocr_does_not_call_paid_key_or_local_fallback` 및 관련 38개 테스트 전체 통과 확인.
- [x] **P2 · OpenAI 스트리밍 HTTP 400에서 비스트리밍 전환이 생략됨** ([llm/backend.py](llm/backend.py))
  `HTTPError`도 `URLError`이므로 일반 HTTP 400이 네트워크 장애로 처리됩니다. 같은 모의 응답에서 기준 커밋은 비스트리밍 원샷을 한 번 호출해 성공했고, HEAD는 HTTP 400을 그대로 전달했습니다.
  - `e64119a` 재검증: 같은 모의 HTTP 400에서 `2f2d10c` 비스트리밍 호출 1회, `e64119a` 0회.
  - 수정 및 검증: 일반 HTTP 400이면 비스트리밍 분석으로 전환합니다. `test_openai_http_400_stream_falls_back_to_non_streaming`에서 각 요청이 한 번 호출되고 번역을 반환하는 것을 확인했습니다.
- [x] **P2 · 기존 원샷 단어가 수동 편집으로 분류되어 일괄 정제에서 누락됨** ([review/store.py](review/store.py))
  `2f2d10c`에서 원샷 요약과 JLPT만 저장한 단어에도 `manual_edited = 1`이 적용됩니다. 같은 구버전 DB를 열었을 때 `2d2143d`에서는 목록에 들어가던 단어가 HEAD에서 빠지는 것을 확인했습니다.
  - `e64119a` 재검증: `0c1403e`에서 마이그레이션 후 새로 저장한 원샷 단어도 `manual_edited`가 `0`에서 `1`로 바뀌고 정제 후보가 1개에서 0개로 줄었습니다.
  - 수정 및 검증: v1의 미편집 원샷 요약을 후보로 유지합니다. 편집 출처를 판별할 수 없는 v0 및 이미 보호된 v2 설명은 편집 창에서 개별적으로 AI 정제를 허용할 수 있습니다. `test_migration_preserves_v1_ai_candidates_and_legacy_manual_opt_in`에서 세 경로와 재오픈 후 상태를 확인했습니다.

아래 기존 목록의 미완료 3건도 HEAD에서 재현했습니다. 자동 감시 영역이 겹치면 캡처가 0회였고, 25개 단어의 일괄 정제에서 네트워크 타임아웃이 발생해도 3개 청크를 모두 호출했습니다. 중복 기본 핫키는 기존 콜백을 덮어썼습니다.

## 직전 리뷰 항목 — `2f2d10c..2d2143d`

리뷰 범위는 `2f2d10c..2d2143d`입니다. 이 범위의 릴리즈 회귀 테스트 14개가 통과했으며, 아래 사례는 해당 테스트에서 다루지 않았습니다.

- [x] **P1 · 기존 단어장의 수동 편집 이력 보호** ([review/store.py](review/store.py))
  이전 버전에서 직접 작성한 비구조화 설명에 JLPT가 있어도 마이그레이션 후 자동 정제 대상으로 선택됩니다. 기존 설명과 등급이 교체되는 것을 임시 단어장 DB로 확인했습니다.
  - 수정 및 검증: `_migrate()`가 `manual_edited` 컬럼을 최초 추가할 때 기존에 JLPT가 지정된 비구조화 행에 `manual_edited = 1`을 백필하도록 수정. `test_p1_review_1_legacy_db_manual_unstructured_with_jlpt_is_protected_after_migration`으로 마이그레이션 후 자동 정제 제외·재저장 보존·신규 원샷 항목 정제 포함 모두 통과 확인.
- [x] **P1 · 재저장 시 설명 보호를 후속 정제까지 적용** ([review/store.py](review/store.py), [ui/overlay.py](ui/overlay.py))
  새 한 줄 요약으로 동일 단어를 재저장하면 후속 자동 정제가 기존 구조화 설명과 등급을 교체합니다. 사용자가 비운 설명도 재저장으로 채워집니다. 두 경우를 각각 재현했습니다.
  - 수정 및 검증: `Overlay._maybe_auto_refine_saved()`가 입력 `saved`가 아닌 DB 행(`original`)의 구조화 여부·JLPT·`manual_edited`를 검사하도록 수정하고, `VocabStore.save()`가 `is_manual=True`일 때 빈 설명(`""`)도 보존하며 `update_refined_if_unchanged()`에 `COALESCE(manual_edited, 0) = 0` 가드를 추가. `test_p1_review_2_resave_protects_followup_auto_refine_and_cleared_manual_explanation` 통과 확인.
- [x] **P1 · 영속 캐시 쓰기 오류가 유료 키 전환을 유발하는 문제** ([llm/backend.py](llm/backend.py))
  무료 백엔드의 정상 응답을 저장할 때 SQLite 쓰기가 실패하면 유료 백엔드를 다시 호출합니다. 읽기 전용 SQLite 연결로 재현했습니다.
  - 수정 및 검증: `_CachedTextExplainer`의 모든 영속 캐시 조회/쓰기(`_lookup_cached_scene`, `_store_cached_scene`, `_get_cached_text`, `_put_cached_text`, `_warm_cache`)에서 예외를 격리·로깅하도록 수정. 읽기 전용 SQLite 연결을 주입한 `test_p1_review_3_readonly_persistent_cache_write_error_does_not_trigger_paid_fallback`으로 무료 응답 정상 반환 및 유료 백엔드 미호출 확인.
- [x] **P1 · Esc 취소 후 OpenAI 비전 재전송 차단** ([llm/backend.py](llm/backend.py))
  비스트리밍 요청 중 취소하고 첫 응답으로 HTTP 400을 받으면 JSON 옵션을 제거해 같은 이미지를 재전송합니다. 모의 HTTP 응답으로 두 번째 호출을 확인했습니다.
  - 수정 및 검증: `OpenAICompatExplainer._chat()`에 `is_cancelled`를 전달해 첫 요청 전 및 HTTP 400 예외 직후 취소 상태를 확인하고 재전송을 중단하도록 수정(스트리밍 폴백 호출에도 `is_cancelled` 전파). `test_p1_review_4_openai_non_streaming_vision_does_not_retry_http_400_after_cancel` 통과 확인.
- [x] **P2 · 오버레이와 감시 영역이 겹칠 때 자동 감시 중단** ([main.py](main.py), [ui/overlay.py](ui/overlay.py))
  캡처 영역과 오버레이가 계속 겹치면 감시 표시가 켜진 상태로 캡처가 생략됩니다. 헤드리스 Qt에서 실제 위젯과 캡처 호출 횟수로 확인했습니다.
  - `e64119a` 재검증: 실제 Qt 오버레이를 감시 영역에 겹친 상태로 세 번 폴링하는 동안 감시는 켜져 있었고 캡처 호출은 0회.
  - 수정 및 검증: 오버레이를 캡처하는 동안 잠시 숨기고 복원합니다. `test_watch_captures_overlapped_region_and_restores_overlay`에서 캡처 중 숨김과 성공·실패 뒤 복원을 확인했습니다.
- [x] **P2 · 일괄 정제 네트워크 오류 전달** ([llm/backend.py](llm/backend.py), [review/view.py](review/view.py))
  백엔드가 타임아웃을 빈 응답으로 바꾸면 작업 루프가 남은 청크를 호출하고 오류 안내가 나오지 않습니다. 실제 백엔드에 모의 타임아웃을 주입해 빈 응답을 확인했습니다.
  - `e64119a` 재검증: 25개 단어의 모의 타임아웃에서 3개 청크를 모두 호출했고 오류 안내가 표시되지 않았습니다.
  - 수정 및 검증: 네트워크 오류를 단어장에 전달합니다. `test_batch_network_timeout_stops_remaining_chunks_and_surfaces_status`에서 요청 1회, 유료 재호출 0회, 오류 안내 표시를 확인했습니다.
- [x] **P2 · 잘못된 핫키의 기본값 충돌 처리** ([main.py](main.py))
  캡처에 `<alt>+x`를 지정하고 종료 설정에 오타를 넣으면 종료 콜백이 캡처 콜백을 덮어씁니다. 핫키 구성 함수에서 재현했습니다.
  - `e64119a` 재검증: `<alt>+x`에 종료 콜백만 남았습니다.
  - 수정 및 검증: 유효한 설정을 먼저 등록하고 비어 있는 조합에만 기본값을 적용합니다. `test_hotkey_fallback_does_not_override_existing_combination`에서 설정 순서와 키 표기 순서가 달라도 기존 콜백 및 Esc를 유지하는 것을 확인했습니다.

## 이전 리뷰 기록

- [P0] review/store.py:170 — 동일 단어 재저장 시 사용자가 편집한 설명 덮어쓰기 (근거: 확정)
  - 발생 시나리오: 단어장에서 설명을 직접 수정한 뒤 동일 표제어를 새 LLM 설명과 함께 재저장.
  - 실제 영향: UPSERT가 기존 설명을 교체해 수동 편집 내용이 유실됩니다.
  - 최소 수정안: 수동 편집 여부를 기록하거나 기존 설명 교체를 명시적인 갱신 동작으로 제한합니다.
- [P1] main.py:348 — 취소된 분석이 후속 캡처를 계속 차단 (근거: 확정)
  - 발생 시나리오: API 응답 지연 중 Esc를 누르고 즉시 재캡처.
  - 실제 영향: busy는 해제되지만 단일 워커가 이전 호출에 묶여 새 분석이 지연됩니다.
  - 최소 수정안: 백엔드에 취소 신호를 전달하고 스트리밍 중단 및 재시도 전 취소 검사를 적용합니다.
- [P1] llm/backend.py:955,1105,1185 — 취소 이후에도 재호출 및 유료 키 전환 가능 (근거: 확정)
  - 발생 시나리오: 캡처 취소 직후 스트리밍 오류나 무료 키 할당량 오류 발생.
  - 실제 영향: 백엔드 내부에서 일반 요청 또는 유료 요청을 추가 실행해 비용과 대기 시간이 증가합니다.
  - 최소 수정안: 취소 상태를 폴백 계층까지 전달하고 추가 네트워크 요청 직전에 검사합니다.
- [P1] review/store.py:420 — CSV 수식 주입 위험 (근거: 확정)
  - 발생 시나리오: 수식으로 해석되는 문자열이 포함된 예문·설명을 저장하고 Excel에서 CSV 열기.
  - 실제 영향: 문자열이 수식으로 평가되어 표시값이 변하거나 외부 참조가 발생할 수 있습니다.
  - 최소 수정안: CSV 출력 시 위험한 접두 문자를 가진 문자열을 텍스트로 강제합니다.
- [P1] ocr/fallback.py:59,72 — 일시적 초기화 장애 이후 로컬 OCR 복구 불가 (근거: 확정)
  - 발생 시나리오: 최초 모델 다운로드 중 네트워크 장애가 발생한 뒤 연결 복구.
  - 실제 영향: 이후 비전 OCR 장애 시 계속 빈 문자열을 반환해 앱 재시작 전까지 폴백을 사용할 수 없습니다.
  - 최소 수정안: 일시적 실패에는 재시도 대기 시간을 적용하고 영구적 실패와 구분합니다.
- [P1] tools/setup_jamdict_db.py:21,38 — 불완전한 사전 DB를 정상 설치로 오인 (근거: 확정)
  - 발생 시나리오: 100MB 이상 압축 해제한 상태에서 디스크 부족 또는 프로세스 종료.
  - 실제 영향: 재설치가 생략되어 손상된 사전 DB가 지속적으로 사용됩니다.
  - 최소 수정안: 임시 파일에 기록하고 SQLite 무결성 검증 후 os.replace()로 교체합니다.
- [P2] review/store.py:416 — CSV 내보내기 도중 실패하면 기존 파일 손실 (근거: 확정)
  - 발생 시나리오: 기존 CSV를 덮어쓰는 도중 디스크 공간 부족 또는 쓰기 오류 발생.
  - 실제 영향: 기존 파일이 이미 잘린 상태에서 불완전한 CSV만 남습니다.
  - 최소 수정안: 동일 디렉터리의 임시 파일에 저장한 뒤 원자적으로 교체하고 UI에 실패를 전달합니다.
- [P2] tools/setup_jamdict_db.py:26,30 — 다운로드 제한 시간 및 배포 파일 해시 검증 누락 (근거: 확정)
  - 발생 시나리오: 다운로드 서버가 응답을 지연하거나 배포 파일이 손상된 경우.
  - 실제 영향: 설치가 장시간 정지하거나 손상된 파일이 압축 해제 단계까지 전달됩니다.
  - 최소 수정안: 명시적 타임아웃과 PyPI 메타데이터의 SHA-256 검증을 적용합니다.
