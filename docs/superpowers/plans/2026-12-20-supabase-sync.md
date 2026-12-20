# Supabase Vocabulary Bidirectional Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add local-first, zero-dependency bidirectional Supabase vocabulary sync (`user_id` + RLS) to `screen-translater` so PC captures and a future standalone vocabulary app share a single consistent database without clobbering SRS progress or manual edits.

**Architecture:** Extend `VocabStore` (`review/store.py`) with an idempotent SQLite v3 migration adding soft-delete (`deleted_at`), resurrection generation (`reset_at`), domain-specific UTC timestamps (`updated_at`, `srs_updated_at`, `starred_updated_at`, `meta_updated_at`), `dirty` tracking, `sync_meta`, and deterministic field-level merge. Add a zero-dependency `urllib.request` sync module (`review/supabase_sync.py`) implementing GoTrue auth/refresh, PostgREST incremental `Pull → Merge → Push`, account-mismatch guards, and debounced background syncing, wired into `main.py` and `ReviewWindow` (`review/view.py`) via Qt signals alongside an idempotent `supabase/schema.sql`.

**Tech Stack:** Python 3.11 (`.venv\Scripts\python.exe`), stdlib `urllib.request`/`sqlite3`/`threading`/`json`, PySide6, `unittest`, `ruff`, Supabase Auth REST + PostgREST + Postgres RLS.

**Spec:** `docs/superpowers/specs/2026-12-20-supabase-sync-design.md`

## Global Constraints

- Windows 10/11, Python 3.11 (`.venv\Scripts\python.exe`), PySide6, PyInstaller `onedir` (`build.spec`).
- Zero new third-party runtime dependencies: use Python stdlib (`urllib.request`, `json`, `sqlite3`, `threading`, `datetime`) only; do not modify `requirements.txt` or `build.spec`.
- Qt thread safety: background sync threads must never mutate PySide6 widgets directly; deliver status/reload events to `ReviewWindow` via Qt `Signal`.
- SQLite concurrency & idempotency: all DB operations run inside `VocabStore._lock` (`RLock`), migrations use `PRAGMA user_version` (`_SCHEMA_VERSION = 3`) while preserving existing v1→v2 `manual_edited` backfill, and change listeners are invoked outside `_lock`.
- Frozen/security paths: `.env` loads from `ROOT`, DB and session cache (`supabase_session.json`) live under `APP_DIR` (`~/.screen-translater`), secrets/tokens are never logged or committed, `SUPABASE_URL` permits `https://` plus loopback `http://` (`localhost`/`127.0.0.1`/`::1`) only, and HTTP 3xx redirects are blocked.
- Backward compatibility: `VocabStore(path)` performs no network calls, `ReviewWindow(vocab, explainer=None, sync_manager=None)` keeps `sync_manager` optional, `first_seen`/`last_seen` remain naive local ISO strings in SQLite, and headless tests (`QT_QPA_PLATFORM=offscreen`) always call `store.close()`.

## Review Focus

1. **Corrupted or mismatched `supabase_session.json` cache** (invalid JSON, missing keys, or stale URL/email after `.env` change): must silently discard the cache and authenticate cleanly via password login instead of crashing or reusing a token for another project. *(Pinned in Task 4: `test_corrupted_or_mismatched_session_cache_falls_back_to_password_login`)*
2. **Unsafe `SUPABASE_URL` or HTTP 3xx redirect** (remote `http://`, embedded credentials/query/fragment, or 302/307 redirect): must fail fast before transmitting `apikey`/Bearer token/password and never follow redirects. *(Pinned in Task 4: `test_validate_supabase_url_and_redirect_blocking`)*
3. **Concurrent local edit while Push HTTP request is in flight**: `mark_rows_synced()` must keep `dirty = 1` for any row whose local timestamps changed since the push snapshot so the newer edit is not dropped. *(Pinned in Task 2: `test_mark_rows_synced_preserves_dirty_on_concurrent_edit` and Task 5: `test_push_preserves_dirty_when_row_edited_mid_flight`)*
4. **Offline/network error or 5xx during sync or shutdown `stop(flush=True, timeout_sec=3.0)`**: must never crash the app or GUI thread, must keep `dirty = 1` intact for retry, and `stop()` must return within the timeout bound. *(Pinned in Task 5: `test_network_failure_preserves_dirty_and_stop_respects_timeout`)*
5. **Same-millisecond `server_updated_at` pagination boundary & naive local↔UTC `first_seen`/`last_seen` round-trip**: incremental pull must not skip rows sharing a timestamp and Push→Pull round-trip must not drift local naive timestamps by the local timezone offset. *(Pinned in Task 5: `test_same_timestamp_cursor_and_local_utc_roundtrip`)*

---

## File Structure

- Create: `supabase/schema.sql` — Idempotent Postgres table, `(user_id, lemma)` unique constraint, 3 indexes, `server_updated_at` trigger, and `auth.uid() = user_id` RLS policies.
- Modify: `config.py` — Supabase env vars (`SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`, `SUPABASE_SYNC_ENABLED`, `SUPABASE_SYNC_DEBOUNCE_SEC`, `SUPABASE_TIMEOUT_SEC`) and `is_supabase_configured()`.
- Modify: `.env.example` — Document Supabase env vars.
- Modify: `review/store.py` — SQLite v3 migration, soft-delete, resurrection (`reset_at`), domain timestamps, change listener hook, dirty/meta helpers, and `merge_word_rows()` / `apply_remote_rows()`.
- Create: `review/supabase_sync.py` — `validate_supabase_url()`, `SupabaseConfig`, `SyncResult`, `SupabaseAuthClient`, `SupabaseRestClient`, `SupabaseSyncManager`.
- Modify: `review/view.py` — `ReviewWindow(..., sync_manager=None)`, `Supabase 동기화` toolbar button, `_supabase_sync_finished` Qt signal, auto-sync on `showEvent()`, reload when `pulled > 0`.
- Modify: `main.py` — Instantiate & wire `SupabaseSyncManager`, startup `sync_async()`, `_shutdown_resources()` flush before `vocab.close()`, `--selftest` status line.
- Modify: `README.md` — Supabase setup & usage documentation.
- Create: `tests/test_supabase_store.py` — SQLite v3, soft-delete, resurrection, domain timestamps, merge matrix, optimistic sync-mark tests.
- Create: `tests/test_supabase_sync.py` — URL/redirect security, Auth cache/refresh/401 retry, PostgREST pagination/timezone conversion, SyncManager Pull→Merge→Push/watermark/user-guard/debounce/shutdown tests.
- Create: `tests/test_supabase_ui_and_main.py` — `config`, `ReviewWindow` Supabase button/signal/reload, and `main._shutdown_resources` integration tests.

---

### Task 1: Feature Branch, Postgres Schema (`supabase/schema.sql`), and Config Wiring (`config.py`, `.env.example`)

**Files:**
- Create: `supabase/schema.sql`
- Modify: `config.py:100-111`
- Modify: `.env.example:45-56`
- Test: `tests/test_supabase_ui_and_main.py`

**Interfaces:**
- Consumes: `config._env_bool`, `config._env_float`
- Produces:
  - `config.SUPABASE_URL: str`, `config.SUPABASE_ANON_KEY: str`, `config.SUPABASE_EMAIL: str`, `config.SUPABASE_PASSWORD: str`, `config.SUPABASE_SYNC_ENABLED: bool`, `config.SUPABASE_SYNC_DEBOUNCE_SEC: float`, `config.SUPABASE_TIMEOUT_SEC: float`
  - `config.is_supabase_configured(env: Mapping[str, str] | None = None) -> bool`
  - `supabase/schema.sql` defining `public.saved_words` with columns `(id, user_id, lemma, surface, reading, pos, gloss, explanation, context, seen_count, first_seen, last_seen, starred, srs_due, srs_interval, srs_ease, srs_reps, srs_lapses, jlpt, manual_edited, updated_at, srs_updated_at, starred_updated_at, meta_updated_at, deleted_at, reset_at, server_updated_at)`

- [ ] **Step 1: Create the new feature branch and commit approved spec & plan**

Run:
```powershell
git checkout -b feat/supabase-sync
git add docs/superpowers/specs/2026-12-20-supabase-sync-design.md docs/superpowers/plans/2026-12-20-supabase-sync.md
git commit -m "docs: add Supabase sync design spec and implementation plan"
```
Expected: On branch `feat/supabase-sync` with clean commit containing both docs.

- [ ] **Step 2: Write the failing test for `config.is_supabase_configured()` and `supabase/schema.sql` contract**

Create `tests/test_supabase_ui_and_main.py` with `TestSupabaseConfigAndSchema`:
```python
class TestSupabaseConfigAndSchema(unittest.TestCase):
    def test_is_supabase_configured_requires_all_four_and_enabled(self):
        base = {
            "SUPABASE_URL": "https://demo.supabase.co",
            "SUPABASE_ANON_KEY": "anon-key",
            "SUPABASE_EMAIL": "me@example.com",
            "SUPABASE_PASSWORD": "secret",
        }
        self.assertTrue(config.is_supabase_configured(base))
        self.assertFalse(config.is_supabase_configured({**base, "SUPABASE_SYNC_ENABLED": "false"}))
        for missing in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_EMAIL", "SUPABASE_PASSWORD"):
            env = dict(base)
            env[missing] = "   "
            self.assertFalse(config.is_supabase_configured(env), msg=f"missing={missing}")

    def test_schema_sql_contains_table_columns_trigger_indexes_and_rls(self):
        sql = Path("supabase/schema.sql").read_text(encoding="utf-8")
        for token in (
            "CREATE TABLE IF NOT EXISTS public.saved_words",
            "saved_words_user_lemma_unique UNIQUE (user_id, lemma)",
            "srs_updated_at",
            "starred_updated_at",
            "meta_updated_at",
            "deleted_at",
            "reset_at",
            "server_updated_at",
            "clock_timestamp()",
            "ENABLE ROW LEVEL SECURITY",
            "auth.uid() = user_id",
            "idx_saved_words_user_server_updated",
            "idx_saved_words_user_active",
            "idx_saved_words_user_due",
        ):
            self.assertIn(token, sql)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_ui_and_main.TestSupabaseConfigAndSchema -v`
Expected: FAIL (`AttributeError: module 'config' has no attribute 'is_supabase_configured'` and `FileNotFoundError: supabase/schema.sql`).

- [ ] **Step 4: Create `supabase/schema.sql` and update `config.py` and `.env.example`**

- Create `supabase/schema.sql` as an idempotent SQL script:
  - `CREATE TABLE IF NOT EXISTS public.saved_words (...)` matching Spec Section 5.2 verbatim (all 27 columns + `CONSTRAINT saved_words_user_lemma_unique UNIQUE (user_id, lemma)`).
  - Three `CREATE INDEX IF NOT EXISTS` statements (`idx_saved_words_user_server_updated`, `idx_saved_words_user_active`, `idx_saved_words_user_due`).
  - `CREATE OR REPLACE FUNCTION public.set_saved_words_server_updated_at()` returning `TRIGGER` setting `NEW.server_updated_at := clock_timestamp(); RETURN NEW;`, paired with `DROP TRIGGER IF EXISTS ...; CREATE TRIGGER ... BEFORE INSERT OR UPDATE ON public.saved_words FOR EACH ROW EXECUTE FUNCTION ...`.
  - `ALTER TABLE public.saved_words ENABLE ROW LEVEL SECURITY;` and idempotent `DROP POLICY IF EXISTS` + `CREATE POLICY` for `SELECT`, `INSERT`, `UPDATE`, `DELETE` checking `auth.uid() = user_id` (`WITH CHECK (auth.uid() = user_id)` on `INSERT` and `UPDATE`).
- Update `config.py` to add `SUPABASE_URL` (`.rstrip("/")`), `SUPABASE_ANON_KEY`, `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`, `SUPABASE_SYNC_ENABLED` (`_env_bool(..., True)`), `SUPABASE_SYNC_DEBOUNCE_SEC` (`_env_float(..., 2.0)`), `SUPABASE_TIMEOUT_SEC` (`_env_float(..., 15.0)`), and `is_supabase_configured(env: Mapping[str, str] | None = None) -> bool` (reads `os.environ` when `env is None`, checks all 4 required values non-empty and enabled flag not in `("0", "false", "no", "off")`).
- Append commented Supabase section to `.env.example` with all 7 env vars and short setup comments.

- [ ] **Step 5: Run tests to verify pass**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_ui_and_main.TestSupabaseConfigAndSchema -v`
Expected: PASS (2 tests OK).

- [ ] **Step 6: Commit**

```powershell
git add supabase/schema.sql config.py .env.example tests/test_supabase_ui_and_main.py
git commit -m "feat(supabase): add Postgres schema/RLS script and config env wiring"
```

---

### Task 2: SQLite v3 Migration, Soft Delete, Domain Timestamps & Change Hook (`review/store.py`)

**Files:**
- Modify: `review/store.py`
- Test: `tests/test_supabase_store.py`

**Interfaces:**
- Consumes: existing `review.store.Saved`, `review.store.VocabStore`, `_merge_contexts`, `_is_structured_explanation`
- Produces (in `review/store.py`):
  - `_SCHEMA_VERSION = 3`
  - `_now_utc() -> str` (UTC ISO-8601 milliseconds with `Z`, e.g. `2026-12-20T09:00:00.123Z`)
  - `local_iso_to_utc(value: str | None) -> str | None` and `utc_iso_to_local(value: str | None) -> str`
  - `VocabStore.set_change_listener(cb: Callable[[], None] | None) -> None` (invoked after commit, outside `self._lock`)
  - `VocabStore.get_dirty_rows(limit: int = 0) -> list[sqlite3.Row]` (includes soft-deleted rows where `dirty = 1`)
  - `VocabStore.mark_rows_synced(snapshots: list[tuple[str, str | None, str | None, str | None, str | None, str | None]]) -> int` — tuple is `(lemma, updated_at, srs_updated_at, starred_updated_at, meta_updated_at, reset_at)`; sets `dirty = 0` only when all 5 timestamps still match (`IS ?`)
  - `VocabStore.get_sync_meta(key: str) -> str | None` and `VocabStore.set_sync_meta(key: str, value: str | None) -> None`

- [ ] **Step 1: Write failing tests in `tests/test_supabase_store.py`**

Create `tests/test_supabase_store.py` covering:
- `test_v2_to_v3_migration_backfills_timestamps_dirty_and_preserves_manual_edited`: build a real v2 SQLite DB (`PRAGMA user_version = 2`) containing one unreviewed word (`srs_reps=0, srs_due=None, starred=0`) and one reviewed+starred word (`srs_due='2026-12-25', srs_reps=2, starred=1`), open with `VocabStore`, assert `user_version == 3`, all rows have non-empty `Z`-suffixed `updated_at`, `meta_updated_at == updated_at`, `dirty == 1`, `deleted_at is None`, `reset_at is None`, unreviewed row has `srs_updated_at is None` and `starred_updated_at is None`, reviewed+starred row has `srs_updated_at == updated_at` and `starred_updated_at == updated_at`, and `sync_meta` table exists. Also verify a v0/v1 DB still gets the v2 `manual_edited = 1` backfill before v3 backfill.
- `test_soft_delete_hides_from_all_active_queries_and_updates`: save word, `delete(row_id)`, assert `count() == 0`, `all() == []`, `search(...) == []`, `has_lemma(...) is False`, `get_saved_lemmas() == set()`, `get_by_id(row_id) is None`, `get_by_lemma(...) is None`, `due_count() == 0`, `due_cards() == []`, `get_unrefined_words() == []`, `get_study_stats()["total"] == 0`, `len(get_dirty_rows()) == 1` with `deleted_at is not None`, and subsequent `update_word`/`set_star`/`update_srs`/`update_refined` do not resurrect or modify it.
- `test_resurrection_on_resave_resets_state_and_sets_reset_at`: save word, star it, edit it (`manual_edited=1`), update SRS, delete it, then `save(Saved(lemma=..., explanation="새 뜻", context="새 예문"))`. Assert active row has `deleted_at is None`, `reset_at is not None`, `seen_count == 1`, `starred == 0`, `starred_updated_at is None`, `manual_edited == 0`, `srs_due is None`, `srs_reps == 0`, `srs_updated_at is None`, `explanation == "새 뜻"`, `context == "새 예문"`, `dirty == 1`.
- `test_domain_timestamps_isolated_on_resave_vs_edit_vs_star_vs_srs`: save word, mark synced (`dirty=0`), re-save same lemma with new context only → assert `updated_at` advanced and `dirty == 1`, while `srs_updated_at`, `starred_updated_at`, and `meta_updated_at` did NOT change; then `set_star` bumps `starred_updated_at` only; `update_srs` bumps `srs_updated_at` only; `update_word(reading=...)` bumps `meta_updated_at` only.
- `test_change_listener_fires_outside_lock`: register a listener that calls `store.count()` (and verifies lock is not recursively blocked across threads via a background thread acquiring `store._lock`), call `save()`, `set_star()`, `update_srs()`, `delete()`, assert listener called once per mutation.
- `test_mark_rows_synced_preserves_dirty_on_concurrent_edit` *(Review Focus #3)*: save word, take snapshot `(lemma, updated_at, srs_updated_at, starred_updated_at, meta_updated_at, reset_at)`, mutate via `set_star(row_id, True)` (simulating mid-push local edit), call `mark_rows_synced([snapshot])`, assert return count `0` and row still has `dirty == 1`; then take fresh snapshot and call `mark_rows_synced([fresh])`, assert return count `1` and `dirty == 0`.
- `test_sync_meta_roundtrip`: `get_sync_meta` / `set_sync_meta` persist across reopening `VocabStore`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_store -v`
Expected: FAIL (missing columns/methods on `VocabStore`).

- [ ] **Step 3: Implement SQLite v3 migration, soft delete, domain timestamps, and sync helpers in `review/store.py`**

- Add `_now_utc()`, `local_iso_to_utc(value)`, `utc_iso_to_local(value)` using `datetime.now(timezone.utc)` / `datetime.fromisoformat()` (treating naive local ISO as system local timezone via `.astimezone(timezone.utc)` and converting UTC back via `.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")`).
- Bump `_SCHEMA_VERSION = 3`; add the 7 new columns to `_SCHEMA` and `_SRS_COLUMNS` (or `_EXTRA_COLUMNS`), and add `CREATE TABLE IF NOT EXISTS sync_meta (key TEXT PRIMARY KEY, value TEXT);`.
- In `_migrate()`:
  - Keep `if user_version < 2:` block strictly preserving v1→v2 `manual_edited = 1` backfill.
  - Add `if user_version < 3:` block backfilling `updated_at` (from `last_seen`/`first_seen` converted via `local_iso_to_utc`, fallback `_now_utc()`), `meta_updated_at = updated_at`, `starred_updated_at = updated_at` when `starred = 1` else `NULL`, `srs_updated_at = updated_at` when `srs_due IS NOT NULL OR COALESCE(srs_reps, 0) > 0 OR COALESCE(srs_lapses, 0) > 0` else `NULL`, `dirty = 1`, and setting `PRAGMA user_version = 3`.
- Update all active read queries (`has_lemma`, `get_saved_lemmas`, `get_unrefined_words`, `all`, `search`, `count`, `due_cards`, `due_count`, `get_by_id`, `get_by_lemma`, `get_study_stats`) to require `deleted_at IS NULL`.
- Update `delete(row_id)` to soft-delete (`UPDATE saved_words SET deleted_at = ?, updated_at = ?, dirty = 1 WHERE id = ? AND deleted_at IS NULL`).
- Update `save(e, overwrite_explanation=False)`:
  - Inside `self._lock`, check existing row by `lemma` (including `deleted_at`).
  - If `row is not None and row["deleted_at"] is not None`: execute resurrection `UPDATE` resetting all fields per Spec Section 5.3 with `reset_at = now_utc`, `meta_updated_at = now_utc`, `updated_at = now_utc`, `deleted_at = NULL`, `srs_updated_at = NULL`, `starred_updated_at = NULL`, `dirty = 1`.
  - If `row is not None` (active): compute `merged_context`, `final_exp`, and determine `meta_changed` (True only if previously empty `gloss`/`reading`/`jlpt` became non-empty, or `final_exp != old_exp`). Update row bumping `seen_count`, `last_seen`, `updated_at = now_utc`, `dirty = 1`, updating `meta_updated_at = now_utc` only if `meta_changed`, leaving `srs_updated_at` and `starred_updated_at` untouched.
  - If `row is None`: `INSERT` with `updated_at = now_utc`, `meta_updated_at = now_utc`, `dirty = 1`.
- Update `update_word`, `update_refined`, `update_refined_by_lemma`, `update_refined_if_unchanged`, `set_star`, `update_srs` to guard `AND deleted_at IS NULL`, set `updated_at = now_utc, dirty = 1`, and set the matching domain timestamp (`meta_updated_at`, `starred_updated_at`, or `srs_updated_at`).
- Add `set_change_listener()`, `_notify_change()` (called strictly AFTER releasing `self._lock` when a mutation actually modified/inserted a row), `get_dirty_rows(limit=0)`, `mark_rows_synced(snapshots)`, `get_sync_meta(key)`, `set_sync_meta(key, value)`.

- [ ] **Step 4: Run new and existing store tests to verify pass**

Run:
```powershell
.venv\Scripts\python.exe -m unittest tests.test_supabase_store tests.test_vocab_store tests.test_release_fixes -v
```
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add review/store.py tests/test_supabase_store.py
git commit -m "feat(store): add SQLite v3 sync schema, soft delete, resurrection, and domain timestamps"
```

---

### Task 3: Deterministic Conflict Merge & `VocabStore.apply_remote_rows()` (`review/store.py`)

**Files:**
- Modify: `review/store.py`
- Test: `tests/test_supabase_store.py`

**Interfaces:**
- Consumes: Task 2 helpers (`_now_utc`, `local_iso_to_utc`, `utc_iso_to_local`, `_merge_contexts`, `_is_structured_explanation`, v3 columns)
- Produces (in `review/store.py`):
  - `merge_word_rows(local: Mapping[str, Any], remote: Mapping[str, Any]) -> dict[str, Any]` (pure function implementing Spec Section 5.4 rules 0, 1, 2)
  - `VocabStore.apply_remote_rows(remote_rows: Sequence[Mapping[str, Any]]) -> dict[str, int]` returning `{"inserted": int, "updated": int, "merged": int, "unchanged": int}`

- [ ] **Step 1: Add failing conflict-merge and `apply_remote_rows` tests to `tests/test_supabase_store.py`**

Add `TestSupabaseMergeAndApply` covering:
- `test_apply_remote_inserts_new_and_overwrites_clean_local_with_dirty_zero`: remote row inserted with `dirty = 0`; clean local row (`dirty = 0`) overwritten with remote fields and stays `dirty = 0` (does NOT trigger change listener).
- `test_merge_preserves_remote_srs_on_pc_resave`: local `dirty=1` re-save (`updated_at=T3`, `srs_updated_at=None`, `seen_count=2`, `context="L1\nL2"`) merged with remote (`updated_at=T2`, `srs_updated_at=T2`, `srs_reps=3`, `srs_due="2026-12-30"`, `seen_count=1`, `context="L1\nR2"`). Assert merged keeps remote SRS (`srs_reps=3`, `srs_due="2026-12-30"`, `srs_updated_at=T2`), `seen_count == 2`, `context` has all 3 unique lines, and `dirty == 1` in `apply_remote_rows()`.
- `test_merge_preserves_remote_star_and_meta_on_pc_resave`: local `dirty=1` re-save (`updated_at=T3`, `starred=0`, `starred_updated_at=None`, `meta_updated_at=T1`, `reading="old"`) merged with remote (`updated_at=T2`, `starred=1`, `starred_updated_at=T2`, `meta_updated_at=T2`, `reading="new"`, `jlpt="N2"`). Assert merged keeps `starred=1`, `reading="new"`, `jlpt="N2"`.
- `test_merge_manual_edited_and_structured_explanation_protection`: (a) one side `manual_edited=1` always beats `manual_edited=0` regardless of `meta_updated_at`; (b) both `manual_edited=1` picks newer `meta_updated_at`; (c) both `manual_edited=0` prefers structured (`[핵심]`/`[문맥]`/`[한자]`) over unstructured.
- `test_merge_delete_vs_active_and_reset_at_generation_dominance`: (a) remote soft-delete with newer `updated_at` deletes local active dirty row; (b) local offline delete→resurrect (`reset_at=T3`, `updated_at=T3`, `deleted_at=None`, `srs_reps=0`, `srs_updated_at=None`, `starred=0`, `manual_edited=0`, `context="fresh"`) merged with stale remote active row (`updated_at=T2 < T3`, `srs_reps=5`, `srs_updated_at=T2`, `starred=1`, `manual_edited=1`, `context="stale"`) adopts the resurrected row completely without inheriting stale SRS/star/manual_edited/context.
- `test_merge_fills_empty_meta_fields_from_older_side`: newer `meta_updated_at` has empty `reading` while older has `"たべる"` → merged keeps `"たべる"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_store.TestSupabaseMergeAndApply -v`
Expected: FAIL (`ImportError: cannot import name 'merge_word_rows'` / missing `apply_remote_rows`).

- [ ] **Step 3: Implement `merge_word_rows()` and `VocabStore.apply_remote_rows()` in `review/store.py`**

- Add `_parse_utc_ts(value: str | None) -> datetime | None` for deterministic UTC timestamp comparison (handles `Z`, `+00:00`, microsecond/millisecond precision).
- Implement `merge_word_rows(local, remote)` strictly following Spec Section 5.4 rules `0`, `1`, and `2` (all timestamps compared via `_parse_utc_ts`; `first_seen`/`last_seen` compared in UTC via `local_iso_to_utc` and stored in local naive format via `utc_iso_to_local`).
- Implement `VocabStore.apply_remote_rows(remote_rows)` inside `self._lock` in a single SQLite transaction:
  - Normalizes incoming remote row values (`starred`/`manual_edited` bool→int, `first_seen`/`last_seen` UTC→local naive via `utc_iso_to_local`).
  - Inserts unknown `lemma` with `dirty = 0`; updates clean local (`dirty == 0`) with `dirty = 0` (skipping write & counting `unchanged` if all synced columns match); merges dirty local (`dirty == 1`) using `merge_word_rows()` and keeps `dirty = 1`.
  - Does NOT invoke `_notify_change()` (preventing pull→push feedback loops).

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_store -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add review/store.py tests/test_supabase_store.py
git commit -m "feat(store): add deterministic field-level conflict merge and apply_remote_rows"
```

---

### Task 4: Zero-Dependency Supabase URL Security, Auth Client & PostgREST Client (`review/supabase_sync.py`)

**Files:**
- Create: `review/supabase_sync.py`
- Test: `tests/test_supabase_sync.py`

**Interfaces:**
- Consumes: `config.py` Supabase constants, `config.APP_DIR`, `review.store._atomic_write_text`, `review.store.local_iso_to_utc`, `review.store.utc_iso_to_local`
- Produces (in `review/supabase_sync.py`):
  - `SupabaseSyncError(RuntimeError)`, `SupabaseAuthError(SupabaseSyncError)`, `SupabaseUserMismatchError(SupabaseSyncError)`
  - `validate_supabase_url(raw_url: str) -> str`
  - `SupabaseConfig(url: str, anon_key: str, email: str, password: str, debounce_sec: float = 2.0, timeout_sec: float = 15.0, session_path: Path = APP_DIR / "supabase_session.json")` + `@classmethod from_env() -> SupabaseConfig | None`
  - `SupabaseAuthClient(config: SupabaseConfig, opener=None, clock=time.time)` with `ensure_session(force_refresh: bool = False) -> dict[str, Any]` (returns `{"access_token", "refresh_token", "expires_at", "user_id", "email", "supabase_url"}`) and `invalidate() -> None`
  - `SupabaseRestClient(config: SupabaseConfig, auth: SupabaseAuthClient, opener=None)` with `pull_since(cursor: str | None, page_size: int = 500) -> tuple[list[dict[str, Any]], str | None]` and `upsert_words(rows: Sequence[Mapping[str, Any]], user_id: str, batch_size: int = 100) -> int`

- [ ] **Step 1: Write failing tests in `tests/test_supabase_sync.py`**

Create `tests/test_supabase_sync.py` with `TestSupabaseSecurityAuthAndRest` covering:
- `test_validate_supabase_url_and_redirect_blocking` *(Review Focus #2)*: verify `https://proj.supabase.co/` → `https://proj.supabase.co`, loopback `http://127.0.0.1:54321` / `http://localhost:54321` / `http://[::1]:54321` accepted; remote `http://proj.supabase.co`, `http://192.168.1.5`, `file:///x`, userinfo `https://u:p@proj.supabase.co`, `?q=1`, `#frag`, invalid port raise `ValueError`. Spin up a local `http.server.HTTPServer` returning HTTP `302`/`307` with `Location: /leaked` and assert `SupabaseAuthClient` & `SupabaseRestClient` fail with `HTTPError(302/307)` without ever hitting `/leaked`.
- `test_auth_password_login_caches_session_and_reuses_until_expiry_margin`: mock opener returning token payload (`expires_in=3600`, `user.id="uuid-1"`). Call `ensure_session()` twice within margin → only 1 HTTP call, session file written atomically to `session_path`. Advance clock within 60s of expiry → calls `grant_type=refresh_token` and updates session file.
- `test_corrupted_or_mismatched_session_cache_falls_back_to_password_login` *(Review Focus #1)*: (a) write `"{bad json"` to `session_path`; (b) write valid JSON with different `email` or `supabase_url`. Assert `ensure_session()` ignores stale/corrupt cache and succeeds via `grant_type=password`.
- `test_rest_retries_once_on_401_then_raises_auth_error`: mock opener returning HTTP 401 on first PostgREST GET, then 200 after refresh → succeeds with 1 retry. Mock opener returning HTTP 401 twice → raises `SupabaseAuthError` without infinite loop.
- `test_rest_pull_since_paginates_and_upsert_batches_with_utc_conversion`: verify `pull_since(cursor=None, page_size=2)` fetches multiple pages ordered by `server_updated_at.asc,id.asc` until final partial page and returns `(all_rows, max_server_updated_at)`. Verify `upsert_words` sends `POST /rest/v1/saved_words?on_conflict=user_id,lemma` with `Prefer: resolution=merge-duplicates,return=minimal`, `apikey`, `Authorization: Bearer ...`, chunks into batches of `batch_size`, injects `user_id`, converts SQLite `starred`/`manual_edited` ints to booleans, and converts naive local `first_seen`/`last_seen` to UTC ISO strings.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_sync.TestSupabaseSecurityAuthAndRest -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'review.supabase_sync'`).

- [ ] **Step 3: Implement `validate_supabase_url`, `SupabaseConfig`, `SupabaseAuthClient`, and `SupabaseRestClient` in `review/supabase_sync.py`**

- Mirror the security pattern in `llm/backend.py` (`_NoRedirectHandler(urllib.request.HTTPRedirectHandler)` raising `HTTPError` on any 3xx; `validate_supabase_url()` checking scheme, loopback IP/hostname via `ipaddress`, rejecting userinfo/query/fragment/invalid port, stripping trailing `/`).
- Implement `SupabaseAuthClient`: load/validate cache against `(url, email)`, reuse if `expires_at - clock() > 60`, else try `grant_type=refresh_token` (if `refresh_token` present), else `grant_type=password`; save session via `_atomic_write_text` (never log tokens/passwords).
- Implement `SupabaseRestClient`:
  - Helper `_request_json(method, path_and_query, payload=None, extra_headers=None)` that calls `auth.ensure_session()`, attaches `apikey` + `Authorization: Bearer <token>`, and on HTTP 401 calls `auth.ensure_session(force_refresh=True)` once and retries once (if still 401 raises `SupabaseAuthError`).
  - `pull_since(cursor, page_size=500)`: builds PostgREST query with `select=*&order=server_updated_at.asc,id.asc&limit={page_size}&offset={offset}` (adding `&server_updated_at=gte.{quote(cursor)}` when `cursor` is non-empty so rows sharing the exact boundary millisecond are never skipped, since `apply_remote_rows` is idempotent), loops until `len(page) < page_size`, returns `(rows, max_server_updated_at)`.
  - `upsert_words(rows, user_id, batch_size=100)`: serializes each SQLite row to Postgres JSON (`user_id`, booleans for `starred`/`manual_edited`, `local_iso_to_utc` for `first_seen`/`last_seen`, empty `srs_due` as `None`), sends in chunks of `batch_size` to `/rest/v1/saved_words?on_conflict=user_id,lemma` with `Prefer: resolution=merge-duplicates,return=minimal`.

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_sync.TestSupabaseSecurityAuthAndRest -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add review/supabase_sync.py tests/test_supabase_sync.py
git commit -m "feat(supabase): add zero-dependency URL validation, Auth client, and PostgREST client"
```

---

### Task 5: `SupabaseSyncManager` Bidirectional Engine, Account Guard & Debounced Worker (`review/supabase_sync.py`)

**Files:**
- Modify: `review/supabase_sync.py`
- Test: `tests/test_supabase_sync.py`

**Interfaces:**
- Consumes: Task 2/3 `VocabStore` sync methods (`get_dirty_rows`, `mark_rows_synced`, `apply_remote_rows`, `get_sync_meta`, `set_sync_meta`), Task 4 `SupabaseConfig`, `SupabaseAuthClient`, `SupabaseRestClient`
- Produces (in `review/supabase_sync.py`):
  - `SyncResult(ok: bool, pulled: int = 0, pushed: int = 0, error: str = "")`
  - `SupabaseSyncManager(vocab: VocabStore, config: SupabaseConfig, auth_client=None, rest_client=None)`:
    - `sync_now() -> SyncResult`
    - `sync_async(on_done: Callable[[SyncResult], None] | None = None) -> bool`
    - `schedule_sync() -> None` (debounced `config.debounce_sec` trigger calling `sync_now()`, coalescing bursts)
    - `stop(flush: bool = True, timeout_sec: float = 3.0) -> None`
    - `is_syncing() -> bool`

- [ ] **Step 1: Add failing `SupabaseSyncManager` tests to `tests/test_supabase_sync.py`**

Add `TestSupabaseSyncManager` covering:
- `test_full_pull_merge_push_cycle_and_watermark_safety`: seed local dirty word + fake remote server with 1 new remote word (`server_updated_at="2026-12-20T09:00:00.000Z"`) and 1 overlapping word. Run `sync_now()`. Assert `res.ok is True`, `res.pulled == 2`, `res.pushed == 2` (or exact dirty count), `sync_meta["last_synced_user_id"] == user_id`, `sync_meta["last_pulled_at"] == "2026-12-20T09:00:00.000Z"` (strictly from Pull, NOT advanced by Push's later server time), and all pushed rows now have `dirty == 0`.
- `test_same_timestamp_cursor_and_local_utc_roundtrip` *(Review Focus #5)*: two remote rows share identical `server_updated_at="2026-12-20T09:00:00.500Z"`, second arrives at same timestamp; assert `gte` cursor pull fetches it without duplication and local naive `first_seen`/`last_seen` survives local→push(UTC)→pull(local) identically to the second.
- `test_user_id_mismatch_blocks_sync_without_touching_remote`: pre-populate `sync_meta["last_synced_user_id"] = "user-A"`, authenticate as `"user-B"`. Run `sync_now()`. Assert `res.ok is False`, `"계정"` or `"user"` in `res.error`, zero Pull/Push HTTP calls made, local `dirty` rows unchanged.
- `test_push_preserves_dirty_when_row_edited_mid_flight` *(Review Focus #3)*: fake `upsert_words` modifies the same lemma in `store` during the HTTP call. Assert after `sync_now()` that row remains `dirty == 1`.
- `test_debounce_coalesces_burst_and_stop_flushes`: configure `debounce_sec=0.05`, connect `vocab.set_change_listener(mgr.schedule_sync)`, save 5 words rapidly → assert `sync_now` runs once (not 5 times) and clears all dirty rows. Save 1 more word and immediately call `mgr.stop(flush=True, timeout_sec=2.0)` → assert dirty word flushed before `stop()` returns.
- `test_network_failure_preserves_dirty_and_stop_respects_timeout` *(Review Focus #4)*: (a) fake `pull_since` raises `urllib.error.URLError("offline")` → `sync_now()` returns `SyncResult(ok=False, error=...)`, does not raise, dirty rows stay `dirty == 1`; (b) fake `pull_since` sleeps 5 seconds → `stop(flush=True, timeout_sec=0.2)` returns in `< 1.0s` without hanging.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_sync.TestSupabaseSyncManager -v`
Expected: FAIL (`ImportError: cannot import name 'SupabaseSyncManager'`).

- [ ] **Step 3: Implement `SyncResult` and `SupabaseSyncManager` in `review/supabase_sync.py`**

- Serialize sync runs with `self._sync_lock = threading.Lock()` (and `_state_lock` for `_stopped`, `_timer`, `_active_thread`, `_pending_resync`).
- `sync_now()`:
  1. Acquire `_sync_lock`, return `SyncResult(ok=False, error="동기화 중지됨")` if stopped.
  2. `session = self._auth.ensure_session()`, check `user_id = session["user_id"]`.
  3. Read `last_user = self._vocab.get_sync_meta("last_synced_user_id")`. If `last_user` and `last_user != user_id`, return `SyncResult(ok=False, error="로컬 단어장이 다른 Supabase 계정과 연결되어 있습니다.")` without pulling or pushing.
  4. **Pull**: `cursor = self._vocab.get_sync_meta("last_pulled_at")`; `remote_rows, max_server_ts = self._rest.pull_since(cursor)`. If `remote_rows`, call `stats = self._vocab.apply_remote_rows(remote_rows)` (`pulled = stats["inserted"] + stats["updated"] + stats["merged"]`). If `max_server_ts`, call `self._vocab.set_sync_meta("last_pulled_at", max_server_ts)`.
  5. **Push**: `dirty_rows = self._vocab.get_dirty_rows()`. Snapshot `(r["lemma"], r["updated_at"], r["srs_updated_at"], r["starred_updated_at"], r["meta_updated_at"], r["reset_at"])` for each row. If `dirty_rows`, call `pushed = self._rest.upsert_words(dirty_rows, user_id)` and `self._vocab.mark_rows_synced(snapshots)`.
  6. If not `last_user`: `self._vocab.set_sync_meta("last_synced_user_id", user_id)`.
  7. Catch `SupabaseAuthError`, `urllib.error.URLError`, `urllib.error.HTTPError`, `TimeoutError`, `OSError`, `ValueError`, `SupabaseSyncError` and return `SyncResult(ok=False, error=...)` (never leaking passwords/tokens).
- `schedule_sync()`: cancel existing `threading.Timer` and start a new daemon `threading.Timer(self._config.debounce_sec, self._run_debounced)` if not stopped.
- `sync_async(on_done=None)`: launch daemon thread calling `sync_now()` and invoking `on_done(result)` if provided (if already syncing, mark `_pending_resync = True` or serialize cleanly).
- `stop(flush=True, timeout_sec=3.0)`: mark `_stopped = True`, cancel pending debounce timer; if `flush` and self._vocab.get_dirty_rows(limit=1), spawn a daemon flush thread running `_sync_once_for_shutdown()` and `join(timeout=timeout_sec)` so shutdown never hangs past `timeout_sec`.

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv\Scripts\python.exe -m unittest tests.test_supabase_sync -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add review/supabase_sync.py tests/test_supabase_sync.py
git commit -m "feat(supabase): add SupabaseSyncManager with account guard, debounce, and clean shutdown flush"
```

---

### Task 6: `ReviewWindow` UI Integration, `main.py` Lifecycle Wiring, `README.md` & Full Verification

**Files:**
- Modify: `review/view.py:181-315,650-680,840-859`
- Modify: `main.py:30-55,150-185,620-670,700-770`
- Modify: `README.md`
- Test: `tests/test_supabase_ui_and_main.py`

**Interfaces:**
- Consumes: `config.is_supabase_configured`, `review.supabase_sync.SupabaseConfig`, `SupabaseSyncManager`, `SyncResult`
- Produces:
  - `ReviewWindow(vocab, explainer=None, sync_manager=None)` with `self._btn_supabase_sync`, `_supabase_sync_finished = Signal(str, bool)`, `_sync_supabase()`, `_on_supabase_sync_finished(status: str, should_reload: bool)`
  - `main._shutdown_resources(..., sync_manager=None, vocab=None, ...)` calling `sync_manager.stop(flush=True, timeout_sec=3.0)` before `vocab.close()`

- [ ] **Step 1: Add failing UI & `main.py` integration tests to `tests/test_supabase_ui_and_main.py`**

Add `TestReviewWindowAndMainSupabaseIntegration` (with headless Qt setup `QT_QPA_PLATFORM=offscreen`, `QApplication.instance() or QApplication([])`, and `store.close()` in `finally`) covering:
- `test_review_window_supabase_button_runs_sync_and_reloads_on_pull`: construct `ReviewWindow(store, sync_manager=fake_mgr)` where `fake_mgr.sync_now()` inserts a word into `store` and returns `SyncResult(ok=True, pulled=1, pushed=0)`. Click `_btn_supabase_sync` (or call `_sync_supabase()`), wait/process Qt events, assert `_btn_supabase_sync.isEnabled()` returns `True`, `_count.text()` shows `Supabase` sync summary, and `len(win._card_widgets) == 1`.
- `test_review_window_unconfigured_supabase_shows_hint`: construct `ReviewWindow(store, sync_manager=None)`. Assert `_btn_supabase_sync` exists, clicking it does not raise and displays `.env` setup hint in `_count`.
- `test_review_window_show_event_triggers_async_sync`: construct `ReviewWindow(store, sync_manager=fake_mgr)`, call `win.show()` + `processEvents()`, assert `fake_mgr.sync_async` called once.
- `test_shutdown_resources_stops_sync_manager_before_closing_vocab`: pass mock `sync_manager` and mock `vocab` recording call order to `main._shutdown_resources(sync_manager=sm, vocab=v)`. Assert call order is `["sync_stop", "vocab_close"]` and `stop` received `flush=True`.

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:QT_QPA_PLATFORM='offscreen'
.venv\Scripts\python.exe -m unittest tests.test_supabase_ui_and_main -v
```
Expected: FAIL (`TypeError: ReviewWindow.__init__() got an unexpected keyword argument 'sync_manager'`).

- [ ] **Step 3: Wire `review/view.py`, `main.py`, and `README.md`**

- In `review/view.py`:
  - Add `_supabase_sync_finished = Signal(str, bool)` next to `_anki_sync_finished`.
  - Update `ReviewWindow.__init__(self, vocab, explainer=None, sync_manager=None)`: store `self._sync_manager = sync_manager`, connect `_supabase_sync_finished` to `_on_supabase_sync_finished`, add `self._btn_supabase_sync = QPushButton("Supabase 동기화")` next to `self._btn_ankiconnect` in `top1` connected to `self._sync_supabase`.
  - Implement `_sync_supabase()`: if `self._sync_manager is None`, set `self._count.setText("Supabase 미설정 (.env에 SUPABASE_URL/KEY/EMAIL/PASSWORD 입력)")` and return; otherwise disable button, set `"Supabase 동기화 중…"`, and call `self._sync_manager.sync_async(on_done=self._emit_supabase_sync_result)` (or start daemon thread calling `sync_now()`).
  - Implement `_emit_supabase_sync_result(res)` (safe to call from worker thread: formats status string and emits `_supabase_sync_finished.emit(status, bool(res.ok and res.pulled > 0))`).
  - Implement `_on_supabase_sync_finished(status, should_reload)`: re-enable button, if `should_reload` call `self.reload()`, then set `self._count.setText(status)`.
  - In `showEvent(e)`: if `self._sync_manager is not None`, trigger `self._sync_manager.sync_async(on_done=self._emit_supabase_sync_result)`.
- In `main.py`:
  - Import `is_supabase_configured` from `config` and `SupabaseConfig`, `SupabaseSyncManager` from `review.supabase_sync`.
  - In `_selftest()`: print `supabase {'cfg' if is_supabase_configured() else 'X'}` (no network calls).
  - In `_shutdown_resources(..., sync_manager=None, ...)`: call `sync_manager.stop(flush=True, timeout_sec=3.0)` before closing `explainer` and `vocab`.
  - In `main()`: after `vocab = VocabStore()`, if `is_supabase_configured()`: construct `cfg = SupabaseConfig.from_env()` and `sync_manager = SupabaseSyncManager(vocab, cfg)` (catching `ValueError` on invalid URL and printing a clear warning to `stderr` while keeping app running offline), wire `vocab.set_change_listener(sync_manager.schedule_sync)`, and kick off `sync_manager.sync_async()`. Include `Supabase:{'O' if sync_manager else 'X'}` in startup banner. Pass `sync_manager=sync_manager` to `ReviewWindow(vocab, explainer=explainer, sync_manager=sync_manager)` and `_shutdown_resources(...)`.
- In `README.md`:
  - Add Supabase environment variables to the `.env` table and a concise "Supabase 단어장 양방향 동기화" subsection explaining `supabase/schema.sql` setup, `.env` keys, offline-first behavior, and future standalone app compatibility.

- [ ] **Step 4: Run full verification suite**

Run:
```powershell
$env:QT_QPA_PLATFORM='offscreen'
.venv\Scripts\python.exe -m unittest tests.test_supabase_store tests.test_supabase_sync tests.test_supabase_ui_and_main tests.test_vocab_store tests.test_release_fixes tests.test_openai_url_security -v
.venv\Scripts\ruff.exe check .
.venv\Scripts\python.exe main.py --selftest
```
Expected:
- All unit & UI tests PASS.
- `ruff check .` exits 0 with no errors.
- `main.py --selftest` prints `SELFTEST OK` including `supabase ...` and exits 0.

- [ ] **Step 5: Commit**

```powershell
git add review/view.py main.py README.md tests/test_supabase_ui_and_main.py
git commit -m "feat(supabase): integrate sync manager into ReviewWindow, app lifecycle, and README"
```
