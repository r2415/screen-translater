# 공유 작업 목록

Codex와 Antigravity가 함께 사용하는 작업 목록입니다. 공통 개발·리뷰 지침은 [AGENTS.md](AGENTS.md)에, 릴리즈 점검은 [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)에 있습니다.

## 미해결 리뷰 항목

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
- [ ] **P2 · 오버레이와 감시 영역이 겹칠 때 자동 감시 중단** ([main.py](main.py), [ui/overlay.py](ui/overlay.py))
  캡처 영역과 오버레이가 계속 겹치면 감시 표시가 켜진 상태로 캡처가 생략됩니다. 헤드리스 Qt에서 실제 위젯과 캡처 호출 횟수로 확인했습니다.
- [ ] **P2 · 일괄 정제 네트워크 오류 전달** ([llm/backend.py](llm/backend.py), [review/view.py](review/view.py))
  백엔드가 타임아웃을 빈 응답으로 바꾸면 작업 루프가 남은 청크를 호출하고 오류 안내가 나오지 않습니다. 실제 백엔드에 모의 타임아웃을 주입해 빈 응답을 확인했습니다.
- [ ] **P2 · 잘못된 핫키의 기본값 충돌 처리** ([main.py](main.py))
  캡처에 `<alt>+x`를 지정하고 종료 설정에 오타를 넣으면 종료 콜백이 캡처 콜백을 덮어씁니다. 핫키 구성 함수에서 재현했습니다.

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