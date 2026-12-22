-- Supabase Postgres schema for screen-translater vocabulary sync.
-- Idempotent script: safe to run once or re-run in the Supabase SQL Editor.

BEGIN;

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
  refine_policy_updated_at TIMESTAMPTZ,
  explanation_updated_at TIMESTAMPTZ,
  explanation_edited BOOLEAN,
  pending_refinement TEXT,
  pending_refinement_at TIMESTAMPTZ,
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

CREATE SEQUENCE IF NOT EXISTS public.saved_words_server_revision_seq AS BIGINT CACHE 1;
ALTER TABLE public.saved_words ADD COLUMN IF NOT EXISTS refine_policy_updated_at TIMESTAMPTZ;
ALTER TABLE public.saved_words ADD COLUMN IF NOT EXISTS explanation_updated_at TIMESTAMPTZ;
ALTER TABLE public.saved_words ADD COLUMN IF NOT EXISTS explanation_edited BOOLEAN;
ALTER TABLE public.saved_words ADD COLUMN IF NOT EXISTS pending_refinement TEXT;
ALTER TABLE public.saved_words ADD COLUMN IF NOT EXISTS pending_refinement_at TIMESTAMPTZ;
ALTER TABLE public.saved_words ADD COLUMN IF NOT EXISTS server_revision BIGINT;
DROP TRIGGER IF EXISTS trg_saved_words_server_updated_at ON public.saved_words;
UPDATE public.saved_words
SET server_revision = nextval('public.saved_words_server_revision_seq')
WHERE server_revision IS NULL;
ALTER TABLE public.saved_words ALTER COLUMN server_revision SET NOT NULL;
ALTER SEQUENCE public.saved_words_server_revision_seq OWNED BY public.saved_words.server_revision;
REVOKE ALL ON SEQUENCE public.saved_words_server_revision_seq FROM PUBLIC, anon, authenticated;

CREATE INDEX IF NOT EXISTS idx_saved_words_user_revision
  ON public.saved_words (user_id, server_revision);

CREATE OR REPLACE FUNCTION public.lock_saved_words_write()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  -- Allocate revisions under one transaction lock, before taking any row locks.
  -- A higher revision can only become visible after the preceding writer commits or aborts.
  PERFORM pg_advisory_xact_lock(184513723, 1);
  RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_saved_words_write_lock ON public.saved_words;
CREATE TRIGGER trg_saved_words_write_lock
  BEFORE INSERT OR UPDATE OR DELETE ON public.saved_words
  FOR EACH STATEMENT
  EXECUTE FUNCTION public.lock_saved_words_write();

CREATE OR REPLACE FUNCTION public.set_saved_words_server_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
  pull_cutoff TEXT := nullif(current_setting('request.headers', true), '')::jsonb
    ->> 'x-screen-translater-pull-cutoff';
BEGIN
  IF TG_OP = 'UPDATE' AND pull_cutoff IS NOT NULL THEN
    IF OLD.server_revision > pull_cutoff::bigint THEN
      RAISE SQLSTATE 'PT409' USING MESSAGE = 'A saved word changed since the last pull';
    END IF;
  END IF;
  NEW.server_updated_at := clock_timestamp();
  NEW.server_revision := nextval('public.saved_words_server_revision_seq');
  RETURN NEW;
END;
$$;

CREATE TRIGGER trg_saved_words_server_updated_at
  BEFORE INSERT OR UPDATE ON public.saved_words
  FOR EACH ROW
  EXECUTE FUNCTION public.set_saved_words_server_updated_at();

REVOKE ALL ON FUNCTION public.set_saved_words_server_updated_at() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.lock_saved_words_write() FROM PUBLIC, anon, authenticated;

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

NOTIFY pgrst, 'reload schema';

COMMIT;
