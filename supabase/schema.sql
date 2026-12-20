-- screen-translater Supabase (PostgreSQL) 클라우드 동기화 스키마
-- Supabase SQL Editor에 그대로 붙여 넣어 실행할 수 있습니다.
-- 주의: llm_cache.db 는 로컬 전용 캐시로 동기화 대상에서 제외됩니다.

-- =====================================================================
-- 1. 단어장 (mutable, updated_at 기준 LWW + deleted_at 소프트 삭제)
-- =====================================================================
CREATE TABLE IF NOT EXISTS public.saved_words (
    sync_id      UUID PRIMARY KEY,
    user_id      TEXT NOT NULL,
    lemma        TEXT NOT NULL,
    surface      TEXT NOT NULL DEFAULT '',
    reading      TEXT NOT NULL DEFAULT '',
    pos          TEXT NOT NULL DEFAULT '',
    gloss        TEXT NOT NULL DEFAULT '',
    explanation  TEXT NOT NULL DEFAULT '',
    context      TEXT NOT NULL DEFAULT '',
    seen_count   INTEGER NOT NULL DEFAULT 1,
    first_seen   TEXT,
    last_seen    TEXT,
    starred      INTEGER NOT NULL DEFAULT 0,
    srs_due      TEXT,
    srs_interval INTEGER NOT NULL DEFAULT 0,
    srs_ease     DOUBLE PRECISION NOT NULL DEFAULT 2.5,
    srs_reps     INTEGER NOT NULL DEFAULT 0,
    srs_lapses   INTEGER NOT NULL DEFAULT 0,
    jlpt         TEXT NOT NULL DEFAULT '',
    refined      INTEGER NOT NULL DEFAULT 0,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at   TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_words_user_lemma
    ON public.saved_words (user_id, lemma);
CREATE INDEX IF NOT EXISTS idx_saved_words_user_updated
    ON public.saved_words (user_id, updated_at DESC);

-- =====================================================================
-- 2. SRS 정밀 복습 로그 (immutable append-only, sync_id 기준 중복 무시)
-- =====================================================================
CREATE TABLE IF NOT EXISTS public.review_logs (
    sync_id            UUID PRIMARY KEY,
    user_id            TEXT NOT NULL,
    card_id            INTEGER NOT NULL,
    card_sync_id       TEXT NOT NULL DEFAULT '',
    reviewed_at_ms     BIGINT NOT NULL,
    rating             INTEGER NOT NULL,
    elapsed_days       DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    scheduled_days     INTEGER NOT NULL DEFAULT 0,
    answer_time_ms     INTEGER NOT NULL DEFAULT 0,
    grade_time_ms      INTEGER NOT NULL DEFAULT 0,
    daily_review_count INTEGER NOT NULL DEFAULT 0,
    daily_new_count    INTEGER NOT NULL DEFAULT 0,
    sibling_group_id   TEXT NOT NULL DEFAULT '',
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at         TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_review_logs_user_updated
    ON public.review_logs (user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_review_logs_user_reviewed_at
    ON public.review_logs (user_id, reviewed_at_ms DESC);

-- =====================================================================
-- 3. 서사 메모리 대사 로그 (immutable append-only, sync_id 기준 중복 무시)
-- =====================================================================
CREATE TABLE IF NOT EXISTS public.dialogue_log (
    sync_id         UUID PRIMARY KEY,
    user_id         TEXT NOT NULL,
    session_id      TEXT NOT NULL DEFAULT '',
    game_title      TEXT NOT NULL DEFAULT 'default',
    turn_idx        INTEGER NOT NULL,
    speaker_id      TEXT NOT NULL DEFAULT '',
    source_text     TEXT NOT NULL,
    translated_text TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_dialogue_log_user_updated
    ON public.dialogue_log (user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_dialogue_log_user_game_turn
    ON public.dialogue_log (user_id, game_title, turn_idx DESC);

-- =====================================================================
-- 4. 서사 메모리 Bi-Temporal 엔티티 상태 (mutable, LWW + 소프트 삭제)
-- =====================================================================
CREATE TABLE IF NOT EXISTS public.entity_states (
    sync_id         UUID PRIMARY KEY,
    user_id         TEXT NOT NULL,
    game_title      TEXT NOT NULL DEFAULT 'default',
    entity_name     TEXT NOT NULL,
    target_entity   TEXT NOT NULL DEFAULT '',
    attribute       TEXT NOT NULL,
    value           TEXT NOT NULL,
    valid_from_turn INTEGER NOT NULL,
    valid_to_turn   INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_entity_states_user_updated
    ON public.entity_states (user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_entity_states_user_active
    ON public.entity_states (user_id, game_title, entity_name)
    WHERE valid_to_turn IS NULL AND deleted_at IS NULL;

-- =====================================================================
-- 5. Row Level Security (RLS) 정책 템플릿
--    Supabase Auth 사용 시 auth.uid()::text = user_id 조건으로 보호합니다.
--    (개인용 Anon/Custom Header 사용 시 프로젝트 보안 정책에 맞게 조정하세요.)
-- =====================================================================
ALTER TABLE public.saved_words ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.review_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.dialogue_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.entity_states ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['saved_words', 'review_logs', 'dialogue_log', 'entity_states']
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_owner_all', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR ALL USING (auth.uid()::text = user_id) WITH CHECK (auth.uid()::text = user_id)',
            tbl || '_owner_all',
            tbl
        );
    END LOOP;
END
$$;

-- =====================================================================
-- 6. 서버 측 Last-Write-Wins(LWW) 보호 트리거
--    오래된 오프라인 디바이스의 push가 더 최신 원격 레코드를 덮어쓰지 못하게 차단
-- =====================================================================
CREATE OR REPLACE FUNCTION public.enforce_lww_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.updated_at < OLD.updated_at THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_saved_words_lww ON public.saved_words;
CREATE TRIGGER trg_saved_words_lww
    BEFORE UPDATE ON public.saved_words
    FOR EACH ROW EXECUTE FUNCTION public.enforce_lww_updated_at();

DROP TRIGGER IF EXISTS trg_dialogue_log_lww ON public.dialogue_log;
CREATE TRIGGER trg_dialogue_log_lww
    BEFORE UPDATE ON public.dialogue_log
    FOR EACH ROW EXECUTE FUNCTION public.enforce_lww_updated_at();

DROP TRIGGER IF EXISTS trg_entity_states_lww ON public.entity_states;
CREATE TRIGGER trg_entity_states_lww
    BEFORE UPDATE ON public.entity_states
    FOR EACH ROW EXECUTE FUNCTION public.enforce_lww_updated_at();
