-- =============================================================================
-- skill-base (v2s) — Standalone Supabase Quality-Filtering Guardrails Patch
-- =============================================================================
-- Idempotent migration adding:
--   1. `curator_verified` and `ymyl_flagged` columns on `public.skills`.
--   2. Curator helper (`public.is_curator()`), curator-only RLS update policy,
--      and a BEFORE INSERT/UPDATE trigger guard preventing regular users from
--      self-setting or tampering with `curator_verified`.
--   3. `public.skill_reports` table with strict Row-Level Security (RLS) so
--      authenticated users can submit and view their own reports while
--      curators and `service_role` can review and update report status.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. Add quality-filtering columns on public.skills
-- -----------------------------------------------------------------------------

ALTER TABLE public.skills
  ADD COLUMN IF NOT EXISTS curator_verified boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS ymyl_flagged boolean NOT NULL DEFAULT false;

CREATE INDEX IF NOT EXISTS idx_skills_curator_verified
  ON public.skills (curator_verified)
  WHERE curator_verified = true;

CREATE INDEX IF NOT EXISTS idx_skills_ymyl_flagged
  ON public.skills (ymyl_flagged)
  WHERE ymyl_flagged = true;

-- -----------------------------------------------------------------------------
-- 2. Curator privilege check + trigger & RLS guard for curator_verified
-- -----------------------------------------------------------------------------
-- Trusts only server-controlled JWT app_metadata claims (never user_metadata),
-- Supabase `service_role`, or database admin roles.

CREATE OR REPLACE FUNCTION public.is_curator()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, auth
AS $$
  SELECT
    current_user IN ('postgres', 'supabase_admin')
    OR coalesce(auth.role() = 'service_role', false)
    OR coalesce((auth.jwt() -> 'app_metadata' ->> 'role') = 'curator', false)
    OR coalesce((auth.jwt() -> 'app_metadata' ->> 'is_curator')::boolean, false);
$$;

REVOKE ALL ON FUNCTION public.is_curator() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.is_curator() TO authenticated, service_role;

CREATE OR REPLACE FUNCTION public.guard_curator_verified()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, auth
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.curator_verified IS TRUE AND NOT public.is_curator() THEN
      RAISE EXCEPTION 'Only curators or service_role may set curator_verified = true.'
        USING ERRCODE = '42501';
    END IF;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NEW.curator_verified IS DISTINCT FROM OLD.curator_verified
       AND NOT public.is_curator() THEN
      RAISE EXCEPTION 'Only curators or service_role may modify curator_verified.'
        USING ERRCODE = '42501';
    END IF;
  END IF;

  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_skills_guard_curator_verified ON public.skills;

CREATE TRIGGER trg_skills_guard_curator_verified
  BEFORE INSERT OR UPDATE ON public.skills
  FOR EACH ROW
  EXECUTE FUNCTION public.guard_curator_verified();

-- Ensure RLS is enabled on public.skills and allow curators to moderate rows
ALTER TABLE public.skills ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS skills_curator_update ON public.skills;
CREATE POLICY skills_curator_update
  ON public.skills
  FOR UPDATE
  TO authenticated
  USING (public.is_curator())
  WITH CHECK (public.is_curator());

-- -----------------------------------------------------------------------------
-- 3. Lightweight Human Moderation: public.skill_reports table + strict RLS
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.skill_reports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  skill_id uuid NOT NULL REFERENCES public.skills(id) ON DELETE CASCADE,
  reporter_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  reason text NOT NULL
    CHECK (reason IN ('inaccurate', 'unsafe_or_ymyl', 'spam_or_duplicate', 'broken_steps', 'other')),
  details text DEFAULT ''
    CHECK (char_length(coalesce(details, '')) <= 2000),
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'reviewing', 'resolved', 'dismissed')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_skill_reports_skill_id
  ON public.skill_reports (skill_id);

CREATE INDEX IF NOT EXISTS idx_skill_reports_reporter_id
  ON public.skill_reports (reporter_id);

CREATE INDEX IF NOT EXISTS idx_skill_reports_status_created
  ON public.skill_reports (status, created_at DESC);

ALTER TABLE public.skill_reports ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.skill_reports FROM anon, authenticated;
GRANT SELECT, INSERT ON TABLE public.skill_reports TO authenticated;
GRANT UPDATE (status, details) ON TABLE public.skill_reports TO authenticated;
GRANT ALL ON TABLE public.skill_reports TO service_role;

-- Authenticated users can submit reports only as themselves (initial status 'open')
DROP POLICY IF EXISTS skill_reports_insert_own ON public.skill_reports;
CREATE POLICY skill_reports_insert_own
  ON public.skill_reports
  FOR INSERT
  TO authenticated
  WITH CHECK (
    auth.uid() = reporter_id
    AND status = 'open'
  );

-- Authenticated users can view only their own submitted reports
DROP POLICY IF EXISTS skill_reports_select_own ON public.skill_reports;
CREATE POLICY skill_reports_select_own
  ON public.skill_reports
  FOR SELECT
  TO authenticated
  USING (auth.uid() = reporter_id);

-- Curators can view all reports for moderation review (service_role bypasses RLS)
DROP POLICY IF EXISTS skill_reports_curator_select ON public.skill_reports;
CREATE POLICY skill_reports_curator_select
  ON public.skill_reports
  FOR SELECT
  TO authenticated
  USING (public.is_curator());

-- Curators can review and update report status (service_role bypasses RLS)
DROP POLICY IF EXISTS skill_reports_curator_update ON public.skill_reports;
CREATE POLICY skill_reports_curator_update
  ON public.skill_reports
  FOR UPDATE
  TO authenticated
  USING (public.is_curator())
  WITH CHECK (public.is_curator());

COMMIT;
