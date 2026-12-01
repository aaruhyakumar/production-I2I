-- ============================================================================
-- Ink2Insights — Idempotent Supabase Cloud Schema Patch
-- Run this in Supabase Dashboard -> SQL Editor to bring live Supabase Cloud
-- 100% in sync with backend/migrations/supabase_final_schema.sql.
-- Safe to re-run multiple times (uses IF NOT EXISTS).
-- ============================================================================

-- 0. Ensure communities has creator_id, slug, is_active, updated_at
ALTER TABLE IF EXISTS public.communities
    ADD COLUMN IF NOT EXISTS creator_id UUID,
    ADD COLUMN IF NOT EXISTS slug TEXT,
    ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW();

-- 1. Ensure camps has camp_code, is_archived & status for cross-device camp join/archiving
ALTER TABLE IF EXISTS public.camps
    ADD COLUMN IF NOT EXISTS camp_code TEXT,
    ADD COLUMN IF NOT EXISTS is_archived BOOLEAN DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'active',
    ADD COLUMN IF NOT EXISTS date_str TEXT DEFAULT 'Today',
    ADD COLUMN IF NOT EXISTS expected_records INTEGER DEFAULT 100,
    ADD COLUMN IF NOT EXISTS location TEXT DEFAULT 'Outreach',
    ADD COLUMN IF NOT EXISTS target_group TEXT DEFAULT 'paediatric';

CREATE UNIQUE INDEX IF NOT EXISTS idx_camps_camp_code_unique
    ON public.camps(camp_code)
    WHERE camp_code IS NOT NULL;

-- 2. Ensure default "Outside Camp" bucket exists for camp_default records
INSERT INTO public.camps (id, name, date_str, expected_records, location, community_id, target_group, status)
SELECT
    '00000000-0000-0000-0000-000000000001',
    'General Health Screening Camp',
    'Today',
    100,
    'Outreach',
    id,
    'paediatric',
    'active'
FROM public.communities
ORDER BY created_at ASC
LIMIT 1
ON CONFLICT (id) DO NOTHING;

-- 3. Ensure paediatric_records has optional v9.7/longitudinal columns
ALTER TABLE IF EXISTS public.paediatric_records
    ADD COLUMN IF NOT EXISTS doctor_advice TEXT,
    ADD COLUMN IF NOT EXISTS student_id TEXT,
    ADD COLUMN IF NOT EXISTS screening_event_id TEXT;

-- 4. Ensure camp_live_events exists for zero-PHI realtime camp notifications
CREATE TABLE IF NOT EXISTS public.camp_live_events (
    event_id BIGSERIAL PRIMARY KEY,
    camp_id UUID NOT NULL,
    community_id UUID NOT NULL,
    event_type TEXT NOT NULL,
    sequence_num BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_live_events_cursor
    ON public.camp_live_events(camp_id, event_id);
CREATE INDEX IF NOT EXISTS idx_live_events_comm
    ON public.camp_live_events(community_id);

-- 5. Ensure camp_members exists for worker camp-code assignments
CREATE TABLE IF NOT EXISTS public.camp_members (
    id TEXT PRIMARY KEY,
    camp_id UUID NOT NULL REFERENCES public.camps(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    community_id UUID,
    role TEXT NOT NULL DEFAULT 'worker',
    joined_via TEXT DEFAULT 'camp_code',
    is_active BOOLEAN DEFAULT TRUE,
    joined_at TIMESTAMPTZ DEFAULT NOW()
);

ALTER TABLE IF EXISTS public.camp_members
    ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'worker';

CREATE UNIQUE INDEX IF NOT EXISTS idx_camp_members_unique
    ON public.camp_members(camp_id, user_id);

-- 6. Reload PostgREST schema cache so new columns/tables are immediately visible
NOTIFY pgrst, 'reload schema';
