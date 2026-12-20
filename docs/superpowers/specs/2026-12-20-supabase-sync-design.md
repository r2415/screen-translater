# Supabase 단어장 양방향 동기화 설계 문서

- **작성일**: 2026-12-20
- **대상 저장소**: `screen-translater`
- **작업 방식**: 새 기능 브랜치(설계 승인 후 생성)에서 구현

---

## 1. 배경 및 의도 (Intent & Why)

현재 `screen-translater`의 단어장과 SM-2 간격반복(SRS) 학습 기록은 로컬 SQLite(`~/.screen-translater/userdata.db`)에만 저장된다. 사용자는 장기적으로 단어장·복습 기능을 `screen-translater`에서 분리해 별도 앱(모바일/웹 등)으로 사용할 계획이다.

이번 작업은 **별도 단어장 앱을 만들기 위한 기반 단계**로, `screen-translater`가 단어 저장·수정·정제·복습·삭제 데이터를 Supabase에 안정적으로 양방향 동기화하도록 구현한다. 향후 별도 단어장 앱은 동일한 Supabase 프로젝트와 테이블·RLS·동기화 규약을 그대로 사용해 연결된다.

---

## 2. 목표, 비목표, 금지 사항 (Goals, Non-Goals, Anti-Goals)

### 목표 (Goals)
1. **로컬 우선(Local-First) 유지**: 기존 SQLite(`userdata.db`)를 주 로컬 저장소로 유지해, 오프라인 상태·Supabase 미설정 상태·네트워크 장애 시에도 캡처, 오버레이 기등록(`★`) 배지, 단어 저장/편집/복습이 지연 없이 동작한다.
2. **계정 기반 보안 구조(`user_id` + RLS)**: 본인 전용 개인 사용을 기준으로 하되, 처음부터 Supabase Auth(`auth.users`)와 Row Level Security(`auth.uid() = user_id`)를 적용해 향후 웹/모바일 앱이 안전하게 동일 계정으로 연결할 수 있게 한다.
3. **양방향 동기화 및 기존 데이터 보호**:
   - PC(`screen-translater`)와 별도 앱 양쪽에서 저장·수정·별표·삭제·AI 정제·SRS 복습을 모두 수행할 수 있도록 양방향 동기화를 지원한다.
   - 기존 로컬 `userdata.db`에 저장된 단어를 첫 동기화 시 자동으로 Supabase에 업로드하고, 새 PC/빈 DB에서는 Supabase의 단어를 그대로 복원한다.
   - 기존 `VocabStore` 규칙(`manual_edited` 보호, `[핵심]/[문맥]/[한자]` 구조화 설명 보호, `context` 중복 제거 최대 3개 누적, `seen_count` 증가)을 유지한다.
4. **무의존성 경량 구현**: Python 표준 라이브러리(`urllib.request`)만 사용해 `requirements.txt`와 PyInstaller(`build.spec`) 패키징 리스크를 0으로 유지한다.
5. **명확한 DB 스키마 산출물**: Supabase SQL Editor에 1회 실행할 수 있는 멱등 SQL 스크립트(`supabase/schema.sql`)를 제공한다.
6. **UI 가시성 및 제어**: 단어장 창(`ReviewWindow`)에 수동 `Supabase 동기화` 버튼과 동기화 상태/오류 피드백을 제공한다.

### 비목표 (Non-Goals)
- 분리된 별도 단어장 앱(모바일/웹/독립 데스크톱 앱) 구현 자체 (후속 프로젝트).
- `screen-translater` 내 다중 사용자 회원가입/로그인/로그아웃/계정 전환 UI 구축 (개인용 `.env` 설정 기반).
- Supabase Realtime(WebSocket) 실시간 구독.
- `llm_cache.db`(캡처 OCR/번역 캐시) 또는 앱 핫키·Anki 설정의 클라우드 동기화.

### 금지 사항 (Anti-Goals)
- 캡처·오버레이 표시·단어 저장 UI가 네트워크 지연이나 Supabase 장애로 멈추거나 실패하는 것.
- PC에서 단어를 재저장하거나 AI 정제할 때, 별도 앱에서 진행한 SRS 복습 기록(`srs_due`, `srs_interval`, `srs_ease`, `srs_reps`, `srs_lapses`)이나 수동 편집(`manual_edited`)이 덮어써지는 것.
- 첫 동기화 또는 스키마 마이그레이션 중 기존 로컬 단어가 유실되는 것.
- `service_role` 키를 클라이언트에 노출하거나 RLS를 생략하는 것.
- 헤드리스 테스트(`QT_QPA_PLATFORM=offscreen`), Windows SQLite 파일 잠금 해제(`store.close()`), `main.py --selftest`가 깨지는 것.

---

## 3. 제약 조건 (Constraints)

- **실행 환경**: Windows 10/11, Python 3.11 (`.venv\Scripts\python.exe`), PySide6, PyInstaller `onedir` (`build.spec`).
- **의존성**: 외부 HTTP/Supabase SDK 패키지를 추가하지 않고 Python 표준 라이브러리(`urllib.request`, `json`, `sqlite3`, `threading`, `datetime`)만 사용한다.
- **Qt 스레드 안전성**: 백그라운드 동기화 스레드는 PySide6 위젯을 직접 조작하지 않고, `ReviewWindow`의 Qt `Signal`을 통해 GUI 스레드에 상태·리로드 요청을 전달한다.
- **SQLite 동시성 및 멱등성**: 모든 DB 접근은 `VocabStore._lock`(`RLock`) 안에서 수행하며, 스키마 변경은 `_migrate()`의 `PRAGMA user_version` 기반 멱등 마이그레이션으로 처리한다.
- **배포/보안 경로**: `sys.frozen` 실행 환경에서도 `.env`는 `ROOT`, 사용자 DB와 인증 세션 캐시(`supabase_session.json`)는 `APP_DIR` (`~/.screen-translater`) 경로 규칙을 따른다. 실제 키·비밀번호·토큰은 절대 커밋하거나 로그에 출력하지 않는다.

---

## 4. 검토한 접근 방식 (Approaches)

### A안. 로컬 우선 + 무의존성 REST 백그라운드 실시간성 동기화 *(선택됨)*
- `VocabStore`(SQLite)에 동기화 메타 컬럼(`updated_at`, `srs_updated_at`, `starred_updated_at`, `meta_updated_at`, `deleted_at`, `reset_at`, `dirty`)과 `sync_meta` 테이블을 추가하고, `review/supabase_sync.py`가 `urllib.request`로 Supabase Auth(`/auth/v1/token`) 및 PostgREST(`/rest/v1/saved_words`)를 직접 호출한다.
- 로컬 변경 시 즉시 SQLite에 기록 후 백그라운드 디바운스(기본 2초)로 양방향 동기화(`Pull → Merge → Push`)를 실행하고, 앱 시작·단어장 창 열기·수동 버튼 클릭 시에도 동일한 양방향 동기화를 실행한다. *(설계자 결정: push 전용 대신 항상 Pull→Merge→Push로 실행해, 별도 앱의 복습/수동 편집 직후 PC 재저장·자동 정제가 원격을 덮어쓰지 않도록 보호한다.)*
- **트레이드오프**: 외부 의존성 0개로 PyInstaller 빌드 안정성과 단위 테스트 용이성이 가장 높으며, PC 저장 직후 별도 앱에서 바로 확인 가능하다. 단, Auth 토큰 갱신과 PostgREST 호출을 직접 구현해야 한다(단일 테이블이라 범위가 작음).

### B안. 로컬 우선 + 공식 `supabase-py` SDK 기반 백그라운드 동기화 *(미선택)*
- 통신 계층만 공식 `supabase` Python 패키지로 구현.
- **트레이드오프**: SDK 추상화와 Realtime 확장은 유리하지만, `httpx`/`gotrue`/`postgrest`/`realtime`/`pydantic` 등 다수 의존성이 추가되어 Windows PyInstaller `build.spec` 번들링 리스크와 용량이 크게 증가한다.

### C안. 로컬 우선 + 무의존성 REST, 수동/생명주기 일괄 동기화 전용 *(미선택)*
- 저장/복습 시 자동 디바운스 push 없이 앱 시작·단어장 열기·수동 버튼·종료 시에만 일괄 동기화.
- **트레이드오프**: 백그라운드 동시성은 단순하지만, 게임 중 단어를 저장한 직후 별도 앱에서 바로 이어서 복습하려는 흐름과 어긋난다.

**선택 이유 (사용자 결정: A안)**: 기존 코드베이스의 `urllib.request` 패턴 및 PyInstaller 배포 특성과 가장 잘 맞고, 오프라인 안전성과 준실시간 동기화 경험을 동시에 만족한다.

---

## 5. 상세 설계 (Detailed Design)

### 5.1 설정 및 인증 (`.env` / `config.py`)

#### 환경변수 (`.env.example` 및 `config.py` 추가)
- `SUPABASE_URL`: 프로젝트 URL (예: `https://<project-ref>.supabase.co`, 끝 슬래시 제거). 비어 있으면 Supabase 동기화 비활성화.
- `SUPABASE_ANON_KEY`: Supabase 프로젝트 `anon`(또는 `publishable`) 키.
- `SUPABASE_EMAIL`: 개인 계정 이메일 (Supabase Authentication에 등록된 계정).
- `SUPABASE_PASSWORD`: 개인 계정 비밀번호.
- `SUPABASE_SYNC_ENABLED`: 선택 불리언(기본 `true`). 위 4개 필수값이 모두 채워지고 `true`일 때만 활성화.
- `SUPABASE_SYNC_DEBOUNCE_SEC`: 로컬 변경 후 자동 push 대기 시간(초, 기본 `2.0`).
- `SUPABASE_TIMEOUT_SEC`: HTTP 요청 타임아웃(초, 기본 `15.0`).

#### URL 보안 검증 (설계자 결정)
- `SUPABASE_URL`은 기본적으로 `https://` 스킴만 허용한다(로컬 개발 테스트용 `http://127.0.0.1` 및 `http://localhost`만 예외 허용).

#### 인증 흐름 (`SupabaseAuthClient`)
- 세션 캐시 경로: `APP_DIR / "supabase_session.json"` (저장 필드: `supabase_url`, `email`, `user_id`, `access_token`, `refresh_token`, `expires_at`).
- 요청 전 토큰 확보 순서:
  1. 캐시된 세션이 현재 `(supabase_url, email)`과 일치하고 `expires_at`까지 60초 이상 여유가 있으면 `access_token` 재사용.
  2. `refresh_token`이 있으면 `POST {url}/auth/v1/token?grant_type=refresh_token`으로 갱신 시도.
  3. 캐시가 없거나 갱신 실패 시 `POST {url}/auth/v1/token?grant_type=password`로 이메일/비밀번호 로그인.
- PostgREST 호출에서 HTTP 401이 반환되면 세션을 1회 갱신/재로그인한 뒤 동일 요청을 최대 1회 재시도한다. 여전히 401이면 인증 오류로 실패 처리하고 무한 재시도하지 않는다.
- 세션 파일 저장은 원자적 쓰기(`_atomic_write_text` 패턴)로 손상을 방지한다.

---

### 5.2 Supabase Postgres 스키마 (`supabase/schema.sql`)

Supabase SQL Editor에 1회 실행하는 멱등 스크립트로 제공한다. 향후 별도 단어장 앱도 이 스키마를 직접 사용한다.

```sql
CREATE TABLE IF NOT EXISTS public.saved_words (
  id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id           UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  lemma             TEXT NOT NULL,
  surface           TEXT NOT NULL DEFAULT '',
  reading           TEXT NOT NULL DEFAULT '',
  pos               TEXT NOT NULL DEFAULT '',
  gloss             TEXT NOT NULL DEFAULT '',
  explanation       TEXT NOT NULL DEFAULT '',
  context           TEXT NOT NULL DEFAULT '',
  seen_count        INTEGER NOT NULL DEFAULT 1,
  first_seen        TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen         TIMESTAMPTZ NOT NULL DEFAULT now(),
  starred           BOOLEAN NOT NULL DEFAULT false,
  srs_due           DATE,
  srs_interval      INTEGER NOT NULL DEFAULT 0,
  srs_ease          DOUBLE PRECISION NOT NULL DEFAULT 2.5,
  srs_reps          INTEGER NOT NULL DEFAULT 0,
  srs_lapses        INTEGER NOT NULL DEFAULT 0,
  jlpt              TEXT NOT NULL DEFAULT '',
  manual_edited     BOOLEAN NOT NULL DEFAULT false,
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  srs_updated_at     TIMESTAMPTZ,
  starred_updated_at TIMESTAMPTZ,
  meta_updated_at    TIMESTAMPTZ,
  deleted_at         TIMESTAMPTZ,
  reset_at           TIMESTAMPTZ,
  server_updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT saved_words_user_lemma_unique UNIQUE (user_id, lemma)
);
```

> **참고 (설계자 결정 — 단일 사용자 TOCTOU 트레이드오프)**: 향후 별도 앱과 공용으로 쓰는 스키마를 단순하게 유지하기 위해 별도 RPC/병합 트리거 없이 PostgREST `merge-duplicates` 업서트를 사용한다. 디바운스·수동 동기화 모두 `Pull → Merge → Push`로 동작하므로 일반 사용 시 원격 변경이 보호되며, 극히 짧은 Pull~Push 사이 동시 쓰기(TOCTOU)까지 서버 측에서 차단하는 병합 트리거/RPC는 필요 시 후속 작업으로 확장한다.

- **인덱스**:
  - `idx_saved_words_user_server_updated` ON `(user_id, server_updated_at, id)` — 증분 Pull 커서 조회 최적화.
  - `idx_saved_words_user_active` ON `(user_id, last_seen DESC) WHERE deleted_at IS NULL` — 별도 앱의 활성 단어장 조회 최적화.
  - `idx_saved_words_user_due` ON `(user_id, srs_due) WHERE deleted_at IS NULL` — 별도 앱의 오늘 복습 대상 조회 최적화.
- **서버 타임스탬프 트리거**:
  - `BEFORE INSERT OR UPDATE` 트리거가 항상 `NEW.server_updated_at := clock_timestamp();`를 설정한다.
  - 클라이언트 시계 오차나 오프라인 편집 뒤 지연 push가 발생해도, 다른 기기가 `server_updated_at` 기준으로 증분 Pull할 때 변경분을 놓치지 않는다.
- **RLS (Row Level Security)**:
  - `ALTER TABLE public.saved_words ENABLE ROW LEVEL SECURITY;`
  - `SELECT`, `INSERT`, `UPDATE`, `DELETE` 각각에 대해 `auth.uid() = user_id` (`INSERT`/`UPDATE`는 `WITH CHECK (auth.uid() = user_id)`) 정책 생성.

---

### 5.3 로컬 SQLite 스키마 마이그레이션 (`review/store.py`)

- `_SCHEMA_VERSION`을 `2`에서 `3`으로 상향한다. (기존 v1→v2 `manual_edited` 보호 백필 로직은 그대로 유지한다.)
- `saved_words`에 7개 컬럼 추가 (멱등 `ALTER TABLE`):
  - `updated_at TEXT` — 행 마지막 변경 시각(UTC ISO-8601 밀리초 문자열 `YYYY-MM-DDTHH:MM:SS.sssZ`).
  - `srs_updated_at TEXT` — SRS 필드(`srs_due`, `srs_interval`, `srs_ease`, `srs_reps`, `srs_lapses`) 마지막 변경 시각(UTC ISO-8601, 미복습 신규 단어는 `NULL`).
  - `starred_updated_at TEXT` — `starred` 마지막 변경 시각(UTC ISO-8601, 미변경 시 `NULL`). *(설계자 결정)*
  - `meta_updated_at TEXT` — 메타데이터(`surface`, `reading`, `pos`, `gloss`, `jlpt`, `explanation`, `manual_edited`) 마지막 변경 시각(UTC ISO-8601). *(설계자 결정)*
  - `deleted_at TEXT` — Soft delete 시각(UTC ISO-8601, 활성 단어는 `NULL`).
  - `reset_at TEXT` — Soft delete 후 재저장(Resurrection) 세대 시각(UTC ISO-8601, 일반 신규/활성 단어는 `NULL`). *(설계자 결정)*
  - `dirty INTEGER DEFAULT 1` — 미전송 로컬 변경 여부(`1` = push 필요, `0` = 동기화 완료).
- **타임존 경계 규칙 (설계자 결정)**: `first_seen`과 `last_seen`은 기존 로컬 SQLite 호환(`ORDER BY last_seen DESC`, `export_csv()`, 기존 단위 테스트)을 위해 naive 로컬 ISO 문자열 그대로 유지하고, `review/supabase_sync.py`의 Pull/Push 직렬화 경계에서만 로컬 타임존↔UTC `TIMESTAMPTZ`로 변환한다.
- v2 → v3 마이그레이션 백필 규칙:
  - 모든 기존 행에 대해 `updated_at`이 비어 있으면 `last_seen` 또는 `first_seen`을 로컬→UTC ISO로 변환(변환 불가/빈 값이면 현재 UTC)해 채우고, `dirty = 1`로 설정해 첫 동기화 시 기존 로컬 단어가 Supabase로 업로드되게 한다.
  - 기존 행의 `meta_updated_at`은 `updated_at`으로 채우고, `starred = 1`인 기존 행만 `starred_updated_at = updated_at`(아니면 `NULL`)으로 채운다.
  - 이미 SRS 진행 이력이 있는 행(`srs_due IS NOT NULL OR COALESCE(srs_reps, 0) > 0 OR COALESCE(srs_lapses, 0) > 0`)은 `srs_updated_at = updated_at`으로 채우고, 신규 미복습 행은 `srs_updated_at = NULL`로 둔다.
  - `deleted_at`과 `reset_at`은 `NULL`로 둔다.
- 동기화 메타 테이블 추가:
  ```sql
  CREATE TABLE IF NOT EXISTS sync_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
  );
  ```
  - 저장 키: `last_pulled_at` (증분 Pull 워터마크, `server_updated_at`), `last_synced_user_id` (계정 불일치 방지용).

#### Soft Delete 및 재저장(Resurrection) 규칙
- `delete(row_id)`는 물리 삭제(`DELETE FROM`) 대신 `deleted_at = now_utc, updated_at = now_utc, dirty = 1`로 갱신한다.
- 모든 활성 조회 메서드(`all`, `search`, `count`, `due_cards`, `due_count`, `get_saved_lemmas`, `has_lemma`, `get_by_id`, `get_by_lemma`, `get_unrefined_words`, `get_study_stats`, `export_csv`, `export_anki_tsv`, `sync_ankiconnect`)는 `deleted_at IS NULL` 조건을 적용한다.
- `update_word`, `update_refined`, `update_refined_by_lemma`, `update_refined_if_unchanged`, `set_star`, `update_srs`는 모두 `deleted_at IS NULL`인 행에만 적용되며, `updated_at = now_utc, dirty = 1`을 기록한다.
  - 도메인별 타임스탬프 갱신: `update_srs`만 `srs_updated_at = now_utc`, `set_star`만 `starred_updated_at = now_utc`, `update_word`/`update_refined*`는 메타/설명 변경 시 `meta_updated_at = now_utc`를 기록한다.
  - 활성 단어에 대한 `save(e)` 재조우 시에는 `seen_count`, `last_seen`, `context`, `updated_at`, `dirty = 1`을 갱신하되, `srs_updated_at`과 `starred_updated_at`은 건드리지 않는다. `meta_updated_at`은 기존에 비어 있던 `gloss`/`reading`/`jlpt`를 채우거나 `explanation`이 실제로 바뀐 경우에만 갱신한다. *(설계자 결정: PC 재조우가 별도 앱의 별표/읽기/JLPT 수정을 되돌리지 않도록 보호.)*
- **삭제된 단어 재저장(Resurrection)**: `save(e)` 호출 시 동일 `lemma`의 행이 `deleted_at IS NOT NULL` 상태로 존재하면, 기존 삭제 행의 SRS·별표·수동편집·예문을 이어받지 않고 **신규 단어로 부활**시키며 **`reset_at = now_utc`**를 기록한다 (`deleted_at = NULL`, `seen_count = 1`, `starred = 0`, `starred_updated_at = NULL`, `manual_edited = 0`, `srs_due = NULL`, `srs_interval = 0`, `srs_ease = 2.5`, `srs_reps = 0`, `srs_lapses = 0`, `srs_updated_at = NULL`, 새 `surface/reading/pos/gloss/explanation/context/jlpt`, `meta_updated_at = now_utc`, `first_seen = now`, `last_seen = now`, `updated_at = now_utc`, `dirty = 1`). *(설계자 결정: 오프라인 삭제→재저장 뒤 Pull 시 원격의 이전 세대 행이 부활한 단어에 섞이지 않도록 세대 타임스탬프를 남긴다.)*
- **변경 알림 훅**: `VocabStore.set_change_listener(cb)`를 두고, 로컬 쓰기 커밋 직후 **`self._lock` 밖에서** 콜백을 호출해 데드락 없이 디바운스 push를 예약한다.

---

### 5.4 양방향 동기화 및 충돌 병합 알고리즘 (`review/supabase_sync.py`)

#### 전체 동기화 사이클 (`sync_now`): **계정 확인 → Pull → Merge → Push**
1. **직렬화 락**: `SupabaseSyncManager` 내부 락으로 동시 실행을 방지한다(이미 동기화 중이면 중복 요청을 병합하거나 건너뜀).
2. **인증 및 계정 가드**:
   - `SupabaseAuthClient.ensure_session()`으로 유효한 `access_token`과 `user_id`를 확보한다.
   - `sync_meta.last_synced_user_id`가 존재하고 현재 `user_id`와 다르면, 타 계정에 기존 단어가 섞이는 것을 막기 위해 동기화를 중단하고 명확한 오류 메시지를 반환한다.
3. **Pull (증분 조회)**:
   - `last_pulled_at`이 비어 있으면 전체 조회(최초 동기화), 있으면 `server_updated_at > last_pulled_at` 조건으로 조회한다. (동일 밀리초 경계 누락 방지를 위해 `server_updated_at >= last_pulled_at`로 조회하고 멱등 병합하거나 `(server_updated_at, id)` 페이지네이션 사용 — 구현 세부사항은 빌더 판단).
   - 페이지 단위(예: 500건씩)로 `ORDER BY server_updated_at ASC, id ASC`로 끝까지 가져온다.
   - 가져온 원격 행을 `VocabStore.apply_remote_rows(rows)`로 로컬 DB에 트랜잭션 병합한다:
     - 로컬에 없는 `lemma`: 삽입 (`dirty = 0`).
     - 로컬에 있고 `dirty == 0`: 원격 값으로 갱신 (`dirty = 0`).
     - 로컬에 있고 `dirty == 1`: 아래 **필드 단위 병합 규칙**을 적용하고 `dirty = 1` 유지(병합 결과를 다음 Push 단계에서 서버에 반영).
   - Pull에서 확인한 최대 `server_updated_at`으로 `sync_meta.last_pulled_at`을 갱신한다. (**중요**: Push 응답의 `server_updated_at`으로는 `last_pulled_at`을 앞당기지 않는다 — 그 사이 다른 기기가 쓴 행을 건너뛰는 버그 방지.)
4. **Push (변경분 업로드)**:
   - `VocabStore.get_dirty_rows()`로 `dirty = 1` 행을 조회한다(soft-deleted 행 포함).
   - 각 행의 `(lemma, updated_at, srs_updated_at, starred_updated_at, meta_updated_at, reset_at)` 스냅샷을 기록한 뒤, 배치(예: 100건씩)로 `POST /rest/v1/saved_words?on_conflict=user_id,lemma` (`Prefer: resolution=merge-duplicates,return=minimal`) 업서트한다.
   - 업서트 성공 시 `VocabStore.mark_rows_synced(snapshots)`를 호출하되, **HTTP 전송 도중 로컬에서 다시 수정된 행**(스냅샷의 타임스탬프 중 하나라도 달라진 행)은 `dirty = 1`을 유지해 다음 디바운스 주기에 재전송한다.
   - `sync_meta.last_synced_user_id`가 비어 있었으면 현재 `user_id`를 기록한다.

#### 필드 단위 충돌 병합 규칙 (로컬 `dirty = 1` 행과 원격 행이 동시에 변경된 경우)
모든 타임스탬프 비교는 UTC ISO-8601 파싱 기준으로 수행한다.

0. **세대 초기화(`reset_at`) 우선 비교 (설계자 결정)**:
   - `local.reset_at`과 `remote.reset_at` 중 더 최신인 값이 존재하고 상대 행의 `updated_at`보다 크거나 같으며(즉, 상대 행이 그 재저장/부활 이전 세대 데이터라면), 필드별 병합을 건너뛰고 최신 세대 행 전체를 그대로 채택한다. (오프라인에서 삭제→재저장한 새 단어가 원격의 이전 세대 SRS·별표·수동편집·예문을 물려받지 않도록 보장.)
1. **삭제 vs 활성 상태**:
   - `local.updated_at` vs `remote.updated_at` 중 최신 쪽의 활성/삭제 상태를 따른다.
   - 최신 쪽이 삭제(`deleted_at IS NOT NULL`)이면 `deleted_at`과 `updated_at`을 최신 쪽으로 확정한다.
   - 최신 쪽이 활성이고 상대가 삭제 상태이면(삭제 후 재저장·부활), 최신 활성 쪽의 전체 필드를 채택한다.
2. **양쪽 모두 활성 상태인 경우 — 도메인별 병합**:
   - **누적 필드**:
     - `seen_count`: `max(local.seen_count, remote.seen_count)`
     - `context`: `_merge_contexts(newer.context, older.context, limit=3)` (중복 제거 최대 3줄)
     - `first_seen`: 비어 있지 않은 값 중 더 이른 시각 (UTC 비교, 로컬 SQLite에는 로컬 naive 형식으로 저장)
     - `last_seen`: 비어 있지 않은 값 중 더 늦은 시각 (UTC 비교, 로컬 SQLite에는 로컬 naive 형식으로 저장)
   - **SRS 도메인 (`srs_due`, `srs_interval`, `srs_ease`, `srs_reps`, `srs_lapses`, `srs_updated_at`)**:
     - `local.srs_updated_at`과 `remote.srs_updated_at`을 비교해 더 최신인 쪽의 SRS 필드 전체를 채택한다(`NULL`은 가장 오래된 것으로 취급; 둘 다 `NULL`이면 `srs_reps > 0` 또는 `srs_due IS NOT NULL`인 쪽 우선).
     - 따라서 PC에서 단어를 재저장(`save()`)해도 `srs_updated_at`이 갱신되지 않으므로, 별도 앱의 최신 SRS 복습 기록을 덮어쓰지 않는다.
   - **별표 도메인 (`starred`, `starred_updated_at`) (설계자 결정)**:
     - `local.starred_updated_at`과 `remote.starred_updated_at`을 비교해 더 최신인 쪽의 `starred` 값을 채택한다(`NULL`은 가장 오래된 것으로 취급; 둘 다 `NULL`이면 `starred = 1` 우선).
   - **설명(`explanation`) 및 `manual_edited` 보호**:
     - 한쪽만 `manual_edited = 1`이면 수동 편집된 쪽의 `explanation`과 `manual_edited = 1`을 보존한다.
     - 양쪽 모두 `manual_edited = 1`이면 `meta_updated_at`(비어 있으면 `updated_at`)이 최신인 쪽을 채택한다.
     - 양쪽 모두 `manual_edited = 0`이면, 한쪽만 구조화 설명(`[핵심]`/`[문맥]`/`[한자]`)일 때 구조화 설명을 우선하고, 둘 다 구조화이거나 둘 다 비구조화면 `meta_updated_at`(비어 있으면 `updated_at`) 최신 쪽을 채택한다.
   - **나머지 메타 필드 (`surface`, `reading`, `pos`, `gloss`, `jlpt`)**:
     - `meta_updated_at`(비어 있으면 `updated_at`)이 최신인 쪽을 우선하되, 문자열 필드가 최신 쪽에서 비어 있으면 상대 쪽의 비어 있지 않은 값으로 보완한다.
   - 병합 결과의 `updated_at`은 `max(local.updated_at, remote.updated_at)`, `reset_at`은 `max(local.reset_at, remote.reset_at)`(존재 시)로 둔다.

---

### 5.5 앱 생명주기 및 UI 연동 (`main.py`, `review/view.py`)

- **앱 시작 (`main.py`)**:
  - `config.is_supabase_configured()`가 참이면 `SupabaseSyncManager(vocab, config)`를 생성하고 `vocab.set_change_listener(sync_manager.schedule_sync)`를 연결한다. *(변경 발생 후 기본 2초 디바운스로 양방향 `sync_now()` 실행 — push 전용 아님.)*
  - 시작 콘솔 로그에 `Supabase:O` / `Supabase:X` 상태를 표시한다(민감 정보 미출력).
  - UI를 막지 않고 백그라운드에서 초기 양방향 동기화(`sync_async()`)를 1회 시작한다.
- **오버레이 (`ui/overlay.py`)**:
  - 기존 `VocabStore` 호출(`save`, `update_refined_if_unchanged`, `get_saved_lemmas`, `has_lemma`)을 그대로 유지한다. `VocabStore` 변경 리스너가 자동으로 디바운스 push를 트리거하므로 오버레이 코드는 네트워크에 전혀 의존하지 않는다.
- **단어장 창 (`review/view.py`)**:
  - `ReviewWindow.__init__(self, vocab, explainer=None, sync_manager=None)` (기본값 `None`으로 기존 호출부·테스트 100% 호환).
  - 상단 바에 `Supabase 동기화` 버튼 추가(`AnkiConnect 동기화` 옆).
    - `sync_manager`가 설정된 경우 클릭 시 백그라운드 `sync_now()` 실행, 진행 중 버튼 비활성화 및 상태 라벨(`Supabase 동기화 중…`) 표시.
    - 미설정인 경우 버튼 비활성화 또는 클릭 시 `.env` 설정 안내 표시.
  - Qt 시그널(`_supabase_sync_finished = Signal(str, bool)`)로 완료 결과(성공 시 `pulled/pushed` 건수, 실패 시 간결한 오류 원인)를 GUI 스레드에 전달하고, 원격에서 반영된 변경(`pulled > 0`)이 있으면 `reload()`를 호출해 카드 목록을 갱신한다.
  - 단어장 창을 열 때(`open_review` 또는 창 표시 시) `sync_manager`가 있으면 비동기 양방향 동기화를 1회 트리거해 별도 앱의 최신 변경을 반영한다.
- **앱 종료 (`main.py` `_shutdown_resources`)**:
  - `vocab.close()` 직전에 `sync_manager.stop(flush=True, timeout_sec=3.0)`을 호출해 대기 중인 `dirty` 변경이 있으면 최대 3초 내에서 전송을 시도하고 깔끔하게 종료한다.
- **자체 점검 (`main.py --selftest`)**:
  - 오프라인 실행 가능성을 유지하기 위해 네트워크 요청 없이 `Supabase 설정 여부`와 `VocabStore` v3 마이그레이션 정상 동작만 확인해 출력한다.

---

## 6. 빌더에게 위임하는 사항 (Left to the Builder)

- `supabase_sync.py` 내부 클래스/함수 세부 시그니처, JSON 직렬화 헬퍼, 재시도/백오프 세부 구현.
- `server_updated_at` 커서 페이지네이션 세부 방식(`gte` + 중복 멱등 처리 vs `(server_updated_at, id)` 키셋 페이징).
- 기존 단위 테스트 중 `store.delete()` 이후 raw SQL로 `saved_words` 행 수를 직접 검사하는 테스트가 있는지 확인하고, soft delete 규약에 맞춰 테스트 호환성 검증.
- 단위 테스트 설계: `urllib.request.urlopen` 모킹 기반으로 오프라인 상태에서 Auth 로그인/토큰 갱신/401 재시도, v2→v3 마이그레이션, soft delete & resurrection, SRS 보호 병합, `manual_edited` 보호 병합, 계정 불일치 가드, 동시 수정 시 `dirty` 유지, `ReviewWindow` 시그널 연동을 모두 검증.
- `README.md` 및 `.env.example`의 Supabase 설정 가이드 문구 작성.
