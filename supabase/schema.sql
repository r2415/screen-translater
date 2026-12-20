-- Supabase Postgres schema for screen-translater vocabulary sync.
-- Idempotent script: safe to run once or re-run in the Supabase SQL Editor.

CREATE TABLE IF NOT EXISTS public.saved_words (
  id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id            UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  lemma              TEXT NOT NULL,
  surface            TEXT NOT NULL DEFAULT '',
  reading            TEXT NOT NULL DEFAULT '',
  pos                TEXT NOT NULL DEFAULT '',
  gloss              TEXT NOT NULL DEFAULT '',
  explanation        TEXT NOT NULL DEFAULT '',
  context            TEXT NOT NULL DEFAULT '',
  seen_count         INTEGER NOT NULL DEFAULT 1,
  first_seen         TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen          TIMESTAMPTZ NOT NULL DEFAULT now(),
  starred            BOOLEAN NOT NULL DEFAULT false,
  srs_due            DATE,
  srs_interval       INTEGER NOT NULL DEFAULT 0,
  srs_ease           DOUBLE PRECISION NOT NULL DEFAULT 2.5,
  srs_reps           INTEGER NOT NULL DEFAULT 0,
  srs_lapses         INTEGER NOT NULL DEFAULT 0,
  jlpt               TEXT NOT NULL DEFAULT '',
  manual_edited      BOOLEAN NOT NULL DEFAULT false,
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  srs_updated_at     TIMESTAMPTZ,
  starred_updated_at TIMESTAMPTZ,
  meta_updated_at    TIMESTAMPTZ,
  deleted_at         TIMESTAMPTZ,
  reset_at           TIMESTAMPTZ,
  server_updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT saved_words_user_lemma_unique UNIQUE (user_id, lemma)
);

CREATE INDEX IF NOT EXISTS idx_saved_words_user_server_updated
  ON public.saved_words (user_id, server_updated_at, id);

CREATE INDEX IF NOT EXISTS idx_saved_words_user_active
  ON public.saved_words (user_id, last_seen DESC)
  WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_saved_words_user_due
  ON public.saved_words (user_id, srs_due)
  WHERE deleted_at IS NULL;

CREATE OR REPLACE FUNCTION public.set_saved_words_server_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.server_updated_at := clock_timestamp();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_saved_words_server_updated_at ON public.saved_words;
CREATE TRIGGER trg_saved_words_server_updated_at
  BEFORE INSERT OR UPDATE ON public.saved_words
  FOR EACH ROW
  EXECUTE FUNCTION public.set_saved_words_server_updated_at();

ALTER TABLE public.saved_words ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS saved_words_select_own ON public.saved_words;
CREATE POLICY saved_words_select_own
  ON public.saved_words FOR SELECT
  USING (auth.uid() = user_id);

DROP POLICY IF EXISTS saved_words_insert_own ON public.saved_words;
CREATE POLICY saved_words_insert_own
  ON public.saved_words FOR INSERT
  WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS saved_words_update_own ON public.saved_words;
CREATE POLICY saved_words_update_own
  ON public.saved_words FOR UPDATE
  USING (auth.uid() = user_id)
  WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS saved_words_delete_own ON public.saved_words;
CREATE POLICY saved_words_delete_own
  ON public.saved_words FOR DELETE
  USING (auth.uid() = user_id);
