# 단어장 `explanation`(LLM 설명) 제거 및 사전식 단어장 재설계 보고서

> [!NOTE]
> **작성일**: 2026-12-26  
> **작성 기준 커밋**: `361500d` (`Merge branch 'feat/gpt-only-luna-default' into main`)  
> **상태**: 사용자 요구사항 최종 확정 (**백지 DB 기준 · B+ 하이브리드 사전 뜻 · 2개 이상만 `1. 2. 3.` 표기**)  
> **대상 범위**: [review/store.py](../review/store.py), [review/card.py](../review/card.py), [review/view.py](../review/view.py), [review/study.py](../review/study.py), [review/supabase_sync.py](../review/supabase_sync.py), [supabase/schema.sql](../supabase/schema.sql), [dictionary/lookup.py](../dictionary/lookup.py), [ui/overlay.py](../ui/overlay.py), [llm/backend.py](../llm/backend.py), [morph/tokenizer.py](../morph/tokenizer.py), [main.py](../main.py), 문서 및 테스트 스위트(25개 파일, 268건).

---

## 요약 (Executive Summary)

확정된 제품 원칙에 따라 단어장(`saved_words`)에서 **`explanation`(LLM 문맥 설명)과 AI 일괄 정제 파이프라인을 완전히 제거**하고, 깔끔한 **6항목 사전식 단어장 + B+ 하이브리드 사전 뜻(`JMdict` 공식 sense 순서 + GPT 단건 한국어화, 2개 이상만 `1. 2. 3.`) + 오버레이 이원 조회(DB 사전 뜻 + LLM 맥락 뜻)** 구조로 전환한다.

| 확정 원칙 | 설계 반영 내용 |
|---|---|
| **1. 단어장 저장 6항목** | **사전식 단어**(`lemma`, `reading`, `pos`, `surface`), **단어 뜻**(`gloss`), **한자풀이**(`kanji`), **예문**(`context`), **예문 뜻**(`context_translation`), **JLPT 급**(`jlpt`).<br>`explanation`, `manual_edited`, `refine_policy_updated_at` 및 단어장 AI 정제 파이프라인 전면 삭제. |
| **2. B+ 사전 뜻 생성 및 표기** | 미등록 칩 클릭 시 로컬 `JMdict` 공식 sense 순서(1~5순위)를 힌트로 삼아 GPT 단건 호출(`lookup_dict_meanings`, Strict JSON `senses[]`)로 한국어 사전 뜻 생성(`dict_v1:{j\|g}:{lemma}\|{reading}\|{pos}` 영속 캐시, `jamdict.db` 미설치·미등재어는 순수 GPT 폴백).<br>**뜻 1개는 번호 생략**, **2~3개일 때만 `1. / 2. / 3.` 줄바꿈 포맷**으로 저장·표시. |
| **3. 중복 불변 원칙** | 동일 `lemma`가 활성 상태(`deleted_at IS NULL`)로 이미 존재하면 **예문·예문 뜻을 포함한 어떤 컬럼도 수정하지 않는다** (`VocabStore.save()` No-op + 오버레이 저장 버튼 비활성). |
| **4. 기등록 `★` 칩 이원 조회** | Supabase 동기화 포함 DB에 이미 저장된 단어는 오버레이 칩에 `★` 표시. 해당 칩 클릭 시 **사전상 뜻(+ 한자풀이·JLPT)은 로컬 SQLite DB에서 0ms 즉시 조회**하고, **현재 문장의 맥락상 뜻만 LLM에 요청**(화면 표시 전용, DB 미저장). |
| **5. 백지 DB 클린 전환** | 현재 Supabase와 로컬 `userdata.db` 모두 **단어 0건(백지상태)**이므로 구 `explanation` 이관이나 무중단 다단계 호환 없이 클린 스키마(SQLite v5 + 신규 `supabase/schema.sql`)로 즉시 전환 가능. |

### 부수적 개선 효과
- [docs/TODO.md](TODO.md) 미해결 결함 2건 — **`ST-050` (P2, `merge_word_rows` 정제 정책 덮어쓰기)**과 **`ST-051` (P3, Supabase 정제 테스트 Qt 의존성)** — 이 설계적으로 완전 소멸한다.
- 단어장 패키지(`review/*`)가 `llm` 패키지로부터 **완전 분리(0 coupling)** 된다.
- 캡처 원샷 JSON에 사전 뜻 배열을 싣지 않아 **화면 번역 속도를 가볍게 유지**하면서, 사용자가 관심 있는 신규 단어에만 집중해 실제 사전 수준의 빈도순 의미 구분을 얻는다.

---

## 1. 목표 아키텍처 및 데이터 흐름

```mermaid
flowchart LR
    CAP["화면 캡처\n(Alt+C / Alt+R / W)"] --> OS["OpenAIExplainer 원샷\n(원문 + 번역 + 단어별 s/l/lr/r/p/m/j)"]
    OS --> OV["Overlay 칩 표시\n(로컬 DB get_saved_lemmas로 ★ 판별)"]
    SB[("Supabase\nsaved_words")] <-->|"양방향 동기화\n(시작/단어장/변경 시)"| DB[("로컬 SQLite\nuserdata.db v5")]
    DB -->|"★ 배지 갱신"| OV

    OV -->|"기등록 ★ 칩 클릭"| HIT_DB["DB 즉시 조회 (0ms)\n(사전상 뜻 gloss + 한자풀이 kanji + JLPT)"]
    OV -->|"기등록 ★ 칩 클릭"| HIT_LLM["LLM 맥락 요청\n(explain_context: 현재 문장 맥락 뜻만,\n오버레이 표시 전용 · DB 미저장)"]

    OV -->|"미등록 칩 클릭"| NEW_DICT["B+ 사전 뜻 조회\nGUI: JMdict 공식 sense 힌트 (1~3ms)\n워커: lookup_dict_meanings + 영속 캐시\n→ format_dict_senses (2개 이상만 1. 2. 3.)"]
    NEW_DICT -->|"사용자가 S 저장"| NEW_SAVE["VocabStore.save\n(사전식 단어·단어 뜻·한자풀이·예문·예문 뜻·JLPT)\n동일 lemma 활성 행 존재 시 완전 불변(No-op)"]
    NEW_SAVE --> DB

    DB --> VIEW["ReviewWindow / WordCardWidget\n(llm 무의존 · 6항목 카드 & 수동 편집)"]
    DB --> STUDY["ReviewSession\n(일→한 / 빈칸 / 한→일 복습)"]
```

### 단어장 6개 저장 항목의 데이터 출처 매트릭스

| 저장 항목 | DB 컬럼 | 1차 출처 | 보조 출처 / 폴백 |
|---|---|---|---|
| **사전식 단어** | `lemma`, `reading`, `pos`, `surface` | 원샷 `l`(기본형), `lr`(기본형 히라가나 읽기), `p`(품사), `s`(표면형) | 로컬 `fugashi` `tokenize(lemma)`로 기본형 읽기 보완 (`backfill_morph_readings` 확장) |
| **단어 뜻 (사전상 뜻)** | `gloss` | **B+ 단건 조회**: [dictionary/lookup.py](../dictionary/lookup.py) `lookup_word_senses()`(JMdict 공식 sense 순서 힌트) → [llm/backend.py](../llm/backend.py) `lookup_dict_meanings()` → `format_dict_senses()` (`dict_v1:` 영속 캐시) | `jamdict.db` 미설치·미등재어(속어/신조어/`連語`)는 JMdict 힌트 없이 순수 GPT 사전 조회 폴백; 오프라인/API 오류 시 `""` 저장 후 편집창 수동 입력 |
| **한자풀이** | `kanji` | 오프라인 [dictionary/lookup.py](../dictionary/lookup.py) `kanji_breakdown(lemma)` (`hanja_kr.json` 한국어 훈음 + `KANJIDIC2` 음독·훈독, **0ms**) | 한자 없는 단어는 `""`. `jamdict.db` 미설치 시에도 내장 `hanja_kr.json` 훈음 자동 저장 |
| **예문** | `context` | 현재 캡처된 원문 `self._sentence` (단일 문장, 재조우 시 누적·덮어쓰기 금지) | 동일 |
| **예문 뜻** | `context_translation` | 원샷 문장 번역 `self._trans_cache[self._sentence]` (**0ms**) | 원샷 미사용으로 번역이 비어 있으면 사용자가 `T`로 번역한 캐시 사용, 없으면 `""` 저장(편집창 수정 가능) |
| **JLPT 급** | `jlpt` | 원샷 `j` (`N1`~`N5` 또는 `기타`) | 미분류 시 `""`(필터상 `기타` 탭 포함, `WordEditDialog`에서 수동 지정 가능) |

### `gloss` 저장·표시 포맷 예시 (2개 이상만 번호 표기)

- **단의어 (의미 1개)**: 번호 생략
  ```text
  고양이
  ```
  ```text
  배신, 배반
  ```
- **다의어 (의미 2~3개, 사용 빈도순)**: `1. 2. 3.` 줄바꿈 저장
  ```text
  1. 걸다, 매달다
  2. (시간·돈을) 들이다
  3. (전화·말을) 걸다
  ```
- 일반 `TEXT` 컬럼(`gloss`)에 그대로 저장하므로 `WordEditDialog` 수동 편집, SQL `LIKE` 검색, CSV 내보내기, Anki TSV/AnkiConnect(`\n` → `<br>` 자동 변환), 향후 별도 단어장 앱(Supabase)과 별도 파서 없이 즉시 호환된다.

---

## 2. 신규 데이터 모델 (SQLite v5 & Supabase 클린 스키마)

### 2.1 컬럼 변경 대조표 (`saved_words`)

| 구분 | 컬럼명 | SQLite 타입 | Supabase Postgres 타입 | 비고 |
|---|---|---|---|---|
| **삭제** | `explanation` | ~~`TEXT`~~ | ~~`TEXT`~~ | **완전 제거** (LLM 문맥 설명 저장 중단) |
| **삭제** | `manual_edited` | ~~`INTEGER`~~ | ~~`BOOLEAN`~~ | **완전 제거** (AI 정제 보호 목적 소멸) |
| **삭제** | `refine_policy_updated_at` | ~~`TEXT`~~ | ~~`TIMESTAMPTZ`~~ | **완전 제거** (`ST-050` 원인 소멸) |
| **신규** | `kanji` | `TEXT DEFAULT ''` | `TEXT NOT NULL DEFAULT ''` | 사전식 표제어 한자풀이 (`裏  속 리 · 音 リ · 訓 うら`) |
| **신규** | `context_translation` | `TEXT DEFAULT ''` | `TEXT NOT NULL DEFAULT ''` | 예문(`context`)의 한국어 번역 |
| **역할 명확화** | `lemma` | `TEXT UNIQUE` | `TEXT NOT NULL` | 사전식 표제어 (고유 키) |
| **역할 명확화** | `reading` | `TEXT` | `TEXT NOT NULL DEFAULT ''` | 사전식 단어 읽기(히라가나) |
| **역할 명확화** | `gloss` | `TEXT` | `TEXT NOT NULL DEFAULT ''` | B+ 사전식 한국어 단어 뜻 (1개는 단일 줄, 2~3개는 `1. 2. 3.`) |
| **역할 명확화** | `context` | `TEXT` | `TEXT NOT NULL DEFAULT ''` | 최초 저장 시점의 단일 일본어 예문 (중복 시 불변) |
| **유지** | `surface`, `pos`, `jlpt` | `TEXT` | `TEXT NOT NULL DEFAULT ''` | 최초 표면형, 품사, JLPT 등급(`N1`~`N5`/`기타`) |
| **유지** | `seen_count`, `first_seen`, `last_seen`, `starred` | 기존 동일 | 기존 동일 | 메타/별표 필드 |
| **유지** | `srs_due`, `srs_interval`, `srs_ease`, `srs_reps`, `srs_lapses` | 기존 동일 | 기존 동일 | SM-2 간격반복 필드 |
| **유지** | `updated_at`, `srs_updated_at`, `starred_updated_at`, `meta_updated_at`, `deleted_at`, `reset_at`, `last_pushed_revision`, `dirty` | 기존 동일 | `server_updated_at`, `server_revision` 포함 | 양방향 동기화 제어 컬럼 |

### 2.2 동기화 컬럼 상수 ([review/store.py](../review/store.py))

- `_SCHEMA_VERSION`: `4` → **`5`**
- `_SYNC_COLUMNS` (25 → **24컬럼**): `explanation`, `manual_edited`, `refine_policy_updated_at` 제거 / `kanji`, `context_translation` 추가.
- `_SYNC_TEXT_COLUMNS`: `("surface", "reading", "pos", "gloss", "kanji", "context", "context_translation", "jlpt")`
- `_SYNC_TS_COLUMNS`: `("updated_at", "srs_updated_at", "starred_updated_at", "meta_updated_at", "deleted_at", "reset_at")`
- `_SYNC_META_FILL_COLUMNS`: `("surface", "reading", "pos", "gloss", "kanji", "jlpt")`
- `Saved` 데이터클래스:
  ```python
  @dataclass
  class Saved:
      lemma: str
      surface: str = ""
      reading: str = ""
      pos: str = ""
      gloss: str = ""
      kanji: str = ""
      context: str = ""
      context_translation: str = ""
      jlpt: str = ""
  ```

### 2.3 백지 DB 클린 리셋 + 방어적 멱등 마이그레이션

현재 로컬 DB와 Supabase 모두 단어가 백지상태이므로, 실제 환경에서는 **완전 클린 초기화**가 가장 깔끔하고 안전하다. 동시에 단위 테스트와 빈 구버전 DB 파일 호환을 위해 `VocabStore._migrate()`도 v5로 안전하게 정비한다.

1. **로컬 SQLite `_migrate()`**:
   - 기존 `if user_version < 2:` 블록([review/store.py:572-590](../review/store.py#L572-L590))은 **반드시 삭제** (신규 DB `user_version == 0`에서 `explanation`/`manual_edited` 부재로 `OperationalError: no such column` 크래시 방지).
   - `kanji`, `context_translation`이 없으면 `ALTER TABLE saved_words ADD COLUMN` 추가.
   - `have & {"explanation", "manual_edited", "refine_policy_updated_at"}`가 감지되면 단일 트랜잭션 테이블 재구성(또는 `ALTER TABLE DROP COLUMN`)으로 3개 컬럼을 물리 제거한 뒤 `PRAGMA user_version = 5` 설정.
2. **Supabase 클린 재설치 SQL (백지상태 기준)**:
   ```sql
   -- Step 1: 기존 빈 테이블·시퀀스·트리거·함수 완전 초기화 (Supabase SQL Editor)
   BEGIN;
   DROP TABLE IF EXISTS public.saved_words CASCADE;
   DROP SEQUENCE IF EXISTS public.saved_words_server_revision_seq CASCADE;
   DROP FUNCTION IF EXISTS public.set_saved_words_server_updated_at() CASCADE;
   DROP FUNCTION IF EXISTS public.lock_saved_words_write() CASCADE;
   NOTIFY pgrst, 'reload schema';
   COMMIT;

   -- Step 2: 갱신된 supabase/schema.sql 전체 실행 (kanji, context_translation 포함 · 3개 컬럼 제거)
   ```
3. **로컬 파일 정리 (모든 연결 PC — 시퀀스 역전 및 구 LLM 캐시 방지)**:
   - `~/.screen-translater/userdata.db` (+ `-wal`, `-shm`) 삭제
   - `~/.screen-translater/supabase_session.json` 삭제
   - `~/.screen-translater/llm_cache.db` (+ `-wal`, `-shm`) 삭제 *(원샷 캐시에 `lr` 없는 구 JSON이 남지 않도록 함께 초기화)*

---

## 3. 중복 불변 원칙 & 동기화 충돌 병합 규칙

### 3.1 `VocabStore.save(e: Saved) -> bool`

> **핵심 계약**: 동일한 `lemma`가 활성 상태(`deleted_at IS NULL`)로 이미 존재하면 **예문(`context`), 예문 뜻(`context_translation`), 단어 뜻(`gloss`), 한자풀이(`kanji`), 읽기(`reading`), 품사(`pos`), JLPT(`jlpt`), `seen_count`, `last_seen`, `dirty`까지 아무것도 변경하지 않고 `False`를 반환한다.**

| 기존 DB 상태 (`WHERE lemma = ?`) | 동작 | 반환값 / 변경 알림 |
|---|---|---|
| **없음** | 신규 `INSERT` (`dirty = 1`, `updated_at = meta_updated_at = now_utc`) | `True` / `_notify_change()` 호출 |
| **존재 & `deleted_at IS NULL` (활성)** | **완전 No-op** (어떤 컬럼도 UPDATE하지 않음, 불필요한 Supabase Push도 0회) | `False` / `_notify_change()` 미호출 |
| **존재 & `deleted_at IS NOT NULL` (삭제됨)** | 신규 단어로 부활 (`deleted_at = NULL`, `reset_at = now_utc`, SRS·별표 초기화, 새 6항목 기록, `dirty = 1`) | `True` / `_notify_change()` 호출 |

- 기존 `_merge_contexts()`([review/store.py:224-236](../review/store.py#L224-L236))와 `overwrite_explanation` 인자([L630](../review/store.py#L630))는 **완전 삭제**한다.
- 기존 단어 수정은 단어장의 **`WordEditDialog` → `VocabStore.update_word()`** 명시적 편집 경로만 허용한다.

### 3.2 `merge_word_rows()` (Supabase 다기기 오프라인 충돌 병합)

1. **규칙 0 (`reset_at` 세대 우선)**, **규칙 1 (삭제 vs 활성)**, **SRS 도메인(`srs_updated_at`)**, **별표 도메인(`starred_updated_at`)**: 기존 설계 그대로 유지.
2. **`exp_winner` / `manual_edited` / `refine_policy_updated_at` 분기([review/store.py:493-514](../review/store.py#L493-L514))**: **전면 삭제** → [docs/TODO.md](TODO.md#L6) **`ST-050` 완전 소멸**.
3. **예문 쌍 `(context, context_translation)` 원자 병합**:
   - 기존 `_merge_contexts`처럼 두 기기의 예문을 `\n`으로 합치지 않는다(중복 시 예문 불변 원칙 + 예문/예문 뜻 1:1 짝 불일치 방지).
   - 명시적 편집으로 `meta_updated_at`이 다르면 `meta_newer`의 `(context, context_translation)` 쌍을 채택(최신 쪽 `context`가 비어 있을 때만 상대 쌍으로 보완).
   - 오프라인 동시 최초 저장이면 **`first_seen`이 더 이른 쪽**의 `(context, context_translation)` 쌍을 우선 보존.
4. **나머지 메타 필드 (`surface`, `reading`, `pos`, `gloss`, `kanji`, `jlpt`)**: `meta_newer` 우선, 빈 문자열일 때만 `meta_older`로 보완.

---

## 4. B+ 사전 뜻 조회 & 오버레이 이원 조회 UX 설계

### 4.1 B+ 하이브리드 사전 뜻 파이프라인 (`JMdict` 힌트 + GPT 단건 한국어화)

1. **Step 1 — `JMdict` 공식 sense 힌트 추출 ([dictionary/lookup.py](../dictionary/lookup.py), GUI 메인 스레드 1~3ms)**:
   - 신설 메서드: `Dictionary.lookup_word_senses(lemma: str, reading: str = "", pos: str = "", max_senses: int = 5) -> list[str]`
   - 와일드카드 방어: `jamdict.lookup()`이 `?`, `%`를 와일드카드로 해석하므로 해당 문자 포함 시 즉시 `[]` 또는 이스케이프/후필터링.
   - 다중 엔트리 점수화 선별 (`res.entries`에서 단일 최적 엔트리 결정):
     1. 표제어(`kanji_forms`/`kana_forms`) 완전 일치
     2. `reading`이 주어진 경우 `kana_forms` 일치(동형어 `開く(ひらく)` vs `開く(あく)` 정확 구분)
     3. `pos` 일치(`動詞`/`名詞`/`形容詞`/`形状詞`/`副詞` → JMdict `sense.pos` 키워드 매핑)
     4. JMdict 빈도 태그(`pri`: `ichi1`, `news1`, `spec1`, `gai1`, `nf01..`) 가중치
   - 선별된 단일 엔트리에서 고어/폐어(`arch`/`obs`)를 후순위로 밀고 상위 `max_senses`(4~5개) sense의 영문 gloss 묶음을 리스트로 반환. `jamdict.db` 미설치·미등재어면 `[]` 반환.
   - **스레드 안전성 계약**: `Jamdict(reuse_ctx=True)`는 메인 스레드에서 생성되므로 **반드시 GUI 스레드에서 `lookup_word_senses()`를 호출해 순수 `list[str]`만 워커 스레드에 넘긴다.**
2. **Step 2 — GPT 단건 한국어 사전 뜻 생성 ([llm/backend.py](../llm/backend.py), 백그라운드 워커)**:
   - 신설 메서드: `Explainer.lookup_dict_meanings(lemma: str, *, reading: str = "", pos: str = "", jmdict_senses: list[str] | None = None) -> str`
   - 캐시 키: `dict_v1:{'j' if jmdict_senses else 'g'}:{lemma}|{reading}|{pos}` (`PersistentLLMCache` + 메모리 `_text_cache`).
     - `j`/`g` 플래그를 키에 포함하므로 `jamdict.db`를 나중에 설치해도 JMdict 힌트 기반 고품질 사전 뜻으로 자동 갱신된다.
   - 호출 계약:
     - `DICT_MEANING_RESPONSE_FORMAT`: Strict JSON Schema `{"type": "object", "properties": {"senses": {"type": "array", "items": {"type": "string"}}}, "required": ["senses"], "additionalProperties": False}`
     - `temperature = 0.1`, `max_completion_tokens = 256`, `reasoning_effort = "none"`
     - 프롬프트 규칙: (1) 일본어·한국어만 사용(영어·로마자·강조 기호 절대 금지), (2) 일상 사용 빈도순 최대 3개, (3) `jmdict_senses`가 제공되면 해당 의미 구분·순서를 기준으로 자연스러운 한국어 사전 뜻으로 압축 정리, (4) 유의어(`배신`, `배반`)를 억지로 별도 번호로 쪼개지 말고 같은 의미면 쉼표로 한 항목에 묶기(단의어는 1개만 반환).
3. **Step 3 — 결정론적 번호 포매터 `format_dict_senses(senses, max_senses=3)`**:
   - 각 항목에 `strip_english_glosses()`, 앞번호(`1. `, `- `, `・`) 제거, 중복 제거, 최대 3개 절단 적용.
   - **`len == 0`** → `""`
   - **`len == 1`** → `cleaned[0]` (**번호 없음**)
   - **`len >= 2`** → `"\n".join(f"{i}. {s}" for i, s in enumerate(cleaned, 1))` (**`1. 2. 3.` 포맷**)

### 4.2 오버레이 칩 클릭 동작 비교 ([ui/overlay.py](../ui/overlay.py))

```mermaid
flowchart TD
    CLICK["사용자가 오버레이 단어 칩 클릭\n(lemma, current sentence)"] --> CHECK{"vocab.get_by_lemma(lemma)\n활성 행 존재? (★ 칩)"}

    CHECK -->|"YES (★ 기등록 단어)"| SAVED_UI["1) DB에서 0ms 즉시 로드·표시:\n   - 사전 뜻(_d_dict): row['gloss']\n   - 한자풀이(_d_kanji): row['kanji'] (없으면 오프라인 보완)\n   - JLPT 배지: row['jlpt']\n2) 저장 버튼: '✓ 단어장에 저장됨' (비활성)"]
    SAVED_UI --> SAVED_LLM["3) 현재 문장 맥락상 뜻만 LLM 요청:\n   - 캐시(ctx:lemma|sentence) 확인\n   - 없으면 백그라운드 explain_context(lemma, sentence)\n   - 오버레이 '_d_llm'에만 표시 (DB 쓰기 절대 금지)"]

    CHECK -->|"NO (미등록 신규 단어)"| NEW_UI["1) 즉시 표시 (0ms):\n   - 한자풀이(_d_kanji): 오프라인 kanji_breakdown(lemma)\n   - 맥락 뜻(_d_llm): 원샷 m (없으면 explain_context)\n2) 사전 뜻(_d_dict) B+ 조회:\n   - GUI: lookup_word_senses(lemma, lr, pos)\n   - 캐시 히트 시 0ms / 미스 시 백그라운드 lookup_dict_meanings()\n3) 저장 버튼: '＋ 단어장 추가 (S)' (활성)"]
    NEW_UI -->|"사용자가 S 클릭"| FAST_CHECK{"사전 뜻(gloss)\n도착 완료?"}
    FAST_CHECK -->|"YES (대부분 · 0ms)"| SAVE_NOW["VocabStore.save(6항목) 즉시 1회 INSERT\n→ 칩 ★ 전환 & 버튼 비활성"]
    FAST_CHECK -->|"NO (로딩 중 빠른 S)"| SAVE_WAIT["사전 뜻 도착 직후 완성된 gloss로 1회 INSERT 예약\n(실패/오프라인 시 즉시 gloss=''로 저장)"]
```

### 4.3 상세 패널 레이아웃 정비 ([ui/overlay.py:499-538](../ui/overlay.py#L499-L538))

| 위젯 | 표시 내용 | `★` 기등록 칩 출처 | 미등록 신규 칩 출처 |
|---|---|---|---|
| `_d_title` | 표제어(`surface` / `lemma`), 읽기, 품사, JLPT 배지 | `m` + DB `jlpt` | `m` (`jlpt`) |
| `_d_dict` *(신규)* | **사전상 뜻** (1줄 또는 `1. 2. 3.` 다중 줄) | **DB `row["gloss"]` 0ms 로드** | **B+ `lookup_dict_meanings()`** (`dict_v1:` 캐시 우선) |
| `_d_kanji` | **한자풀이** (`裏  속 리 · 音 リ · 訓 うら`) | **DB `row["kanji"]`** (비어 있으면 오프라인 `_format_kanji(lemma)`) | 오프라인 `_format_kanji(lemma)` |
| `_d_llm` | **현재 문장 맥락상 뜻** (`[문맥] ...`) | **LLM `explain_context(lemma, sentence)` 요청** (DB 미저장) | 원샷 `m.meaning` 즉시 표시 (없을 때만 `explain_context` 보조, DB 미저장) |
| `_add_btn` | 단어장 추가 버튼 | **`✓ 단어장에 저장됨` (비활성화)** | `＋ 단어장 추가 (S)` (클릭 시 6항목 저장 후 비활성) |

> [!IMPORTANT]
> **DB 동기화 직후 `★` 배지 실시간 반영**:  
> 앱 시작 시 [main.py:927-928](../main.py#L927-L928)의 `sync_manager.sync_async()`가 백그라운드 Pull을 마쳤을 때(또는 단어장에서 수동 동기화가 끝났을 때), `Bridge` 시그널을 통해 `overlay.refresh_saved_badges()`를 호출해 이미 열려 있는 오버레이에도 `★` 배지가 즉시 반영되도록 한다.

### 4.4 `llm/backend.py` & `morph/tokenizer.py` 프롬프트·스키마 개편

1. **`Morpheme` 확장** ([morph/tokenizer.py:30-38](../morph/tokenizer.py#L30-L38)):
   - `lemma_reading: str = ""` 추가 (사전 기본형 `lemma`의 히라가나 읽기 — 단어장 `reading` 및 B+ JMdict 동형어 매칭용; `lemma == surface`이면 `reading`과 동일).
   - `meaning: str = ""`은 "현재 문장 맥락상 뜻(오버레이 표시 전용)"으로 역할 고정.
2. **원샷 JSON 스키마 (`SCENE_RESPONSE_FORMAT`, [llm/backend.py:421-455](../llm/backend.py#L421-L455))**:
   - `d`는 넣지 않고 `lr`(기본형 `l`의 히라가나 읽기)만 추가 → `s, l, lr, r, p, m, j`.
   - 원샷 응답 속도를 가볍게 유지하며 `_scene_to_json()`·`parse_scene_json()`이 `lr` 없는 구 JSON도 안전하게 폴백 처리한다.
3. **단건 LLM 메서드 2종 정립**:
   - `lookup_dict_meanings(lemma, *, reading="", pos="", jmdict_senses=None) -> str`: B+ 사전 뜻 생성 (`DICT_MEANING_PROMPT` + `DICT_MEANING_RESPONSE_FORMAT` + `format_dict_senses()`).
   - `explain_context(word, sentence) -> str`: `CONTEXT_EXPLAIN_PROMPT` — 사전 기본 뜻·한자풀이 중복 없이 현재 문장의 맥락·뉘앙스 1~2줄만 생성(캐시 키 `ctx:{word}|{sentence}`).
4. **단어장 AI 정제 코드 전면 삭제**:
   - 삭제: `VOCAB_REFINE_PROMPT`([L122-133](../llm/backend.py#L122-L133)), `RefinedEntry`([L164-184](../llm/backend.py#L164-L184)), `OPENAI_REFINE_MAX_COMPLETION_TOKENS`([L419](../llm/backend.py#L419)), `parse_refine_json()`([L628-655](../llm/backend.py#L628-L655)), `Explainer.refine_words_batch()`([L732-734](../llm/backend.py#L732-L734)), `_CachedTextExplainer.refine_words_batch()`([L1033-1059](../llm/backend.py#L1033-L1059)).

---

## 5. 모듈별 상세 변경 명세

### 5.1 [review/store.py](../review/store.py)
- `_SCHEMA` v5: `explanation`, `manual_edited`, `refine_policy_updated_at` 삭제 / `kanji`, `context_translation` 추가.
- `_migrate()`: 구 `user_version < 2` 블록 삭제, 신규 컬럼 추가 + 구 3컬럼 물리 제거(멱등).
- `Saved`: `explanation` 삭제, `kanji: str = ""`, `context_translation: str = ""` 추가.
- `save(e: Saved) -> bool`: 활성 동일 `lemma` 존재 시 **완전 No-op(`return False`)**, soft-deleted 행은 부활, 신규는 6항목 INSERT.
- `update_word(row_id, reading=None, gloss=None, kanji=None, context=None, context_translation=None, jlpt=None)`: 6항목 전체 수동 편집 지원 (`explanation`/`allow_ai_refine`/`manual_edited`/`refine_policy_updated_at` 삭제).
- 삭제 메서드 8개: `_is_structured_explanation`, `_merge_contexts`, `_next_refine_policy_stamp`, `allow_automatic_refine`, `update_refined`, `update_refined_by_lemma`, `update_refined_if_unchanged`, `get_unrefined_words`.
- `merge_word_rows()`: `exp_winner` 블록 삭제, `(context, context_translation)` 쌍 원자 병합.
- `search()`: `lemma`, `surface`, `reading`, `gloss`, `kanji`, `context`, `context_translation` 7개 컬럼 검색 (`explanation` 제거).
- `export_csv()`: 13컬럼 (`lemma, surface, reading, pos, gloss, kanji, context, context_translation, seen_count, first_seen, last_seen, starred, jlpt`).
- `export_anki_tsv()` & `sync_ankiconnect()`: `gloss`, `kanji`, `context`, `context_translation` 조합 출력 (`\n` → `<br>`로 `1. 2. 3.` 자동 줄바꿈 표시).

### 5.2 [dictionary/lookup.py](../dictionary/lookup.py)
- `lookup_word_senses(self, lemma: str, reading: str = "", pos: str = "", max_senses: int = 5) -> list[str]` 추가:
  - 와일드카드(`?`, `%`) 방어, `(lemma, reading, pos, pri)` 점수화 단일 최적 엔트리 선별, `arch`/`obs` 후순위 처리, 인스턴스 캐시(`_senses_cache`) 적용.
  - 기존 `lookup_word()`와 `kanji_breakdown()`은 호환 유지.

### 5.3 [review/card.py](../review/card.py)
- `parse_card_explanation()`([L44-72](../review/card.py#L44-L72)) 삭제 *(오버레이에서도 `_d_dict` / `_d_kanji` / `_d_llm`을 분리하므로 불필요; 기존 `explain_detail` 호환이 필요하면 `llm/backend.py` 또는 `ui/overlay.py`로 이관 후 삭제)*.
- `WordCardWidget`([L102-324](../review/card.py#L102-L324)):
  - 상단 헤더: **사전식 단어 `lemma` 우선 표시**(`lemma or surface`), `reading`, `jlpt` 배지, `pos` 배지, SRS 배지, `★` 버튼.
  - 본문:
    - `self.meaning_label`: `row["gloss"]` (청록 볼드, `setWordWrap(True)`로 `1. 2. 3.` 1~3줄 표시, 비어 있으면 숨김)
    - `self.kanji_label`: `row["kanji"]` (노랑, 비어 있으면 숨김)
    - `self.nuance_label`, `self.parsed_explanation` 삭제.
  - 하단:
    - `self.context_label`: `row["context"]` (단어 하이라이트, 비어 있으면 숨김)
    - `self.context_translation_label` *(신규)*: `row["context_translation"]` (예문 바로 아래 표시, 비어 있으면 숨김)
    - `수정` / `삭제` 버튼.

### 5.4 [review/view.py](../review/view.py)
- [L32](../review/view.py#L32) `from llm.backend import ...` 완전 삭제.
- `WordEditDialog`([L58-197](../review/view.py#L58-L197)):
  - `_explanation_edit`, `_btn_allow_ai_refine` 삭제.
  - 편집 필드: `읽기 (reading)`, `JLPT 등급` (`QComboBox`: `""`, `N1`~`N5`, `기타`), `단어 뜻 (gloss — 다중 줄 QTextEdit)`, `한자풀이 (kanji)`, `예문 (context)`, `예문 뜻 (context_translation)`.
- `ReviewWindow`([L207-958](../review/view.py#L207-L958)):
  - `AI 일괄 정제` 버튼(`_btn_refine`), 진행률 바(`_refine_bar`), 상태 라벨(`_refine_status`), `_RefineSignal`, `_refine_row_key`, `_pending_unrefined_words`, `has_unrefined_words`, `is_refining`, `start_auto_refine`, `stop_refine`, `_on_btn_refine_clicked`, `_on_refine_progress`, `_on_refine_finished` 전부 삭제.
  - `showEvent`에서 `start_auto_refine` 호출 제거(`_sync_supabase()`만 유지), `hideEvent`/`closeEvent`에서 `_cancel_refine` 제거.
  - `_row_matches_current_filter()`([L529](../review/view.py#L529)): `("lemma", "surface", "reading", "gloss", "kanji", "context", "context_translation")`로 갱신.

### 5.5 [review/study.py](../review/study.py)
- `_build()`: 뒷면 표시용 `_kanji` 라벨 및 `_context_translation` 라벨 추가(값이 있을 때만 표시).
- `_show_front()`([L334-374](../review/study.py#L334-L374)):
  - `standard` (`일→한`): 사전식 단어 `row["lemma"] or row["surface"]` 표시.
  - `cloze` (`빈칸 채우기`): `mask_cloze_context(context, surface, lemma)` 표시.
  - `reverse` (`한→일`): `meaning = (row["gloss"] or "").strip()` 표시 (2줄 이상 번호 뜻일 때 가독성을 위해 좌측 정렬 및 `20px` 폰트 조정).
- `_reveal()`([L376-412](../review/study.py#L376-L412)): 사전식 단어 + `reading` + `gloss` + `kanji` + `context` + `context_translation` + `jlpt` 배지 공개.

### 5.6 [ui/overlay.py](../ui/overlay.py) & [main.py](../main.py)
- **[ui/overlay.py](../ui/overlay.py)**:
  - [L35](../ui/overlay.py#L35) `from review.card import parse_card_explanation` 제거.
  - `_RefineDoneSignal`, `_refine_sig`, `_refining_contexts`, `_refine_after_detail`, `_maybe_auto_refine_saved`, `_auto_refine_worker`, `_on_auto_refine_done`, 구 `_pending`(문맥 설명 대기 큐) 전면 제거.
  - 상세 패널에 `_d_dict` 라벨 추가 및 `_compute_desired_height()`의 `lbl_heights`에 포함.
  - `_open_detail_for_morph(m)`:
    - `saved_row = self._vocab.get_by_lemma(m.lemma)` 조회.
    - **기등록 `★` 분기**: `_d_dict` ← `saved_row["gloss"]`, `_d_kanji` ← `saved_row["kanji"] or self._format_kanji(m.lemma)`, `_add_btn` 비활성(`"✓ 단어장에 저장됨"`), `_d_llm` ← 현재 문장 맥락 뜻(`explain_context`) 비동기 요청(DB 미저장).
    - **미등록 신규 분기**:
      - GUI 스레드에서 `kanji_text = self._format_kanji(m.lemma or m.surface)`와 `jmdict_senses = self._dict.lookup_word_senses(m.lemma, lemma_reading, m.pos)` 동기 추출(1~3ms).
      - 캐시(`get_cached_dict_meanings`) 히트 시 `_d_dict` 0ms 표시; 미스 시 `"⏳ 사전 뜻 불러오는 중…"` 표시 후 `_dict_worker` 스레드 시작.
      - `_d_llm`은 원샷 `m.meaning` 즉시 표시(`m.meaning`이 없는 연어/폴백일 때만 `explain_context` 보조 요청).
      - `_current_saved`에 6항목 적재, `_add_btn` 활성(`"＋ 단어장 추가 (S)"`).
  - `_on_add_clicked()`:
    - 사전 뜻이 준비되었거나 오프라인/키 없음이면 즉시 `_commit_save()` 호출.
    - 사전 뜻 로딩 중인 극단적 빠른 `S` 입력 시에만 `_pending_dict_save[dict_key] = saved` 1건 예약 → `_on_dict_done()`에서 성공 시 `gloss` 채워, 실패 시 `gloss=""`로 즉시 1회 `VocabStore.save()` 실행.
  - `refresh_saved_badges()` 메서드 추가: 백그라운드 Supabase 동기화 완료 후 현재 표시 중인 칩들의 `★` 상태 재동기화.
- **[main.py](../main.py)**:
  - `_shutdown_resources()`([L733-734](../main.py#L733-L734)) `stop_refine` 제거.
  - `open_review()`([L877](../main.py#L877)) `ReviewWindow(vocab, sync_manager=sync_manager)` (`explainer` 제거).
  - `Bridge`에 `sync_pulled = Signal()` 추가 및 `sync_manager.sync_async(on_done=...)` 연결 → `overlay.refresh_saved_badges()`.

### 5.7 [review/supabase_sync.py](../review/supabase_sync.py) & [supabase/schema.sql](../supabase/schema.sql)
- **[review/supabase_sync.py](../review/supabase_sync.py)**:
  - [L254](../review/supabase_sync.py#L254) `word["manual_edited"] = bool(word["manual_edited"])` 삭제 (**미삭제 시 Push마다 `KeyError` 크래시**).
  - `pull_revisions()`의 `select`와 `_word_payload()`는 `review.store._SYNC_COLUMNS`를 자동 참조하므로 `kanji`, `context_translation` 포함 및 3개 컬럼 제외가 자동 반영됨.
- **[supabase/schema.sql](../supabase/schema.sql)**:
  - `CREATE TABLE IF NOT EXISTS public.saved_words`: `explanation`, `manual_edited`, `refine_policy_updated_at` 삭제 / `kanji TEXT NOT NULL DEFAULT ''`, `context_translation TEXT NOT NULL DEFAULT ''` 추가.
  - [L50](../supabase/schema.sql#L50) `ADD COLUMN refine_policy_updated_at` 삭제 → `ADD COLUMN IF NOT EXISTS kanji`, `ADD COLUMN IF NOT EXISTS context_translation` + `DROP COLUMN IF EXISTS` 3줄로 멱등 업그레이드까지 지원.

### 5.8 문서 및 이슈 트래커
- [README.md](../README.md), [AGENTS.md](../AGENTS.md): 사전식 6항목 단어장, B+ 사전 뜻(`1. 2. 3.`), 중복 불변 정책, `★` 칩 이원 조회, AI 일괄 정제 제거 반영.
- [docs/TODO.md](TODO.md) → [docs/RESOLVED.md](RESOLVED.md): `ST-050` (P2), `ST-051` (P3) 설계적 해소 이동.

---

## 6. 핵심 위험 요소 및 회귀 함정 (Pitfalls)

1. **`jamdict` 크로스-스레드 SQLite `ProgrammingError` 함정**: `Jamdict()`는 GUI 스레드에서 `reuse_ctx=True`로 생성되므로, `lookup_word_senses()`를 워커 스레드에서 직접 호출하면 안 된다. 반드시 GUI 스레드에서 힌트 `list[str]`를 먼저 뽑아 워커에 전달한다.
2. **미등록 칩 빠른 `S` 입력 vs 중복 불변 원칙 레이스 컨디션**: 사전 뜻 응답 도착(0.3~0.6초) 전에 `gloss=""`로 먼저 INSERT해 버리면 중복 불변 원칙 때문에 뒤늦게 도착한 사전 뜻을 채울 수 없다. 사전 뜻 로딩 중 `S` 클릭 시 도착 직후 1회 INSERT 예약(실패 시 `gloss=""` 즉시 저장)으로 방어한다.
3. **`ui/overlay.py` 교차 임포트 크래시**: [ui/overlay.py:35](../ui/overlay.py#L35)의 `from review.card import parse_card_explanation`을 정리하기 전에 `review/card.py`에서 먼저 삭제하면 `ImportError` 발생.
4. **신규 DB `_migrate()` `no such column` 크래시**: `user_version == 0` 신규 DB에서 구 `user_version < 2` SQL([review/store.py:572-590](../review/store.py#L572-L590))이 남아 있으면 즉시 실패.
5. **`review/supabase_sync.py:254` `KeyError`**: `_word_payload()`에서 `word["manual_edited"]` 변환 줄 누락 시 모든 Push 실패.
6. **영속 캐시 `llm_cache.db` & `sync_meta` 동시 초기화**: 원격 Supabase 클린 재설치 시 로컬 `userdata.db`의 `last_pulled_revision`과 `llm_cache.db`를 함께 삭제해야 시퀀스 역전과 구 포맷 캐시 충돌을 원천 차단한다.

---

## 7. 단계별 실행 로드맵 (4개 세션 · 매 세션 Green CI)

```mermaid
flowchart TD
    S1["Session 1\n저장소 v5 · 중복 불변 · 쌍 원자 병합\nSupabase sync & schema.sql"]
    S2["Session 2\nJMdict lookup_word_senses · Morpheme lr\nB+ lookup_dict_meanings · explain_context · 정제 삭제"]
    S3["Session 3\n오버레이 ★ 이원 조회 & B+ 저장\n단어장 카드 · 편집창 · 복습창 개편"]
    S4["Session 4\n문서 · ST-050/051 정리\n백지 DB 클린 리셋 · 실 API E2E 검증"]

    S1 --> S2 --> S3 --> S4
```

| 세션 | 핵심 목표 | 주요 대상 파일 | 세션 종료 게이트 |
|---|---|---|---|
| **Session 1** | `Saved`/SQLite v5(`kanji`, `context_translation` 추가, 3컬럼 삭제), 중복 불변 `save() -> bool`, `(context, context_translation)` 쌍 원자 병합, `supabase_sync.py`·`schema.sql` 갱신 | [review/store.py](../review/store.py), [review/supabase_sync.py](../review/supabase_sync.py), [supabase/schema.sql](../supabase/schema.sql), 저장소/동기화 테스트 | 신규 DB·v4→v5 마이그레이션·중복 불변·동기화 테스트 통과 |
| **Session 2** | `Dictionary.lookup_word_senses()`(엔트리 선별·와일드카드 방어), `Morpheme.lemma_reading`·원샷 `lr`, B+ `lookup_dict_meanings()`·`format_dict_senses()`(2개 이상만 `1. 2. 3.`), `explain_context()`, 정제 코드 삭제 | [dictionary/lookup.py](../dictionary/lookup.py), [morph/tokenizer.py](../morph/tokenizer.py), [llm/backend.py](../llm/backend.py), 사전/백엔드 테스트 | JMdict 선별·번호 포매터·`explain_context`·정제 잔재 0건 검증 및 `pytest` 통과 |
| **Session 3** | 오버레이 `★` 칩 이원 조회(DB 사전 뜻 + LLM 맥락 뜻) 및 미등록 B+ 조회·저장 레이스 방어·`refresh_saved_badges()`, 단어장 카드/편집창/복습창 개편, `AI 일괄 정제` UI/워커 제거 | [ui/overlay.py](../ui/overlay.py), [review/card.py](../review/card.py), [review/view.py](../review/view.py), [review/study.py](../review/study.py), [main.py](../main.py), UI 테스트 | `review/*` 내 `explanation`·`llm` 임포트 0건, 오프스크린 `pytest` & `ruff` 통과 |
| **Session 4** | 문서(`README.md`, `AGENTS.md`) & `TODO.md`(`ST-050`/`ST-051`) 정리, 백지 Supabase & 로컬 파일 클린 리셋, 실 API + 동기화 E2E 검증 | [README.md](../README.md), [AGENTS.md](../AGENTS.md), [docs/TODO.md](TODO.md), Supabase SQL Editor, `~/.screen-translater/*` | 전체 `pytest` · `ruff check .` · `main.py --selftest` · 실 환경 E2E 체크리스트 통과 |

### Session 4 실 환경 E2E 체크리스트
- [ ] Supabase `public.saved_words` 클린 재설치 확인 (`kanji`, `context_translation` 존재 / `explanation`, `manual_edited`, `refine_policy_updated_at` 0건 / 0행)
- [ ] 캡처 → 원샷 분석 → 미등록 단의어 칩 클릭 시 번호 없는 단일 사전 뜻, 다의어(`かける` 등) 칩 클릭 시 `1. / 2. / 3.` 빈도순 사전 뜻 + 한자풀이 + 맥락 뜻 표시 확인
- [ ] `S` 저장 → DB에 사전식 단어(`lemma`, `reading`, `pos`)·단어 뜻(`gloss`)·한자풀이(`kanji`)·예문(`context`)·예문 뜻(`context_translation`)·`jlpt` 6항목 저장 확인 (LLM 문맥 설명 미저장)
- [ ] 동일 단어가 포함된 새 문장 캡처 → 칩에 `★` 표시 확인 → 클릭 시 **사전 뜻은 DB 값(0ms)**, **맥락 뜻은 새 문장 LLM 응답** 표시 확인 → 재저장 시도 시 기존 예문 포함 DB 100% 불변 확인
- [ ] Supabase 동기화 후 다른 로컬 DB(빈 상태)에서 시작 → 동기화 완료 시 해당 단어 `★` 표시 및 클릭 시 DB 사전 뜻 정상 조회 확인
- [ ] 단어장(`Alt+V`) 카드 뷰(6항목·`1. 2. 3.` 표시), `WordEditDialog` 수동 편집, 3가지 복습 모드(`일→한`, `빈칸 채우기`, `한→일`) 및 Anki `<br>` 내보내기 정상 동작 확인

---

## 부록 A. 프로덕션 파일별 영향도 매트릭스

| 파일 | 세션 | 변경 유형 | 핵심 변경 내용 |
|---|---|---|---|
| [review/store.py](../review/store.py) | S1 | 대규모 재설계 | v5 스키마(`kanji`, `context_translation` 추가 / 3컬럼 삭제), 중복 불변 `save() -> bool`, 쌍 원자 `merge_word_rows()`, 정제 메서드 8개 삭제, CSV 13컬럼·Anki 확장 |
| [review/supabase_sync.py](../review/supabase_sync.py) | S1 | 경미 수정 | L254 `manual_edited` 변환 삭제, `_SYNC_COLUMNS` 자동 연동 |
| [supabase/schema.sql](../supabase/schema.sql) | S1, S4 | 수정 | `kanji`, `context_translation` 추가 / `explanation`, `manual_edited`, `refine_policy_updated_at` 삭제 |
| [dictionary/lookup.py](../dictionary/lookup.py) | S2 | 기능 추가 | `lookup_word_senses()` 추가 (와일드카드 방어, 표제어·읽기·품사·`pri` 단일 엔트리 선별, `arch`/`obs` 후순위) |
| [morph/tokenizer.py](../morph/tokenizer.py) | S2 | 경미 확장 | `Morpheme`에 `lemma_reading` 필드 추가 및 기본형 읽기 보완 |
| [llm/backend.py](../llm/backend.py) | S2 | 개편 + 축소 | 원샷 `SCENE_RESPONSE_FORMAT`에 `lr` 추가, B+ `lookup_dict_meanings()`·`DICT_MEANING_RESPONSE_FORMAT`·`format_dict_senses()`(2개 이상만 `1. 2. 3.`)·`explain_context()` 추가, 단어장 정제 코드 전부 삭제 |
| [ui/overlay.py](../ui/overlay.py) | S3 | 중규모 개편 | `★` 칩 DB 사전 뜻 + LLM 맥락 뜻 이원 조회, 미등록 B+ 조회(GUI 힌트 추출 + 워커 + 빠른 `S` 레이스 방어), `_d_dict` 추가, 자동 정제 제거, `refresh_saved_badges()` 추가 |
| [review/card.py](../review/card.py) | S3 | 개편 | `parse_card_explanation` 삭제, 사전식 `lemma` 우선 헤더 + `gloss`(`1. 2. 3.` 다중 줄)·`kanji`·`context`·`context_translation` 카드 표시 |
| [review/view.py](../review/view.py) | S3 | 대규모 축소 | `llm` 임포트 및 `AI 일괄 정제` UI/워커 전면 삭제, `WordEditDialog` 6항목 편집(JLPT 드롭다운 포함), 검색 7컬럼 갱신 |
| [review/study.py](../review/study.py) | S3 | 확장 | `explanation` 제거, `gloss` 기반 `한→일` 복습(다중 줄 정렬 보완) 및 뒷면 `kanji`/`context_translation` 표시 추가 |
| [main.py](../main.py) | S3 | 경미 수정 | `stop_refine`·`ReviewWindow(..., explainer=...)` 제거, 시작 동기화 완료 시 `overlay.refresh_saved_badges()` 연결 |
| [README.md](../README.md), [AGENTS.md](../AGENTS.md), [docs/TODO.md](TODO.md) | S4 | 문서 동기화 | 새 단어장 스키마·B+ 사전 뜻·이원 조회 UX 반영, `ST-050`·`ST-051` 해소 이동 |

---

## 부록 B. 테스트 스위트 영향도 분류표 (총 25개 파일 268건 중 16개 파일 102건 영향 + B+ 신규 검증)

| 테스트 파일 | 전체 | 영향 | 처리 구분 | 세부 조치 |
|---|---:|---:|---|---|
| [test_llm_refine.py](../tests/test_llm_refine.py) | 5 | 5 | **삭제** | 단어장 정제 전용 테스트 폐기 (`lookup_dict_meanings`·`format_dict_senses`·`explain_context`·`lr` 테스트는 `test_openai_backend.py`/`test_llm_parser.py`에 추가) |
| [test_auto_refine_pipeline.py](../tests/test_auto_refine_pipeline.py) | 15 | 14 | **삭제 + 2건 이관** | 정제 파이프라인 13건 삭제; `test_srs_card_shows_jlpt_badge`(L153)와 `test_store_jlpt_case_insensitive_filter`(L343)는 복습/저장소 테스트로 이관 보존 |
| [test_vocab_store.py](../tests/test_vocab_store.py) | 4 | 4 | **개편 + 보강** | 6항목 저장·중복 불변(`save()` False 반환 및 예문 미변경)·`update_word` 6항목·CSV 13컬럼·v4→v5 마이그레이션 테스트로 개편 |
| [test_supabase_store.py](../tests/test_supabase_store.py) | 22 | 16 | **대규모 정비** | 정제/`manual_edited`/`refine_policy_updated_at` 테스트 삭제, `(context, context_translation)` 쌍 원자 병합 및 중복 불변 + Soft-delete 부활 검증 추가 |
| [test_supabase_sync.py](../tests/test_supabase_sync.py) | 20 | 4 | **선별 수정** | `test_refine_permission_survives_another_devices_star_and_review` 삭제(`ST-051` 해소), `kanji`/`context_translation` 라운드트립 및 `server_revision` 스키마 가드 검증 |
| [test_card_widget.py](../tests/test_card_widget.py) | 8 | 5 | **개편** | `lemma` 우선 표시·`gloss`(단의어/다의어 `1. 2. 3.`)·`kanji`·`context`·`context_translation` 카드 렌더링 테스트로 전환 |
| [test_modern_vocab_view.py](../tests/test_modern_vocab_view.py) | 9 | 6 | **수정** | `WordEditDialog` 6항목 편집·JLPT 필터·7컬럼 검색 검증으로 갱신 |
| [test_gpt_only_pipeline.py](../tests/test_gpt_only_pipeline.py) | 24 | 5 | **선별 삭제** | `ReviewWindow` 정제 테스트 4건 삭제, 캡처 파이프라인 검증 유지 |
| [test_openai_backend.py](../tests/test_openai_backend.py) | 14 | 3 | **수정 + 보강** | `refine_words_batch` 검증 제거, B+ `lookup_dict_meanings()`(JMdict 힌트 유/무·`dict_v1:` 캐시 키)·`format_dict_senses()`(1개 무번호/2~3개 `1. 2. 3.`/중복·영어 제거)·`explain_context()` 계약 테스트 추가 |
| [test_release_fixes.py](../tests/test_release_fixes.py) | 35 | 19 | **정밀 선별** | 정제·`manual_edited` 전용 회귀 제거; 페이지네이션·CSV 수식 방어·사전 락 복구 등 비-정제 회귀 보존 + `Dictionary.lookup_word_senses()` 동형어/품사/와일드카드 단위 테스트 보강 |
| [test_p2_regressions.py](../tests/test_p2_regressions.py) | 16 | 7 | **정밀 선별** | 정제·허용 정책 회귀 7건 삭제, 비-정제 회귀 9건 보존 |
| [test_korean_only_output.py](../tests/test_korean_only_output.py) | 10 | 5 | **수정** | `VOCAB_REFINE_PROMPT`/`parse_refine_json` 제거, `DICT_MEANING_PROMPT`(JMdict 영문 힌트 입력 후 100% 한국어 출력) 및 `CONTEXT_EXPLAIN_PROMPT` 검증 추가 |
| [test_low_difficulty_features.py](../tests/test_low_difficulty_features.py) | 8 | 1 | **선별 삭제** | 저장 후 자동 정제 1건 삭제 |
| [test_high_difficulty_features.py](../tests/test_high_difficulty_features.py) | 8 | 3 | **수정** | `WordEditDialog`·AnkiConnect(`1. 2. 3.` `<br>`·한자·예문 뜻 포함)·Leech 테스트 갱신 |
| [test_medium_difficulty_features.py](../tests/test_medium_difficulty_features.py) | 15 | 4 | **수정** | `test_save_accumulates_up_to_three_unique_contexts`를 **중복 시 예문 불변** 테스트로 교체, 복습/Anki TSV 검증 갱신 |
| [test_ui_fixes.py](../tests/test_ui_fixes.py) | 9 | 1 | **수정 + 보강** | `test_prefetch_completes_pending_vocab_save`를 **B+ 빠른 `S` 레이스 방어 + 기등록 `★` 칩 DB 사전 뜻 로드 & LLM 맥락 뜻 요청(DB 미저장)** 검증으로 전환 |
