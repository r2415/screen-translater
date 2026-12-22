# 해결 기록

- [x] **ST-043 · P3 · `Overlay` 로딩 전환·닫기 경로에서 진행 중인 칩 드래그 상태가 해제되지 않음** (`390c394..0f18fe0`, [ui/overlay.py](../ui/overlay.py), [tests/test_release_fixes.py](../tests/test_release_fixes.py)). 칩을 누른 채 로딩으로 전환하거나 창을 닫으면 뒤늦은 마우스 해제 신호가 이전 상세 풀이를 호출했다. `show_loading()`, 닫기 버튼, `closeEvent()` 시작 시 드래그를 취소한다. `tests/test_release_fixes.py::test_loading_or_closing_cancels_pending_chip_release`에서 수정 전 세 경로 모두 상세 호출 1회, 수정 후 0회를 확인했다. 관련 48개 및 하위 테스트 17개, Ruff 통과.

- [x] **ST-047 · P2 · LLM과 로컬 토큰의 부분 겹침이 미커버 한자의 후리가나까지 누락시킴** (`4041c77..de09357`, [morph/tokenizer.py](../morph/tokenizer.py)). `本を読んで行く。`에서 `読んで`가 점유되면 병합 토큰 전체가 제외됐다. 부분 겹침으로 한자가 남을 때만 비병합 분석을 한 번 더 적용한다. `tests/test_ruby_formatter.py::test_partial_inflection_keeps_uncovered_kanji`에서 수정 전 `行く` 누락, 수정 후 루비·인라인의 `いく`와 기존 읽기 보존을 확인했다. 관련 11개 및 하위 테스트 6개, Ruff 통과.

- [x] **ST-048 · P2 · 비가나 읽기를 유효한 후리가나로 채택함** (`4041c77..de09357`, [morph/tokenizer.py](../morph/tokenizer.py)). 한자 포함 여부만 검사해 `高台`의 `N/A`를 그대로 표시했다. 실제 가나가 하나 이상 있고 나머지도 가나 또는 읽기 기호인지 검사한다. `tests/test_ruby_formatter.py::test_non_kana_reading_falls_back`에서 수정 전 6개 입력 실패, 수정 후 `たかだい` 보완과 장음·반복 기호 보존을 확인했다. 관련 10개 및 하위 테스트 6개, Ruff 통과.

- [x] **ST-046 · P2 · 후리가나 폴백 토큰이 다른 단어의 일부에 잘못 붙음** (`4041c77..de09357`, [morph/tokenizer.py](../morph/tokenizer.py)). `生の魚と生物`의 첫 `生`이 점유되면 로컬 읽기가 `生物`로 이동했다. 로컬 토큰은 원문 순서로 먼저 위치를 고정한 뒤 중복을 제외한다. `tests/test_ruby_formatter.py::test_fallback_respects_repeated_kanji_positions`에서 수정 전 `なま` 중복, 수정 후 루비와 인라인 모두 `生物（せいぶつ）` 보존을 확인했다. 관련 9개와 Ruff 통과.

- [x] **ST-078 · P2 · 기존 설정으로 업데이트한 뒤 로컬 OCR 초기화 실패 시 단어장까지 실행 불가** (`2eb215c..working tree`, [config.py](../config.py), [main.py](../main.py), [ocr/__init__.py](../ocr/__init__.py)). 이전 `OPENAI_MODEL` 설정에서 원격 기능이 꺼지면 단어장과 트레이 생성 전에 로컬 모델을 초기화하다가 종료됐다. 로컬 전용 모드에도 지연 로드와 재시도 대기 시간을 적용했다. `tests/test_selection.py::test_legacy_config_defers_local_ocr_and_retries_failed_load`에서 수정 전 시작 중 OSError, 수정 후 시작·취소 시 로드 0회, 장애 후 재시도 및 성공한 엔진 재사용을 확인했다. 오프스크린 앱 시작 시 모의 트레이 안내와 실제 단어장 창 표시를 확인했다. 관련 테스트 143개 및 하위 테스트 14개, Ruff 통과.

- [x] **ST-077 · P2 · 수동 편집이 섞인 세 기기 동기화에서 순서에 따라 최신 정제 결과 유실** (`2eb215c..working tree`, [review/store.py](../review/store.py)). A가 허용 후 정제하고 B가 수동 편집한 두 행을 먼저 병합하면, C의 더 최근 허용이 오기 전에 A의 결과가 사라졌다. SQLite와 [Supabase](../supabase/schema.sql)에 보호 중인 문구보다 늦은 정제 한 건과 시각을 보관하고 허용 시 비교한다. `tests/test_supabase_store.py::test_three_devices_keep_refinement_after_newer_permission`에서 수정 전 2가지 실패, 수정 후 6가지 순서의 SQLite 및 전송 데이터 왕복, 중간 수동 보호와 재편집을 확인했다. [모의 HTTP](../tests/test_supabase_sync.py)를 포함해 53개 및 하위 테스트 49개, Ruff 통과.

- [x] **ST-076 · P2 · 전송 오류를 원격 실패로 분류하지 않아 같은 캡처에서 추가 유료 요청 발생** (`2eb215c..working tree`, [llm/backend.py](../llm/backend.py), [main.py](../main.py), [ocr/fallback.py](../ocr/fallback.py)). HTTP 상태 줄 손상과 SSL 수신 중단이 원격 실패 분류에서 빠져 같은 캡처에서 재요청했다. `HTTPException`과 `ssl.SSLError`를 포함하고 HTTP 상태 코드별 기존 처리는 유지했다. `tests/test_fallback.py::test_worker_never_prefetches_after_failure`에서 두 모델의 스트림·OCR·텍스트 단계 12건이 수정 전 실패했다. 수정 후 첫 단계 실패 시 원격 1회와 로컬 OCR 1회, 추가 요청 차단 및 다음 캡처 복구를 확인했다. 관련 70개 및 하위 테스트 10개, Ruff 통과.

- [x] **ST-075 · P1 · v4에서 정제를 허용한 이력이 있으면 업그레이드 후 별표 동기화로 새 편집이 사라짐** (`2eb215c..working tree`, [review/store.py](../review/store.py), [tests/test_supabase_store.py](../tests/test_supabase_store.py)). v4에서 N5 정제를 허용한 이력이 있으면 다른 기기의 별표 변경을 병합할 때 과거 구조화 설명이 새 편집보다 우선했다. 설명 시각이 없고 등급이 같을 때, 상대의 마지막 변경이 별표·복습으로 확인되면 그 메타데이터보다 늦은 편집을 보존한다. `tests/test_supabase_store.py::test_v4_edit_survives_star_after_previous_permission`에서 수정 전 문구 유실, 수정 후 SQLite 업그레이드와 양방향 병합, 별표와 정제 후보 1건 유지를 확인했다. `2eb215c` 코드로 생성한 v4 DB 두 개를 업그레이드한 뒤 양방향 병합과 재개방, 무결성 검사도 통과했다. 동기화 테스트 52개 및 하위 테스트 43개, Ruff 통과.

- [x] **ST-074 · P1 · 줄바꿈이 섞인 API 키가 오류 로그와 화면에 노출됨** (`8325c67..2eb215c`의 Haiku 경로, 작업 트리 [config.py](../config.py), [llm/backend.py](../llm/backend.py), [main.py](../main.py), [ui/overlay.py](../ui/overlay.py)). 두 모델 모두 키 내부 개행이 HTTP 헤더 검증 예외에 포함되어 화면과 로그에 노출됐다. `select_model()`에서 공백·제어 문자·비ASCII 문자가 섞인 키를 제외하고 변수명만 안내한다. `tests/test_selection.py::test_invalid_key_never_reaches_http`에서 두 모델의 개행 재현 후 12가지 입력에 대해 원격 팩토리 비활성화와 안내문을 검증했다. 따옴표로 감싼 여러 줄 가짜 키로 캡처와 번역을 실행해 두 모델 모두 HTTP 요청 0회, 표준 오류와 Qt 번역 레이블에 키 조각 0건을 확인했다. 관련 41개 및 하위 테스트 32개, Ruff 통과.

- [x] **ST-073 · P3 · 세 기기 병합 순서에 따라 일반 요약이 정제된 설명을 덮어씀** (`2eb215c..working tree`, [review/store.py](../review/store.py), [tests/test_supabase_store.py](../tests/test_supabase_store.py)). 일반 요약과 다른 기기의 정제 허용 시각을 합치면 직접 편집으로 오인해 더 이른 정제 결과가 사라졌다. SQLite와 [Supabase 스키마](../supabase/schema.sql)에 `explanation_edited`를 추가하고 [동기화](../review/supabase_sync.py) 시 설명과 함께 보존한다. `test_three_way_merge_does_not_promote_summary_to_edit`에서 수정 전 순서 4개와 SQLite 재병합 실패, 수정 후 6가지 순서 모두 동일 결과를 확인했다. [모의 HTTP](../tests/test_supabase_sync.py)를 포함한 동기화 테스트 51개와 Ruff 통과.

- [x] **ST-072 · P2 · 기기 시계 차이 또는 같은 밀리초의 편집에서 수동 설명 유실** (`2eb215c..working tree`, [review/store.py](../review/store.py), [tests/test_supabase_store.py](../tests/test_supabase_store.py)). 정제된 설명을 느린 기기에서 수정하고 다시 편집하며 정제를 허용하면 두 시각이 따로 증가해 별표 동기화 때 옛 설명이 복원됐다. `update_word()`에서 문구가 바뀔 때만 기존 두 시각보다 늦은 공통 시각을 기록한다. `test_edit_survives_remote_star_with_slow_or_equal_clock`에서 1초 지연 및 동일 밀리초 모두 수정 전 실패, 수정 후 별표와 편집 문구, 정제 대상 1건 유지를 확인했다. 동기화 테스트 49개와 Ruff 통과.

- [x] **ST-071 · P2 · v4에서 기존 JLPT 등급이 있는 단어의 정제 허용이 완료된 설명을 덮어씀** (`2eb215c..working tree`, [review/store.py](../review/store.py), [tests/test_supabase_store.py](../tests/test_supabase_store.py)). N5 단어를 A가 정제한 뒤 B가 허용만 바꾸면 v5 첫 병합에서 설명 시각이 없어 B의 옛 설명을 선택했다. 양쪽 설명 시각이 없는 같은 등급에서 허용 뒤 메타데이터가 갱신된 구조화 설명을 우선한다. `test_refine_permission_does_not_replace_completed_ai_explanation`에서 수정 전 4건 실패, 수정 후 태그 유무와 병합 방향에 관계없이 최신 정제 결과·허용 시각 보존을 확인했다. 동기화 테스트 48개와 Ruff 통과.

- [x] **ST-070 · P2 · Haiku 스트림이 이벤트 JSON 중간에서 끊기면 같은 캡처에 추가 요청 발생** (`2eb215c..working tree`, [llm/backend.py:1277](../llm/backend.py#L1277), [main.py:596](../main.py#L596)). Haiku의 마지막 data 행이 JSON 또는 UTF-8 문자 중간에서 끊기면 디코딩 예외가 종료 검사를 우회했다. 스트림 이벤트 디코딩 실패를 ConnectionError로 전달한다. test_stream_eof_stops_remote_capture에서 두 경우 모두 수정 전 모의 HTTP 3회, 수정 후 1회와 로컬 OCR 전환을 확인했다. 관련 테스트 50개와 Ruff 통과.

- [x] **ST-069 · P2 · v4에서 정제를 허용하며 편집한 미동기화 설명이 v5 첫 병합에서 사라짐** (`2eb215c..working tree`, [review/store.py:513](../review/store.py#L513), [review/store.py:595](../review/store.py#L595)). v4에서 N5 설명을 직접 고치며 정제를 허용한 뒤 v5로 올리면 설명 시각이 없어 다른 기기의 별표만으로도 옛 구조화 설명이 복원됐다. 양쪽 설명 시각이 없고 같은 등급이 유지된 경우 상대 메타데이터보다 늦은 정제 허용을 반영한다. test_v4_pending_edit_survives_remote_star_after_upgrade에서 수정 전 실패와 수정 후 양방향 병합, 정제 대상 1건 유지, 더 늦은 정제 결과 보존을 확인했다. 동기화 테스트 48개와 Ruff 통과.

- [x] **ST-068 · P2 · 종료 이벤트 없이 끝난 원샷 스트림에서 추가 원격 요청 발생** (`2eb215c..working tree`, [llm/backend.py:1186](../llm/backend.py#L1186), [llm/backend.py:1285](../llm/backend.py#L1285), [main.py:596](../main.py#L596)). Luna의 [DONE] 또는 Haiku의 message_stop 전에 EOF가 오면 빈 응답으로 처리해 같은 캡처에서 원격 요청이 3회 발생했다. 조기 종료를 ConnectionError로 전달해 로컬 OCR로 전환한다. test_stream_eof_stops_remote_capture에서 두 모델 모두 수정 전 3회와 수정 후 1회 호출, 로컬 결과 반환을 검증했다. 취소·캐시·정상 종료 후 파싱 실패를 포함해 관련 테스트 65개와 Ruff 통과.

- [x] **ST-067 · P2 · 다른 기기의 일반 저장이 정제된 설명을 덮어씀** (`2eb215c..working tree`, [review/store.py:506](../review/store.py#L506), [review/store.py:788](../review/store.py#L788)). A에서 정제한 N5 단어를 B가 동기화 전에 짧은 풀이로 저장하면 최신 시각만 비교해 정제 설명이 사라졌다. 일반 요약보다 구조화 설명과 정제 허용 시 직접 편집한 설명을 우선한다. test_newer_capture_summary_does_not_replace_refinement에서 수정 전 실패와 수정 후 양방향 병합을 검증했다. 인메모리 SQLite 두 개에서 재정제 대상 0건, 동기화 테스트 47개 및 Ruff 통과.

- [x] **ST-060 · P3 · 기존 Gemini 텍스트·비전 모델 지정이 조용히 무시됨** (`8325c67..working tree`, [llm/backend.py:1021](../llm/backend.py#L1021), [ocr/vision.py:55](../ocr/vision.py#L55)). 유료 모델이 비어 있고 LLM_BACKEND=gemini일 때 두 생성자가 기존 환경 변수를 무시했다. [config.py](../config.py)의 get_gemini_models로 텍스트와 비전 선택을 통일했다. test_legacy_gemini_models에서 수정 전 두 경우의 실패를 재현하고 수정 후 텍스트 3.8 Flash와 원샷·단독 OCR 3.7 Flash 선택, 비전 미지정 시 텍스트 모델 사용, 명시적 유료 모델 우선 적용을 확인했다. 관련 테스트 39개와 Ruff 통과.

- [x] **ST-056 · P2 · Claude 과부하 응답을 단어장 정제 결과 없음으로 처리함** (`8325c67..working tree`, [llm/backend.py:1839](../llm/backend.py#L1839), [review/view.py:828](../review/view.py#L828)). Claude 일괄 정제에서 HTTP 529가 빈 결과로 처리돼 남은 묶음에도 요청을 보내고 실패한 단어를 자동 정제에서 제외했다. 529를 일시적 HTTP 오류로 분류해 기존 중단 경로로 전달한다. test_haiku_overload_stops_batch_refinement에서 수정 전 529 실패와 수정 후 503·529 예외 전파를 확인했다. 관련 테스트 32개와 Ruff 통과.

- [x] **ST-059 · P2 · 기존 자동 모드에서 Ollama 등 OpenAI 호환 서버를 사용하지 않음** (`8325c67..working tree`, [llm/backend.py:1862](../llm/backend.py#L1862), [config.py:127](../config.py#L127)). 자동 모드에서 Gemini 키 없이 로컬 호환 주소와 키를 지정하면 두 팩토리가 None을 반환했다. 기존 자동 모드에서 사용할 클라이언트가 없으면 검증된 호환 서버 설정을 적용한다. test_auto_uses_loopback_without_gemini에서 원샷과 단독 OCR의 루프백 요청 두 건과 키·모델을 확인했다. 관련 테스트 19개와 Ruff 통과.

- [x] **ST-055 · P2 · 기존 Luna 폴백이 전용 키 대신 일반 OpenAI 키를 사용함** (`8325c67..working tree`, [config.py:114](../config.py#L114)). 무료 Gemini와 공식 OpenAI 키 두 개를 함께 설정하면 일반 키가 전용 키보다 먼저 선택됐다. 기존 자동 모드에서 전용 키를 우선 반환한다. test_auto_prefers_dedicated_luna_key에서 모의 429 이후 원샷과 단독 OCR의 인증 헤더를 검증했다. 관련 테스트 18개와 Ruff 통과.

- [x] **ST-054 · P2 · 기존 유료 Gemini 전용 설정에서 OCR·번역·AI 정제가 비활성화됨** (`8325c67..working tree`, [config.py:111](../config.py#L111), [llm/backend.py:1892](../llm/backend.py#L1892)). 자동 모드가 유료 Gemini 키를 건너뛰어 단독 설정에서는 두 팩토리가 None을 반환하고 일반 OpenAI 키가 있으면 Luna가 선택됐다. 무료 Gemini와 전용 Luna 키 조합이 아닌 경우 기존 유료 Gemini를 우선한다. test_auto_preserves_paid_gemini에서 두 조건의 실패와 수정 후 통과를 확인했다. 관련 테스트 17개와 Ruff 통과.

- [x] **ST-057 · P1 · 로컬 OpenAI 호환 설정에서 캡처가 무료 Gemini로 전송됨** (`8325c67..working tree`, [공통 라우팅](../llm/backend.py#L1860), [비전 OCR](../ocr/vision.py#L169)). `PAID_LLM_MODEL`을 비우고 `LLM_BACKEND=openai`, 로컬 `OPENAI_BASE_URL`, 무료 Gemini 키를 설정하면 원샷과 단독 OCR 요청이 Google로 향했습니다. 유료 모델 도입 후 공통 팩토리가 무료 Gemini를 먼저 선택하면서 기존 OpenAI 호환 설정을 건너뛴 것이 원인이었습니다. 새 모델을 지정할 때까지 기존 호환 서버 주소, 키, 모델을 우선 적용합니다. 가짜 키와 모의 응답을 사용한 `test_legacy_openai_selection_keeps_both_capture_requests_on_loopback`에서 수정 전 두 경로가 Gemini를 사용했고, 수정 후 두 이미지 요청이 모두 루프백으로 향했습니다. 관련 테스트 15개와 서브테스트 18개, 변경 Python 파일의 Ruff 검사가 통과했습니다.

- [x] **ST-058 · P1 · 기존 Luna 폴백 전용 키만 남아 있어도 캡처를 OpenAI에 전송함** (`8325c67..working tree`, [키 선택](../config.py#L105), [공통 라우팅](../llm/backend.py#L1860)). `PAID_LLM_MODEL`과 무료 Gemini 키를 비우고 `OPENAI_FALLBACK_API_KEY`만 설정한 환경에서, 공통 팩토리가 기존 폴백 전용 키를 Luna 기본 경로의 키로 사용했습니다. 이제 Luna를 명시적으로 선택했거나 무료 Gemini 클라이언트가 구성된 경우에만 이 키를 사용합니다. 가짜 키와 모의 응답을 사용한 `test_legacy_fallback_key_alone_requires_explicit_luna_for_capture`에서 수정 전 공식 OpenAI 엔드포인트로 향하는 이미지 요청 2건, 수정 후 0건을 확인했습니다. Luna를 명시적으로 선택하면 원샷과 단독 OCR 모두 OpenAI를 사용하는 것도 확인했습니다. 관련 테스트 34개와 서브테스트 18개, 변경 Python 파일의 Ruff 검사가 통과했습니다.
  - ST-057과 ST-058 수정 후 전체 pytest 261개와 서브테스트 92개가 통과했습니다.

- [x] **ST-041 · P2 · 다중 기기 동기화에서 AI 정제 허용과 정제 결과가 예전 설명으로 되돌아감** (`390c394..0f18fe0`, [단어장 병합](../review/store.py#L493), [편집 창](../review/view.py#L180), [Supabase 스키마](../supabase/schema.sql))
  - 두 기기에서 공유하던 수동 설명을 A에서 AI 정제 허용으로 전환한 뒤, B에서 별표나 복습만 바꿔도 병합 시 B의 오래된 수동 설명이 우선해 서버까지 덮어썼습니다.
  - 수동 설명 저장과 AI 정제 허용 시각을 `refine_policy_updated_at`으로 기록합니다. 설명, 보호 상태, 선택 시각은 최신 사용자 선택에서 가져옵니다. 시각이 같거나 양쪽 모두 시각을 기록하지 않은 경우에는 기존 보호 규칙을 적용합니다. 읽기·예문만 편집할 때는 설명을 다시 저장하지 않습니다.
  - 수정 전후 회귀 테스트에서 두 SQLite DB와 모의 Supabase 서버로 설명, 별표, 복습 기록의 왕복을 검증했습니다. 최신 선택 우선, 기존 수동 설명 보호, SQLite v3 마이그레이션, 서버 스키마 누락 안내도 확인했습니다. 전체 `pytest` 245 passed / 74 subtests passed, 변경 Python 파일 `ruff check` 통과.

## 번역 오버레이 후리가나 수정 — `479f5da` 이후

- [x] **ST-045 · P2 · 원샷 LLM 읽기 누락·한자 반환 및 표면형 불일치 시 번역 오버레이 후리가나가 표시되지 않고 버튼이 무반응처럼 보임** (`479f5da`, [llm/backend.py](../llm/backend.py#L521), [morph/tokenizer.py](../morph/tokenizer.py#L218), [ui/overlay.py](../ui/overlay.py#L81), [ui/overlay.py](../ui/overlay.py#L760))
  - 원인: 원샷 LLM 응답의 `words[].r`이 누락되거나 한자 원문 그대로(`r == s`) 반환되면 `parse_scene_json()`이 로컬 `fugashi` 보완 없이 `reading = surface`로 저장(영속 캐시 `llm_cache.db` 포함)해 `_render_sentence_with_readings()`가 후리가나를 0건 렌더링했습니다(실측 `llm_cache.db`에서 `愛乃に促され、高台の方に向かう小詠。` 6개 단어 전부 `r == s` 재현). 또한 LLM이 표면형 대신 기본형(`決める` vs `決めました`)을 반환하거나 일반 한자어를 생략·순서 변경하면 해당 구간 후리가나가 누락되었고, `#transBtn:hover`와 `#transBtn:checked` 색상 대비·라벨 변화가 없어 버튼이 무반응처럼 보였습니다.
  - 해결: `morph/tokenizer.py`에 `is_valid_reading()`·`backfill_morph_readings()` 및 하이브리드 스팬 병합(`_collect_reading_spans` + 미커버 한자 구간 `tokenize(sentence)` 보충)을 추가해 유효한 LLM 고유명사 읽기는 유지하고 무효/미매칭/누락 한자만 로컬 `fugashi`로 보완했습니다. `llm/backend.py`에서 프롬프트 `r` 규칙을 명확화하고 `parse_scene_json()`이 `backfill_morph_readings()`를 호출해 신규 응답과 기존 `llm_cache.db` 항목 모두 자동 복구되도록 했습니다. `ui/overlay.py`에서 `self._text`를 `Qt.TextFormat.RichText`로 고정하고, `_sync_furigana_button()`으로 체크 상태·라벨(`후리가나 ON (F)`/`후리가나 (F)`) 및 `#transBtn:checked`/`checked:hover` 대비를 강화했으며 빈 `morphs`·로딩 중 토글 가드를 추가했습니다.
  - 검증: `tests/test_release_fixes.py`의 `ST-045` 회귀 테스트 3건(RED → GREEN), 관련 5개 테스트 파일 76건, 전체 `pytest` 241 passed / 62 subtests passed, `ruff check` 변경 파일 0건, `main.py --selftest` OK, 실제 `llm_cache.db` 25/25 캐시 장면 후리가나·유효 읽기 생성 확인.

## P2 일괄 수정 리뷰 — `2843e4e` 이후

`2843e4e` 이후 P2 일괄 수정분(`pytest` 220/220 통과, `ruff check .` 0건, `main.py --selftest` 통과, 실제 `jamdict.db` 검증 통과)을 검토했습니다.

- [x] **ST-001 · P2 · 칩 드래그 중 `show_result()`가 칩을 교체하면 릴리스 시 `IndexError` 발생** ([ui/overlay.py](../ui/overlay.py#L660), [ui/overlay.py](../ui/overlay.py#L834))
  `Overlay.show_result()`가 `self._chips.clear()`로 기존 칩을 교체할 때 `self.end_chip_drag()`를 호출하지 않습니다. 헤드리스 Qt 실제 `Overlay`에서 2개 칩 중 2번 칩(`index=1`)을 누른 상태로 `show_result()`가 1개 칩으로 교체된 뒤 마우스를 떼면 `_finish_chip_drag()`가 이전 `_drag_anchor_idx`로 `self._chips[start]`에 접근해 `IndexError: list index out of range`가 발생함을 확인했습니다.
  - 수정 및 검증. 칩 목록을 비우기 직전에 `end_chip_drag()`를 호출합니다. 실제 PySide6 오프스크린 테스트 `test_show_result_cancels_drag_before_replacing_chips`에서 2→1, 2→2 교체 직후 이전 칩의 릴리스가 선택과 상세 열기를 유발하지 않고, 새 입력으로 클릭과 범위 선택이 동작함을 확인했습니다.
- [x] **ST-003 · P2 · `_on_auto_refine_done()` 실패 분기의 `context` 비교 누락** ([ui/overlay.py](../ui/overlay.py#L1222))
  성공 분기([ui/overlay.py](../ui/overlay.py#L1230))와 달리 실패 분기(`not formatted`)가 `self._current_saved.context == context`를 검사하지 않아, 이전 문장에서 실패한 정제가 새 문장의 동일 표제어 상세 패널 표시를 덮어쓸 수 있습니다.
  - 수정 및 검증. 빈 결과에도 문맥이 일치할 때만 상세 패널을 갱신합니다. `test_empty_result_only_renders_for_matching_context`가 통과했습니다.
- [x] **ST-004 · P2 · 정제 진행 상태를 표제어와 문맥으로 구분** (`a722d78..465c1d2`, [ui/overlay.py:1227](../ui/overlay.py#L1227)). 첫 문장을 정제하는 동안 캐시된 설명이 없는 두 번째 문장에서 같은 표제어를 열면, 이전 작업의 진행 상태 때문에 새 문장의 설명을 불러오지 않습니다. 실제 PySide6 오프스크린 환경에서 빈 결과를 받으면 두 커밋 모두 정제 중 상태를 해제했지만, 대상 커밋에서는 두 번째 문장의 상세 패널에 `AI 정제 중` 표시가 남았습니다. 진행 상태를 확인할 때 표제어와 문맥을 함께 비교해 새 문장의 설명을 불러올 수 있게 합니다.
  - 수정 및 검증. 자동 정제 중인 문맥을 표제어별로 기록해 다른 문장의 상세 설명을 즉시 요청합니다. 기존 코드에서 요청 누락을 재현한 뒤, 수정 후 A의 성공·빈 결과가 B 화면을 덮어쓰지 않고 B 요청이 한 번만 시작되는 것을 확인했습니다. 실제 PySide6 오프스크린 전체 pytest 223개(하위 사례 47개), Qt 스텁 정제 회귀 2개, 변경 Python 파일 Ruff 검사가 통과했습니다.
- [x] **ST-005 · P3 · 빈 결과 회귀 테스트의 Qt 스텁 호환성 수정** (`a722d78..465c1d2`, [tests/test_release_fixes.py:82](../tests/test_release_fixes.py#L82)). 실제 PySide6 오프스크린 환경에서는 통과합니다. PySide6 가져오기를 차단하고 저장소의 Qt 스텁을 설치하면 스텁의 `QApplication`에 `instance()`가 없어 검증 구문에 도달하기 전에 `AttributeError`가 발생합니다. 두 환경에서 모두 동작하도록 테스트 초기화 코드를 수정합니다.
  - 수정 및 검증. `487ce57`에서 Qt 스텁에 `instance()`가 없으면 `QApplication([])`으로 초기화합니다. `test_empty_result_only_renders_for_matching_context`가 실제 PySide6 오프스크린과 Qt 스텁에서 통과했습니다.

## Supabase 동기화 리뷰 — `6c36211..34bbc01`

기준 커밋 `6c36211`부터 대상 커밋 `34bbc01`까지(`feat/supabase-sync`)를 검토했습니다. 자동 검증(`main.py --selftest`, 신규 Supabase 테스트 40/40, 기존 회귀 테스트 합계 116/116)은 모두 통과했으며, 실제 Supabase 원격 프로젝트 E2E 검증은 남아 있습니다.

- [x] **ST-006 · P1 · 구버전/NULL 컬럼이 있는 로컬 행 업서트 시 PostgreSQL `NOT NULL` 제약 위반으로 배치 동기화 실패** ([review/supabase_sync.py](../review/supabase_sync.py#L280), [supabase/schema.sql](../supabase/schema.sql#L6), [review/store.py](../review/store.py#L569))
  `supabase/schema.sql`의 텍스트·숫자·`first_seen`·`last_seen`·`updated_at` 컬럼은 `NOT NULL`이지만, SQLite `saved_words`는 nullable이고 v3 마이그레이션도 `updated_at`만 백필합니다. `upsert_words()`가 `None` 값 및 `local_iso_to_utc(None|"")` 결과(`None`)를 정규화하지 않고 JSON `null`로 전송해 PostgREST에서 `DEFAULT`가 무시되고 HTTP 400(`23502`)으로 해당 100건 배치 전체가 실패합니다.
  - `34bbc01` 검증: `lemma`만 있는 구버전 DB를 v3 마이그레이션 후 `upsert_words()`에 전달했을 때 `surface`, `reading`, `pos`, `gloss`, `explanation`, `context`, `first_seen`, `last_seen` 8개 `NOT NULL` 컬럼이 `null`로 전송됨을 확인했습니다.
  - 수정 및 검증: 기존 저장소의 필드 기본값을 업서트에 재사용하고 누락된 방문 시각을 유효한 로컬 기록 시각으로 보완했습니다. 구버전 SQLite를 마이그레이션한 행과 신규 행을 한 배치로 보낸 `test_upsert_normalizes_null_legacy_columns`가 통과했습니다.
- [x] **ST-007 · P1 · Pull과 Push 사이의 원격 편집이 업서트에 덮어써짐** ([review/supabase_sync.py](../review/supabase_sync.py#L293), [review/supabase_sync.py](../review/supabase_sync.py#L339))
  같은 계정의 다른 기기가 Pull 응답 이후 같은 단어의 복습 결과를 저장하면, PC의 조건 없는 업서트가 이전 SRS 값을 전송합니다. 모의 PostgREST에서 업서트 직전 원격 `srs_reps`를 `5`로 변경했지만 최종 값은 `0`이었고 PC는 동기화 성공을 반환했습니다.
  - `34bbc01` 재검증: 모의 PostgREST에서 동일 조건 재현 시 최종 원격 `srs_reps=0`, 로컬 `dirty=0`, `SyncResult(ok=True)` 확인.
  - 수정 및 검증: 업서트가 마지막 Pull 이후 수정된 행을 만나면 서버에서 해당 배치를 HTTP 409로 롤백합니다. 로컬 PostgreSQL 17.10에서 원격 복습 기록과 배치 전체의 롤백을 확인했습니다. `test_remote_edit_between_pull_and_push_keeps_local_dirty_until_reconciled`에서 로컬 미전송 변경이 보존되고 후속 동기화 시 병합되는 것도 확인했습니다.
- [x] **ST-008 · P1 · 늦게 커밋한 원격 행이 증분 Pull에서 누락됨** ([supabase/schema.sql](../supabase/schema.sql#L51), [review/supabase_sync.py](../review/supabase_sync.py#L257))
  PostgreSQL의 행 수정 트리거가 커밋 전에 시각을 할당합니다. 더 늦은 시각을 받은 다른 트랜잭션이 먼저 커밋하면 PC가 그 시각을 커서로 저장할 수 있습니다. 이후 먼저 기록된 트랜잭션이 커밋해도 해당 행의 시각은 커서보다 오래되어 조회되지 않습니다. 모의 PostgREST에서 `09:00:02` 커서 저장 뒤 가시화된 `09:00:01` 행이 누락됨을 확인했습니다. 실제 Supabase 트랜잭션 검증은 남아 있습니다.
  - `34bbc01` 재검증: `09:00:02` 커서 저장 뒤 가시화된 `09:00:01` 행(`A`)이 후속 `sync_now()`에서도 누락(`has_A=False`, `has_B=True`)됨을 확인.
  - 수정 및 검증: PostgreSQL 쓰기 트랜잭션을 직렬화해 변경 번호의 순서대로 커밋되도록 했습니다. 앱은 기존 시간 커서를 폐기하고 변경 번호로 증분 조회합니다. `test_revision_cursor_pulls_later_commit_with_older_timestamp`와 로컬 PostgreSQL 17.10의 기존 스키마 업그레이드·재적용, 두 쓰기 세션의 커밋 순서 검증이 통과했습니다.
- [x] **ST-009 · P1 · 동기화한 단어를 단일 PC에서 수정하면 다음 동기화에서 이전 예문·읽기·JLPT가 되살아남** ([review/supabase_sync.py](../review/supabase_sync.py#L436), [review/store.py](../review/store.py#L494), [review/store.py](../review/store.py#L1097))
  업서트가 서버에서 부여된 `server_revision`을 기록하지 않고 `last_pulled_revision`도 갱신하지 않아, 다음 동기화 시 `pull_revisions()`가 PC 자신이 직전에 업로드한 구버전 행을 원격 변경으로 다시 내려받습니다. 이때 사용자가 방금 수정한 로컬 행(`dirty = 1`)과 자기 자신의 구버전 행이 `merge_word_rows()`로 병합되면서 교체·삭제한 예문이 `_merge_contexts()`로 다시 붙고, 의도적으로 비운 `reading`·`jlpt` 등 메타 필드가 이전 값으로 복원된 뒤 서버에도 재업로드됩니다.
  - `34bbc01`+워킹 트리 검증: 단일 PC에서 `食べる`(`reading='たべる'`, `jlpt='N5'`, `context='古い例文'`)를 저장·동기화한 뒤 `update_word(..., reading='', context='新しい例文', jlpt='')`로 수정하고 다시 `sync_now()`를 실행했을 때 `reading='たべる'`, `jlpt='N5'`, `context='新しい例文\n古い例文'`(`pulled=1, pushed=1`)으로 되돌아감을 확인했습니다.
  - 수정 및 검증: 업로드에 성공한 단어별 서버 변경 번호를 SQLite에 즉시 기록하고, Pull에서 같은 번호를 다시 받으면 병합을 건너뜁니다. Pull 커서는 조회한 페이지의 범위로만 전진합니다. `test_local_edit_does_not_merge_its_own_previous_push_after_reopen`에서 재시작 후 예문 교체·읽기/JLPT 삭제와 다른 기기 변경 반영을 확인했고, `test_confirmed_first_batch_survives_failed_second_batch`에서 다음 배치 실패 시 먼저 확인된 업로드를 보존했습니다.
- [x] **ST-010 · P2 · 백그라운드 동기화가 원격 단어를 먼저 반영하면 단어장 창이 수동 동기화 후에도 갱신되지 않음** ([review/view.py](../review/view.py#L692), [main.py](../main.py#L733), [main.py](../main.py#L827))
  앱 시작 동기화나 디바운스 동기화가 UI 콜백 없이 SQLite에 원격 단어를 반영하고 커서를 전진시키면, 이후 `ReviewWindow`에서 수동 **Supabase 동기화** 버튼을 눌러도 해당 행이 `unchanged`로 판정되어 `pulled=0`이 되고 `should_reload=False`로 `reload()`가 생략됩니다.
  - `34bbc01` 검증: 헤드리스 Qt 실제 `ReviewWindow`에서 백그라운드 `sync_now()`가 1건을 추가(`db_count=2`, `bg_pulled=1`)한 뒤 `_btn_supabase_sync.click()` 실행 시 상태가 `Supabase 받기 0 / 보내기 0`으로 표시되고 UI 목록은 `1`건에 머무름을 확인했습니다.
  - 수정 및 검증: 성공한 동기화는 수신 0건이어도 화면을 다시 읽습니다. 이전 백그라운드 수신을 검증하는 UI 회귀 테스트 통과.

- [x] **ST-037 · P2 · 실제 Supabase 프로젝트 E2E 검증** (`6c36211..34bbc01`, [review/supabase_sync.py](../review/supabase_sync.py), [supabase/schema.sql](../supabase/schema.sql)).
  - 검증 배경. 모의 PostgREST와 로컬 PostgreSQL 테스트를 통과한 뒤, 실제 Supabase 프로젝트에서 Push/Pull 및 변경 번호 커서 동작을 확인했습니다.
  - 검증 결과. 격리된 임시 SQLite 단어장 A/B와 임시 인증 세션으로 비밀번호 로그인을 확인했습니다. A의 신규 등록을 B가 증분 수신하고, B의 설명 수정을 A가 증분 수신했습니다. A의 삭제가 원격 삭제 표식으로 저장되고 B에 반영됐으며, 등록·수정·삭제마다 원격 변경 번호가 증가하고 Pull 커서가 해당 변경을 포함했습니다. 재동기화해도 삭제된 단어가 복원되지 않았습니다.
  - 정리. 고유한 테스트 행만 원격에서 제거하고 조회 결과가 0건임을 확인했습니다. 앞서 실행한 Supabase 회귀 테스트 47개, 전체 pytest 223개, Ruff 검사도 통과했습니다.

## 네트워크·마이그레이션·자동 감시 리뷰 — `6c36211..170755e`

원격 추적 브랜치 `origin/main`(`6c36211`, 코드 기준 `e64119a`)부터 `HEAD`(`170755e`, `3469474` + `170755e`)까지의 커밋을 검토했습니다.

- [x] **ST-038 · P2 · 기본 GeminiExplainer에서 오프라인/DNS 네트워크 오류가 일괄 정제에서 삼켜짐** ([llm/backend.py](../llm/backend.py#L940), [llm/backend.py](../llm/backend.py#L1130), [llm/backend.py](../llm/backend.py#L1566))
  `google-genai`의 `httpx2` 클라이언트가 오프라인 DNS 실패 시 발생시키는 `httpx2.ConnectError('[Errno 11001] getaddrinfo failed')`(및 빈 메시지 `httpx2.ReadTimeout('')`/`ConnectTimeout('')`, `RemoteProtocolError`)가 `_is_timeout_or_network_error()`에서 `False`로 판정됩니다. 실제 `genai.Client`로 `http://nonexistent.invalid` 호출 시 `httpx2.ConnectError`가 `False`로 분류되었고, 25개 단어와 `GeminiFallbackExplainer(GeminiExplainer, paid)` 구성의 실제 `ReviewWindow`에서 `refine_words_batch()`가 `{}`를 반환해 남은 청크까지 3회 모두 호출되고 `_refine_status` 오류 안내도 표시되지 않는 것을 확인했습니다(`_last_refine_error == ''`, `_refine_status.isVisible() == False`). 같은 누락으로 `GeminiExplainer.analyze_image_stream()`도 오프라인 DNS 실패 시 `analyze_image()`로 재시도합니다.
  - 수정 및 검증: `httpx`와 `httpx2`의 `TransportError` 계층을 네트워크 오류로 처리합니다. `test_gemini_transport_errors_stop_batch_and_stream_without_retry`에서 DNS 실패 시 첫 요청에서 중단·오류 표시·유료 요청 생략과 타임아웃 및 프로토콜 오류의 비스트리밍 재요청 차단을 확인했습니다. 관련 테스트 44개 통과.
- [x] **ST-039 · P2 · 스키마 v1에서 저장된 무등급 AI 단어가 v2 마이그레이션에서 수동 편집으로 분류됨** ([review/store.py](../review/store.py#L196), [ui/overlay.py](../ui/overlay.py#L894))
  `0c1403e`(v1)에서 이미 구버전의 비어 있지 않은 비구조화 설명(무등급 포함)에 `manual_edited = 1`을 백필했음에도 v1→v2 마이그레이션에 `OR COALESCE(TRIM(jlpt), '') = ''` 조건이 포함되어, v1에서 새로 저장된 무등급 AI/온디맨드 단어(`jlpt=''`, `manual_edited=0`)까지 `manual_edited = 1`로 바뀌어 정제 후보에서 누락됩니다. `user_version = 1` 임시 DB에 무등급 AI 단어(`猫`)와 유등급 원샷 단어(`犬`, `N5`)를 넣어 `VocabStore`로 열었을 때 `猫`가 `manual_edited = 1`로 전환되어 `get_unrefined_words()`에서 빠지는(`['犬']`) 것을 확인했습니다.
  - 수정 및 검증: v1에서 미편집 상태로 남은 비구조화 AI 설명을 JLPT와 무관하게 정제 후보로 유지합니다. `test_migration_preserves_v1_ai_candidates_and_legacy_manual_opt_in`에서 무등급·유등급 AI 단어가 재오픈 뒤에도 후보에 남고 수동 설명은 보호되는 것을 확인했습니다. 관련 테스트 9개 통과.
- [x] **ST-040 · P2 · 겹친 감시 영역 숨김 캡처 중 자동 감시 해제 시 오버레이 미복원 및 캡처 중 닫기 후 분석 시작** ([main.py](../main.py#L342))
  `poll_watch_region()`이 `_hide_overlay_for_capture()` 내부 `QApplication.processEvents()`를 수행하는 동안 오버레이를 닫지 않고 자동 감시 토글(`toggle_auto_watch(False)`)만 끄면 `finally`의 `if hide_overlay and self.auto_watch_enabled:` 때문에 열어 둔 오버레이가 숨겨진 채 복원되지 않습니다. 또한 `_capture_rect_fn()` 이후 `_start_analysis()` 진입 전에 `auto_watch_enabled`/`req_id`를 다시 검사하지 않아, 캡처 중 `overlay._on_close_clicked()`가 호출되어도 분석이 시작됩니다. 실제 `Overlay`와 `CaptureCoordinator`에서 각각 `overlay.isVisible() == False` 잔류 및 `auto_watch_enabled == False` 상태에서 `_start_analysis()` 1회 호출(`busy=True`)을 확인했습니다.
  - 수정 및 검증: 임시 숨김 상태를 관리해 감시만 끄면 오버레이를 복원하고, 닫힌 창은 그대로 유지합니다. 캡처 전에 확인한 감시 세대와 요청 ID를 캡처 뒤 다시 검사합니다. `test_watch_interruption_restores_only_open_overlay_and_skips_analysis`에서 감시 해제·재시작, Esc, 닫기 버튼, 창 닫기 모두 기존 캡처의 분석이 시작되지 않는 것을 확인했습니다. 관련 테스트 12개 통과.

## 최신 리뷰 — `2f2d10c..e64119a`

원격 추적 브랜치와 직전 리뷰의 공통 기준 `2f2d10c`부터 `e64119a`까지의 커밋을 검토했습니다.

- [x] **ST-011 · P2 · 인증 오류 뒤 단어장을 다시 열면 미시도 청크가 자동 요청됨** ([review/view.py](../review/view.py#L750))
  전체 요청에 해당하는 401 오류가 나도 실패한 청크의 ID만 기록됩니다. 미정제 단어 25개와 모의 401 응답으로 단어장 최초 열기에서 1회, 닫았다 다시 열기에서 추가 1회 호출되는 것을 확인했습니다.
  - 수정 및 검증: 인증 실패 후 자동 정제를 중지하고 사용자가 정제 버튼을 눌러 다시 시도할 수 있도록 했습니다. 재열기와 수동 재시도 회귀 테스트 통과.
  - main 검증. 인증 오류 뒤에는 창을 다시 열어도 자동 정제를 보류하고, 수동 일괄 정제가 응답을 받으면 자동 정제를 재개합니다. `test_auth_error_blocks_auto_refine_on_reopen_until_manual_retry`에서 수정 전 재개 시 누적 2회 호출로 실패했고, 수정 후 누적 1회 유지·수동 정제·새 단어 자동 정제를 확인했습니다. 관련 테스트 34개가 모두 통과했습니다.
- [x] **ST-012 · P2 · 삭제한 단어의 ID를 재사용하면 새 단어가 자동 정제에서 누락됨** ([review/view.py](../review/view.py#L692), [review/store.py](../review/store.py#L32))
  자동 정제 응답에 빠진 마지막 단어를 삭제하고 새 단어를 저장하면 SQLite가 같은 ID를 할당할 수 있습니다. 임시 DB와 실제 `ReviewWindow`로 두 단어의 ID가 `1`이고 새 단어가 수동 일괄 정제 후보에만 남는 것을 확인했습니다.
  - 수정 및 검증: 정제 실패를 표제어와 부활 세대로 구분합니다. 같은 ID로 다시 저장한 단어가 자동 정제 대상에 포함되는 테스트 통과.
  - main 검증. 실패 기록을 행 ID, 표제어, 최초 저장 시각으로 구분합니다. `test_reused_row_id_does_not_skip_new_word`에서 같은 ID를 받은 새 단어의 자동 정제를 확인했습니다.
- [x] **ST-013 · P2 · 시작 시 사전 DB가 잠겨 있으면 잠금 해제 뒤에도 조회가 복구되지 않음** ([dictionary/lookup.py](../dictionary/lookup.py#L96))
  최초 SQLite 검증의 일시 오류를 인스턴스에 `False`로 저장합니다. 임시 DB의 배타 잠금을 해제한 뒤 새 인스턴스는 같은 DB를 정상으로 판정했지만 기존 인스턴스는 계속 한자 음독·훈독과 단어 뜻 조회를 생략했습니다.
  - 수정 및 검증: SQLite 잠금 실패와 한국어 훈음 임시 결과를 영구 캐시하지 않습니다. 배타 잠금 해제 후 같은 인스턴스의 음독 조회가 복구되는 테스트 통과.
  - main 검증. 일시적인 SQLite 잠금과 이때의 한자 폴백 결과를 캐시하지 않습니다. `test_dictionary_recovers_after_initial_db_lock`에서 같은 인스턴스의 한자 읽기와 단어 뜻 조회가 복구되는 것을 확인했습니다.

기존 미해결 항목 7건을 `e64119a`에서 재현해 아래에 결과를 갱신했습니다.

## 추가 리뷰 항목 — `2f2d10c..0c1403e`

- [x] **ST-014 · P1 · 구버전의 구조화된 수동 설명과 의도적으로 비운 설명이 덮어써짐** ([review/store.py](../review/store.py))
  구조화 태그를 쓴 무등급 수동 설명은 백필에서 빠진 뒤 자동 정제에 포함되고, 비워 둔 설명은 같은 단어를 다시 저장하면 채워집니다. `2f2d10c`에서 만든 임시 단어장 DB를 HEAD에서 열어 두 경우의 덮어쓰기를 확인했습니다.
  - 수정 및 검증: `_SCHEMA_VERSION`을 `2`로 상향하고 `_migrate()`가 구버전(`user_version < 2`, `2f2d10c` 직행 및 `2d2143d`/`0c1403e` 경유 포함)의 모든 기존 행(`COALESCE(manual_edited, 0) = 0`)에 `manual_edited = 1`을 1회성 멱등 백필하도록 수정해 구조화 태그 무등급 수동 설명과 의도적으로 비운 설명 모두 자동 정제·재저장 덮어쓰기에서 보호(마이그레이션 이후 신규 저장 단어는 정상 정제 대상 유지). `test_p1_review_7_legacy_structured_ungraded_and_cleared_explanations_are_protected` 및 `tests/test_release_fixes.py`·`tests/test_vocab_store.py` 25/25 통과 확인.
- [x] **ST-015 · P1 · OCR 이후 텍스트 분석 중 취소해도 유료 키 호출** ([main.py](../main.py), [llm/backend.py](../llm/backend.py))
  OCR 결과를 텍스트 원샷으로 정제하는 경로에서 취소 콜백을 전달하지 않습니다. 무료 텍스트 요청 도중 취소한 뒤 타임아웃을 반환하도록 모의 호출을 구성했을 때 유료 텍스트 요청이 한 번 실행됐습니다.
  - 수정 및 검증: `Explainer.analyze_text()`, `_CachedTextExplainer.analyze_text()`/`_call_text_llm()`, `GeminiExplainer._call_text_llm()`, `OpenAICompatExplainer._call_text_llm()`, `GeminiFallbackExplainer.analyze_text()`에 `is_cancelled` 전달·가드를 추가하고 `main._analyze_capture()`의 OCR 후 텍스트 원샷 경로에서도 시그니처 호환 헬퍼(`_accepts_is_cancelled`)로 `is_cancelled`를 전파하도록 수정(동시에 `ONE_SHOT_TEXT_PROMPT`의 미이스케이프 중괄호로 인한 `KeyError`도 수정). `test_p1_review_8_cancelled_post_ocr_text_analysis_does_not_call_paid_key` 및 관련 38개 테스트 전체 통과 확인.
- [x] **ST-016 · P2 · 로컬 OCR 초기화 중 취소해도 기존 이미지 추론 시작** ([ocr/fallback.py](../ocr/fallback.py))
  로컬 모델 초기화가 끝난 뒤 취소를 다시 확인하지 않아, 다음 캡처 처리에 앞서 취소된 캡처의 추론이 실행됩니다. 모의 초기화 중 취소를 전환해 확인했습니다.
  - `e64119a` 재검증: 초기화 중 취소해도 추론 1회.
  - 수정 및 검증: 모델 초기화가 끝난 시점에 취소를 재확인합니다. 초기화 중 취소한 이미지의 추론이 호출되지 않는 테스트 통과.
  - main 검증. 모델 초기화가 끝나면 추론 직전에 취소 상태를 다시 확인합니다. `test_cancelled_local_ocr_initialization_skips_inference`에서 취소한 이미지를 건너뛰고 다음 이미지에 모델을 재사용하는 것을 확인했습니다.
- [x] **ST-017 · P2 · 설치 도구가 JMdict 단어 데이터가 없는 SQLite 파일을 정상 설치로 판정** ([tools/setup_jamdict_db.py](../tools/setup_jamdict_db.py))
  `character` 테이블만 있는 임시 DB가 검증을 통과해 다운로드를 건너뛰는 것을 확인했습니다.
  - `e64119a` 재검증: `character` 테이블에 한 행만 넣은 임시 DB에서 재설치 다운로드 0회.
  - 수정 및 검증: 한자와 함께 JMdict 표제어·읽기·뜻 테이블에 데이터가 있는지 검사합니다. 한자 전용 DB 거절과 정상 설치 테스트 통과.
  - main 검증. 읽기와 뜻이 연결된 JMdict 단어 항목도 검사합니다. `test_installer_rejects_kanji_only_database`와 기존 설치 테스트에서 재설치 시도, 실패 시 기존 파일 보존, 정상 DB 교체를 확인했습니다.

이 범위에서 아래 미완료 5건도 재현했습니다. 마이그레이션은 JLPT가 비어 있는 기존 원샷 요약까지 수동 편집으로 표시해 정제 후보에서 제외합니다. OpenAI 스트리밍은 HTTP 400에서 폴백을 호출하지 않았고, 겹친 자동 감시 영역은 캡처가 0회였습니다. 일괄 정제는 타임아웃에도 청크를 3회 호출했으며, 기본 핫키 충돌은 기존 콜백을 덮어썼습니다.

## 이전 리뷰 항목 — `2f2d10c..19d1559`

- [x] **ST-018 · P1 · 업그레이드 경로에 따라 수동 설명이 자동 정제로 덮어써짐** ([review/store.py](../review/store.py))
  `2f2d10c`에서 직접 작성한 무등급 설명은 백필 대상에서 빠집니다. `2d2143d`를 거쳐 업그레이드하면 `manual_edited` 열이 이미 있어 JLPT가 지정된 수동 설명도 백필에서 빠집니다. 두 버전에서 만든 임시 DB를 HEAD로 열어 AI 결과가 수동 설명을 덮어쓰는 것을 확인했습니다.
  - 수정 및 검증: `_migrate()`에 `PRAGMA user_version` (`_SCHEMA_VERSION = 1`) 기반 1회성 멱등 마이그레이션을 도입해 `2f2d10c` 직행 및 `2d2143d` 경유 업그레이드 모두에서 기존 비어 있지 않은 비구조화 설명(무등급 포함)에 `manual_edited = 1`을 백필하도록 수정. `test_p1_review_5_upgrade_paths_protect_ungraded_and_intermediate_manual_explanations` 및 `tests/test_release_fixes.py`·`tests/test_vocab_store.py` 23/23 통과 확인.
- [x] **ST-019 · P1 · Esc 취소 뒤 Gemini OCR이 유료 키를 호출함** ([main.py](../main.py), [ocr/vision.py](../ocr/vision.py), [llm/backend.py](../llm/backend.py))
  무료 Gemini 비전 OCR 요청 중 취소한 뒤 429가 오면 OCR 경로가 취소 콜백 없이 유료 키로 재호출합니다. 모의 무료·유료 OCR로 결과가 폐기되기 전에 유료 키가 한 번 호출되는 것을 확인했습니다.
  - 수정 및 검증: `ocr/base.py`에 `is_cancelled` 지원 시그니처 호환 호출 헬퍼(`call_ocr`)를 추가하고 `main._analyze_capture()`, `OcrWithFallback.ocr()`, `GeminiVisionFallbackOcr.ocr()`, `GeminiVisionOcr.ocr()`, `OpenAIVisionOcr.ocr()`까지 `is_cancelled`를 전파해 `GeminiKeyFallback.run()`의 취소 가드가 OCR 경로에도 적용되도록 수정(취소 후 유료 키 호출·쿨다운 오염·로컬 `manga-ocr` 폴백 진입 모두 차단). `test_p1_review_6_cancelled_gemini_vision_ocr_does_not_call_paid_key_or_local_fallback` 및 관련 38개 테스트 전체 통과 확인.
- [x] **ST-020 · P2 · OpenAI 스트리밍 HTTP 400에서 비스트리밍 전환이 생략됨** ([llm/backend.py](../llm/backend.py))
  `HTTPError`도 `URLError`이므로 일반 HTTP 400이 네트워크 장애로 처리됩니다. 같은 모의 응답에서 기준 커밋은 비스트리밍 원샷을 한 번 호출해 성공했고, HEAD는 HTTP 400을 그대로 전달했습니다.
  - `e64119a` 재검증: 같은 모의 HTTP 400에서 `2f2d10c` 비스트리밍 호출 1회, `e64119a` 0회.
  - 수정 및 검증: HTTP 응답 오류를 연결 장애와 구분하여 400 응답 시 비스트리밍 호출로 전환합니다. 모의 HTTP 400 회귀 테스트 통과.
  - main 검증. 일반 HTTP 400이면 비스트리밍 분석으로 전환합니다. `test_openai_http_400_stream_falls_back_to_non_streaming`에서 각 요청이 한 번 호출되고 번역을 반환하는 것을 확인했습니다.
- [x] **ST-021 · P2 · 기존 원샷 단어가 수동 편집으로 분류되어 일괄 정제에서 누락됨** ([review/store.py](../review/store.py))
  `2f2d10c`에서 원샷 요약과 JLPT만 저장한 단어에도 `manual_edited = 1`이 적용됩니다. 같은 구버전 DB를 열었을 때 `2d2143d`에서는 목록에 들어가던 단어가 HEAD에서 빠지는 것을 확인했습니다.
  - `e64119a` 재검증: `0c1403e`에서 마이그레이션 후 새로 저장한 원샷 단어도 `manual_edited`가 `0`에서 `1`로 바뀌고 정제 후보가 1개에서 0개로 줄었습니다.
  - 수정 및 검증: 구버전은 수동 설명과 원샷 요약의 출처를 구분할 수 없어 보호는 유지하고, 단어 수정 창에서 선택한 단어만 AI 정제를 허용하도록 했습니다. 구버전 DB와 수동 설명 보호 테스트 통과.
  - main 검증. v1의 미편집 원샷 요약을 후보로 유지합니다. 편집 출처를 판별할 수 없는 v0 및 이미 보호된 v2 설명은 편집 창에서 개별적으로 AI 정제를 허용할 수 있습니다. `test_migration_preserves_v1_ai_candidates_and_legacy_manual_opt_in`에서 세 경로와 재오픈 후 상태를 확인했습니다.

아래 기존 목록의 미완료 3건도 HEAD에서 재현했습니다. 자동 감시 영역이 겹치면 캡처가 0회였고, 25개 단어의 일괄 정제에서 네트워크 타임아웃이 발생해도 3개 청크를 모두 호출했습니다. 중복 기본 핫키는 기존 콜백을 덮어썼습니다.

## 직전 리뷰 항목 — `2f2d10c..2d2143d`

리뷰 범위는 `2f2d10c..2d2143d`입니다. 이 범위의 릴리즈 회귀 테스트 14개가 통과했으며, 아래 사례는 해당 테스트에서 다루지 않았습니다.

- [x] **ST-022 · P1 · 기존 단어장의 수동 편집 이력 보호** ([review/store.py](../review/store.py))
  이전 버전에서 직접 작성한 비구조화 설명에 JLPT가 있어도 마이그레이션 후 자동 정제 대상으로 선택됩니다. 기존 설명과 등급이 교체되는 것을 임시 단어장 DB로 확인했습니다.
  - 수정 및 검증: `_migrate()`가 `manual_edited` 컬럼을 최초 추가할 때 기존에 JLPT가 지정된 비구조화 행에 `manual_edited = 1`을 백필하도록 수정. `test_p1_review_1_legacy_db_manual_unstructured_with_jlpt_is_protected_after_migration`으로 마이그레이션 후 자동 정제 제외·재저장 보존·신규 원샷 항목 정제 포함 모두 통과 확인.
- [x] **ST-023 · P1 · 재저장 시 설명 보호를 후속 정제까지 적용** ([review/store.py](../review/store.py), [ui/overlay.py](../ui/overlay.py))
  새 한 줄 요약으로 동일 단어를 재저장하면 후속 자동 정제가 기존 구조화 설명과 등급을 교체합니다. 사용자가 비운 설명도 재저장으로 채워집니다. 두 경우를 각각 재현했습니다.
  - 수정 및 검증: `Overlay._maybe_auto_refine_saved()`가 입력 `saved`가 아닌 DB 행(`original`)의 구조화 여부·JLPT·`manual_edited`를 검사하도록 수정하고, `VocabStore.save()`가 `is_manual=True`일 때 빈 설명(`""`)도 보존하며 `update_refined_if_unchanged()`에 `COALESCE(manual_edited, 0) = 0` 가드를 추가. `test_p1_review_2_resave_protects_followup_auto_refine_and_cleared_manual_explanation` 통과 확인.
- [x] **ST-024 · P1 · 영속 캐시 쓰기 오류가 유료 키 전환을 유발하는 문제** ([llm/backend.py](../llm/backend.py))
  무료 백엔드의 정상 응답을 저장할 때 SQLite 쓰기가 실패하면 유료 백엔드를 다시 호출합니다. 읽기 전용 SQLite 연결로 재현했습니다.
  - 수정 및 검증: `_CachedTextExplainer`의 모든 영속 캐시 조회/쓰기(`_lookup_cached_scene`, `_store_cached_scene`, `_get_cached_text`, `_put_cached_text`, `_warm_cache`)에서 예외를 격리·로깅하도록 수정. 읽기 전용 SQLite 연결을 주입한 `test_p1_review_3_readonly_persistent_cache_write_error_does_not_trigger_paid_fallback`으로 무료 응답 정상 반환 및 유료 백엔드 미호출 확인.
- [x] **ST-025 · P1 · Esc 취소 후 OpenAI 비전 재전송 차단** ([llm/backend.py](../llm/backend.py))
  비스트리밍 요청 중 취소하고 첫 응답으로 HTTP 400을 받으면 JSON 옵션을 제거해 같은 이미지를 재전송합니다. 모의 HTTP 응답으로 두 번째 호출을 확인했습니다.
  - 수정 및 검증: `OpenAICompatExplainer._chat()`에 `is_cancelled`를 전달해 첫 요청 전 및 HTTP 400 예외 직후 취소 상태를 확인하고 재전송을 중단하도록 수정(스트리밍 폴백 호출에도 `is_cancelled` 전파). `test_p1_review_4_openai_non_streaming_vision_does_not_retry_http_400_after_cancel` 통과 확인.
- [x] **ST-026 · P2 · 오버레이와 감시 영역이 겹칠 때 자동 감시 중단** ([main.py](../main.py), [ui/overlay.py](../ui/overlay.py))
  캡처 영역과 오버레이가 계속 겹치면 감시 표시가 켜진 상태로 캡처가 생략됩니다. 헤드리스 Qt에서 실제 위젯과 캡처 호출 횟수로 확인했습니다.
  - `e64119a` 재검증: 실제 Qt 오버레이를 감시 영역에 겹친 상태로 세 번 폴링하는 동안 감시는 켜져 있었고 캡처 호출은 0회.
  - 수정 및 검증: 겹친 오버레이를 캡처 직전에 잠시 숨기고 복원합니다. 오버레이 이미지가 캡처되지 않으면서 감시가 계속되는 테스트 두 건 통과.
  - main 검증. 오버레이를 캡처하는 동안 잠시 숨기고 복원합니다. `test_watch_captures_overlapped_region_and_restores_overlay`에서 캡처 중 숨김과 성공·실패 뒤 복원을 확인했습니다.
- [x] **ST-027 · P2 · 일괄 정제 네트워크 오류 전달** ([llm/backend.py](../llm/backend.py), [review/view.py](../review/view.py))
  백엔드가 타임아웃을 빈 응답으로 바꾸면 작업 루프가 남은 청크를 호출하고 오류 안내가 나오지 않습니다. 실제 백엔드에 모의 타임아웃을 주입해 빈 응답을 확인했습니다.
  - `e64119a` 재검증: 25개 단어의 모의 타임아웃에서 3개 청크를 모두 호출했고 오류 안내가 표시되지 않았습니다.
  - 수정 및 검증: 백엔드가 네트워크 장애를 호출자에게 전달해 다음 청크 요청을 멈추고 상태에 오류를 표시합니다. 실제 백엔드 모의 타임아웃 테스트 통과.
  - main 검증. 네트워크 오류를 단어장에 전달합니다. `test_batch_network_timeout_stops_remaining_chunks_and_surfaces_status`에서 요청 1회, 유료 재호출 0회, 오류 안내 표시를 확인했습니다.
- [x] **ST-028 · P2 · 잘못된 핫키의 기본값 충돌 처리** ([main.py](../main.py))
  캡처에 `<alt>+x`를 지정하고 종료 설정에 오타를 넣으면 종료 콜백이 캡처 콜백을 덮어씁니다. 핫키 구성 함수에서 재현했습니다.
  - `e64119a` 재검증: `<alt>+x`에 종료 콜백만 남았습니다.
  - 수정 및 검증: 유효한 사용자 키를 먼저 등록하고 동등한 키 조합을 비교합니다. 이미 사용 중인 기본값은 건너뛰고 안내합니다. 기존 핫키 및 충돌 회귀 테스트 통과.
  - main 검증. 유효한 설정을 먼저 등록하고 비어 있는 조합에만 기본값을 적용합니다. `test_hotkey_fallback_does_not_override_existing_combination`에서 설정 순서와 키 표기 순서가 달라도 기존 콜백 및 Esc를 유지하는 것을 확인했습니다.

## 이전 리뷰 기록

- [x] **ST-029 · P0** review/store.py:170 — 동일 단어 재저장 시 사용자가 편집한 설명 덮어쓰기 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P0-4](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 단어장에서 설명을 직접 수정한 뒤 동일 표제어를 새 LLM 설명과 함께 재저장.
  - 실제 영향: UPSERT가 기존 설명을 교체해 수동 편집 내용이 유실됩니다.
  - 최소 수정안: 수동 편집 여부를 기록하거나 기존 설명 교체를 명시적인 갱신 동작으로 제한합니다.
- [x] **ST-030 · P1** main.py:348 — 취소된 분석이 후속 캡처를 계속 차단 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-1](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: API 응답 지연 중 Esc를 누르고 즉시 재캡처.
  - 실제 영향: busy는 해제되지만 단일 워커가 이전 호출에 묶여 새 분석이 지연됩니다.
  - 최소 수정안: 백엔드에 취소 신호를 전달하고 스트리밍 중단 및 재시도 전 취소 검사를 적용합니다.
- [x] **ST-031 · P1** llm/backend.py:955,1105,1185 — 취소 이후에도 재호출 및 유료 키 전환 가능 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-1](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 캡처 취소 직후 스트리밍 오류나 무료 키 할당량 오류 발생.
  - 실제 영향: 백엔드 내부에서 일반 요청 또는 유료 요청을 추가 실행해 비용과 대기 시간이 증가합니다.
  - 최소 수정안: 취소 상태를 폴백 계층까지 전달하고 추가 네트워크 요청 직전에 검사합니다.
- [x] **ST-032 · P1** review/store.py:420 — CSV 수식 주입 위험 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-5](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 수식으로 해석되는 문자열이 포함된 예문·설명을 저장하고 Excel에서 CSV 열기.
  - 실제 영향: 문자열이 수식으로 평가되어 표시값이 변하거나 외부 참조가 발생할 수 있습니다.
  - 최소 수정안: CSV 출력 시 위험한 접두 문자를 가진 문자열을 텍스트로 강제합니다.
- [x] **ST-033 · P1** ocr/fallback.py:59,72 — 일시적 초기화 장애 이후 로컬 OCR 복구 불가 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-8](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 최초 모델 다운로드 중 네트워크 장애가 발생한 뒤 연결 복구.
  - 실제 영향: 이후 비전 OCR 장애 시 계속 빈 문자열을 반환해 앱 재시작 전까지 폴백을 사용할 수 없습니다.
  - 최소 수정안: 일시적 실패에는 재시도 대기 시간을 적용하고 영구적 실패와 구분합니다.
- [x] **ST-034 · P1** tools/setup_jamdict_db.py:21,38 — 불완전한 사전 DB를 정상 설치로 오인 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-9](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 100MB 이상 압축 해제한 상태에서 디스크 부족 또는 프로세스 종료.
  - 실제 영향: 재설치가 생략되어 손상된 사전 DB가 지속적으로 사용됩니다.
  - 최소 수정안: 임시 파일에 기록하고 SQLite 무결성 검증 후 os.replace()로 교체합니다.
- [x] **ST-035 · P2** review/store.py:416 — CSV 내보내기 도중 실패하면 기존 파일 손실 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-5](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 기존 CSV를 덮어쓰는 도중 디스크 공간 부족 또는 쓰기 오류 발생.
  - 실제 영향: 기존 파일이 이미 잘린 상태에서 불완전한 CSV만 남습니다.
  - 최소 수정안: 동일 디렉터리의 임시 파일에 저장한 뒤 원자적으로 교체하고 UI에 실패를 전달합니다.
  - 기존 수정 재검증: `test_p1_5_csv_formula_protection_atomic_export_and_single_study_session`에서 디스크 쓰기 실패 시 CSV 보존과 UI 오류 안내를 확인했습니다.
- [x] **ST-036 · P2** tools/setup_jamdict_db.py:26,30 — 다운로드 제한 시간 및 배포 파일 해시 검증 누락 (근거: 확정)
  - 수정 및 검증 기록은 [릴리즈 체크리스트 P1-9](../RELEASE_CHECKLIST.md)의 해당 항목을 참고합니다.
  - 발생 시나리오: 다운로드 서버가 응답을 지연하거나 배포 파일이 손상된 경우.
  - 실제 영향: 설치가 장시간 정지하거나 손상된 파일이 압축 해제 단계까지 전달됩니다.
  - 최소 수정안: 명시적 타임아웃과 PyPI 메타데이터의 SHA-256 검증을 적용합니다.
  - 기존 수정 재검증: `test_p1_9_setup_jamdict_db_verifies_integrity_sha256_timeout_and_atomic_replace`에서 제한 시간 전달과 SHA-256 불일치 거절을 확인했습니다.

## ST-044 · P3 · 단어장 검색창 축소와 카드 가독성 개선

- [x] 로컬 수정 전후 비교(커밋 정보 없음). 대상 파일은 review/view.py, review/card.py, review/study.py, ui/overlay.py.
- 기본 폭에서 단어장 작업 버튼이 검색창을 밀어 안내가 말줄임표로 축소되고 카드 배경이 글자 뒤에서 끊겼다. 결과가 없는 필터는 빈 목록만 표시했다.
- 내보내기와 동기화를 하단에 배치하고 카드 라벨 배경과 글자 대비를 조정했다. 빈 목록 안내, 번역창 단축키와 선택 상태를 표시하고 복습창의 빈 알림 공간을 제거했다.
- Windows에서 임시 단어 3개로 Computer Use를 통해 수정 전과 두 차례 수정 후의 화면을 비교했다. N1 결과 없음, N4 카드 복귀, 수정 취소, 빈칸 문제와 정답 전환을 확인했다. pytest 238건과 하위 테스트 62건, 변경 파일 Ruff 검사 통과.

- [x] **ST-052 · P3 · 빈 LLM_BACKEND에서 Luna 폴백 누락** (기준 `1cd39e6`, 대상 Luna 폴백 기능 커밋, [config.py](../config.py), [llm/backend.py](../llm/backend.py), [ocr/vision.py](../ocr/vision.py)). 무료 Gemini와 Luna 전용 키가 구성된 상태에서 빈 값이나 공백이 자동 모드로 처리됐지만 Luna 선택 조건은 이를 인식하지 못했다. 두 팩토리가 공통으로 백엔드 값을 정규화하도록 수정했다. 빈 값과 공백에서 양쪽 팩토리가 Luna를 선택하는 회귀 테스트를 추가했고 전체 테스트 255개와 서브테스트 90개가 통과했다.

- [x] **ST-053 · P1 · 기존 Gemini 고정 설정을 무시해 캡처를 OpenAI로 전송함** (`8325c67..working tree`, [config.py:104](../config.py#L104), [공통 라우팅](../llm/backend.py#L1859), [회귀 테스트](../tests/test_luna_fallback.py#L160)). `PAID_LLM_MODEL` 없이 `LLM_BACKEND=gemini`, `GEMINI_API_KEY`, `OPENAI_FALLBACK_API_KEY`를 구성하면, 기본 모델 Luna가 기존 설정을 덮어써 무료 Gemini 429 이후 원샷과 단독 OCR이 캡처를 OpenAI로 보냈습니다. 새 모델이 비어 있으면 기존 Gemini 선택을 유지하고, 새 모델을 지정하면 해당 선택을 적용합니다. 가짜 키와 모의 429를 사용한 회귀 테스트에서 수정 전 OpenAI 요청 두 건과 수정 후 요청이 없는 것을 확인했습니다. Luna를 명시적으로 선택하면 두 경로 모두 OpenAI를 사용하는 것도 확인했습니다. 전체 pytest 259개, 서브테스트 92개, 변경한 Python 파일의 Ruff 검사를 통과했습니다.

- [x] **ST-062 · P1 · 기존 자동 모드에서 비어 있거나 잘못된 서버 주소가 공식 OpenAI 전송으로 바뀜** (`8325c67..working tree`, [config.py:137](../config.py#L137), [llm/backend.py:1909](../llm/backend.py#L1909)). 유료 모델과 Gemini 키 없이 `OPENAI_API_KEY`가 남아 있고 `OPENAI_BASE_URL`이 빈 문자열 또는 `///`이면 기존에는 주소 검증에서 거부됐지만 이제 Luna로 캡처와 키를 보냅니다. 가짜 키와 모의 HTTP로 두 설정 각각 원샷·단독 OCR의 공식 서버 요청이 0건에서 2건으로 늘어남을 확인했습니다.
  - 2eb215c → 작업 트리. Luna의 공식 주소를 엄격히 검사하고 이전 설정을 자동 승격하지 않도록 변경. test_invalid_endpoint_disables_both_factories 6건으로 빈 값·잘못된 주소·로컬 주소에서 두 클라이언트 미생성 확인.

- [x] **ST-063 · P2 · 기존 자동 모드에서 지정한 OpenAI 모델이 Luna로 바뀜** (`8325c67..working tree`, [config.py:129](../config.py#L129), [llm/backend.py:1909](../llm/backend.py#L1909)). Gemini 키와 `PAID_LLM_MODEL` 없이 공식 OpenAI 키와 `OPENAI_MODEL=gpt-5.4-mini`를 설정하면 원샷·단독 OCR 모두 지정 모델 대신 Luna를 선택합니다. 두 버전의 팩토리에서 모델 변경을 확인했습니다. 의도한 과금 모델과 달라지고 Luna 접근 권한이 없으면 요청이 실패할 수 있습니다.
  - 2eb215c → 작업 트리. 기존 OPENAI_MODEL이 있으면 모델 명시 전까지 원격 기능을 중단. test_legacy_needs_explicit_selection 및 test_selected_key_only 통과.

- [x] **ST-064 · P2 · 기존 자동 모드에서 무료 Gemini 실패 후 호환 서버 폴백 누락** (`8325c67..working tree`, [llm/backend.py:1912](../llm/backend.py#L1912)). 무료 Gemini와 로컬 OpenAI 호환 서버만 구성하면 무료 클라이언트가 있다는 이유로 호환 서버를 제외합니다. 모의 429에서 기존 원샷·단독 OCR은 모두 localhost로 재시도했지만 변경 후에는 두 경로 모두 429를 그대로 반환하고 로컬 요청은 없었습니다.
  - 2eb215c → 작업 트리. 정책 변경으로 종료. 무료 Gemini와 호환 서버 경로를 제거하고 기존 설정에서 양쪽 모두 호출하지 않음을 test_legacy_needs_explicit_selection으로 확인.

- [x] **ST-061 · P3 · `OpenAICompatExplainer`/`OpenAIVisionOcr` 직접 생성 시 기본 모델이 `gpt-6-luna`이면서 비-Luna 페이로드를 전송함** (`8325c67..working tree`, [llm/backend.py:1196](../llm/backend.py#L1196), [ocr/vision.py:92](../ocr/vision.py#L92)). `luna_fallback=False`이고 `model=None`으로 두 클래스를 직접 생성하면 기본 모델이 기존 `gpt-5.4-nano`에서 `gpt-6-luna`로 바뀌었지만 `self._luna_fallback`은 `False`로 유지됩니다. 모의 HTTP 호출로 확인한 결과, 두 클래스 모두 `model="gpt-6-luna"` 요청에 `reasoning_effort: "none"` 없이 `temperature`를 실어 보내고 완료(`require_complete`)·거부(`refusal`) 검사도 건너뜁니다. 기본 팩토리(`build_gemini_route`)에서는 인자를 명시해 우회되지만, 직접 호출 경로의 일관성을 위해 `else` 분기 기본 모델을 `DEFAULT_OPENAI_MODEL`로 유지하거나 Luna 계약(`reasoning_effort: "none"`, 완료 검사)을 맞춰야 합니다.
  - 2eb215c → 작업 트리. 요청 옵션과 완료 검사를 실제 모델 ID에서 결정. test_luna_direct_and_factory_requests_use_same_options로 직접 생성과 팩토리 모두 OCR·텍스트·원샷 검증.

- [x] **ST-050 · P2 · 양쪽 모두 `manual_edited=0`일 때도 `refine_policy_updated_at`이 구조화 AI 정제 설명을 미정제 설명으로 덮어씀** (`5825a76..working tree`, [review/store.py:497](../review/store.py#L497)). `merge_word_rows()`가 `l_manual`/`r_manual`을 확인하기 전에 `_ts_gt(l_policy_dt, r_policy_dt)`로 `exp_winner`를 먼저 결정해, 두 기기 모두 AI 정제를 허용한 상태(`manual_edited=0`)에서도 기존 구조화 설명 우선 규칙이 우회됩니다. (1) 공유 수동 단어를 A가 `T2`에 정제 허용 후 `T3`에 AI 정제(`[핵심] AI 정제 완료`, `jlpt="N5"`)하고 B가 Pull 전 `T4`에 정제 허용만 눌러 동기화하면 B의 구 설명이 A의 정제 결과를 덮어씁니다(구 설명에 `[핵심]` 태그가 있고 `jlpt=""`였던 경우 병합 결과가 `jlpt="N5"` + 구 설명으로 결합돼 `get_unrefined_words()`에서도 영구 탈락). (2) A가 오프라인에서 일반 AI 정제(`refine_policy_updated_at=None`)하고 B가 오프라인에서 수동 편집 후 정제 허용(`refine_policy_updated_at=T2`)한 경우도 B의 미정제 설명이 A의 구조화 설명을 덮어씁니다. `merge_word_rows()` 및 `VocabStore.apply_remote_rows()`에서 두 경로 모두 재현했습니다. 양쪽 모두 `manual_edited=0`이면 `refine_policy_updated_at`은 둘 중 최신 값을 보존하되 설명 선택은 구조화 설명 우선 규칙을 먼저 적용해야 합니다.
  - 2eb215c → 작업 트리. 양쪽 모두 자동 정제 허용이면 구조화된 설명과 JLPT가 갖춰진 행을 우선하고 허용 시각은 별도로 최신 값을 유지. test_refine_permission_does_not_replace_completed_ai_explanation에서 양방향 병합 및 SQLite 적용 4개 하위 사례 실패 후 통과. 저장소·동기화·릴리즈 회귀 81건과 하위 45건 통과.

- [x] **ST-065 · P2 · 다른 기기의 별표 변경이 AI 정제를 허용하며 저장한 새 설명을 지움** (`2eb215c..working tree`, [review/store.py:503](../review/store.py#L503), [review/view.py:186](../review/view.py#L186)). 구조화 설명과 N5가 있는 단어를 A에서 수동 편집한 뒤 설명을 다시 고치며 AI 정제를 허용하고, 정제 전에 B의 별표 변경을 병합하면 설명 품질 순위가 B의 옛 설명을 복원합니다. 인메모리 SQLite에서 같은 입력으로 기준은 수정 문구와 정제 대상 1건을 유지했고 작업 트리는 옛 설명으로 돌아가 정제 대상도 0건이 됐습니다. ST-050의 정제 결과 보호와 함께 실제 설명 수정과 허용만 한 경우를 구분해야 합니다.
  - 2eb215c → 작업 트리. 설명 변경 시각과 정제 허용 시각을 분리하고 SQLite v5 및 Supabase 동기화에 반영했습니다. test_edit_with_refine_permission_survives_remote_star 실패 후 통과, v4 재개방과 양방향 병합 및 모의 동기화를 포함해 103건과 하위 45건 통과. Ruff 통과. 배포 전 서버에 supabase/schema.sql 재적용 필요.

- [x] **ST-066 · P2 · HTTP 응답이 중간에 끊겨도 같은 캡처에서 원격 요청을 반복함** (`2eb215c..working tree`, [llm/backend.py:1353](../llm/backend.py#L1353), [main.py:596](../main.py#L596), [ocr/fallback.py:62](../ocr/fallback.py#L62)). 응답 수신 중 발생하는 `http.client.IncompleteRead`가 원격 실패로 분류되지 않아 원샷 이후 비전 OCR과 텍스트 분석까지 추가 과금될 수 있습니다. 모의 HTTP에서 매번 같은 예외를 발생시키고 로컬 OCR이 성공하도록 설정하자 Luna와 Haiku 모두 캡처당 3회 호출되고 `remote_failed=False`가 유지됐습니다.
  - 2eb215c → 작업 트리. IncompleteRead를 원격 실패로 분류하여 같은 캡처의 후속 요청과 미리 가져오기를 중단합니다. test_worker_never_prefetches_after_failure에서 두 모델의 원샷·OCR·텍스트 수신 중단 6건 실패 후 통과, 다음 캡처 성공 확인. 관련 86건과 하위 25건 및 Ruff 통과.
