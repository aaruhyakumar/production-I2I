-- ============================================================================
-- INK 2 INSIGHT — COMPLETE CONSOLIDATED SUPABASE SCHEMA (FRESH PROJECT)
-- ============================================================================
-- NOTE: If a previous partial run failed, reset the public schema first:
--   DROP SCHEMA public CASCADE; CREATE SCHEMA public;
--   GRANT ALL ON SCHEMA public TO postgres, anon, authenticated, service_role;
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "uuid-ossp" SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS "pgcrypto" SCHEMA extensions;


-- =============================================================================
-- INK2INSIGHTS (I2I) — STAGING DATABASE FOUNDATION SCHEMA
-- Migration: 001_initial_schema.sql
-- Target: Supabase PostgreSQL (Staging: ktagitgsggysrlizwhtv)
-- Compatibility: Option B Architecture, Flask API, Android Scanner & Web
-- =============================================================================

-- Enable required cryptographic extensions
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- -----------------------------------------------------------------------------
-- TENANT CONTEXT & AUTHENTICATION HELPER FUNCTIONS (STABLE, SAFE)
-- -----------------------------------------------------------------------------
-- Extracts tenant community_id from transaction config or verified JWT claims
CREATE OR REPLACE FUNCTION public.current_community_id()
RETURNS UUID STABLE LANGUAGE sql AS $$
    SELECT CASE
        WHEN COALESCE(
            NULLIF(current_setting('app.community_id', true), ''),
            NULLIF(auth.jwt() -> 'app_metadata' ->> 'community_id', ''),
            NULLIF(auth.jwt() ->> 'community_id', '')
        ) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        THEN COALESCE(
            NULLIF(current_setting('app.community_id', true), ''),
            NULLIF(auth.jwt() -> 'app_metadata' ->> 'community_id', ''),
            NULLIF(auth.jwt() ->> 'community_id', '')
        )::UUID
        ELSE NULL::UUID
    END;
$$;

-- Extracts user role from transaction config or verified JWT claims
CREATE OR REPLACE FUNCTION public.current_user_role()
RETURNS TEXT STABLE LANGUAGE sql AS $$
    SELECT COALESCE(
        NULLIF(current_setting('app.user_role', true), ''),
        (NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'role'),
        (NULLIF(current_setting('request.jwt.claims', true), '')::jsonb ->> 'role'),
        'worker'
    );
$$;

-- Checks if caller has administrative privileges
CREATE OR REPLACE FUNCTION public.is_community_admin()
RETURNS BOOLEAN STABLE LANGUAGE sql AS $$
    SELECT public.current_user_role() IN ('community_admin', 'admin', 'superuser');
$$;

-- Normalization function for student full names
CREATE OR REPLACE FUNCTION public.normalize_person_name(name_input TEXT)
RETURNS TEXT IMMUTABLE LANGUAGE plpgsql AS $$
DECLARE
    cleaned TEXT;
BEGIN
    IF name_input IS NULL OR trim(name_input) = '' THEN
        RETURN NULL;
    END IF;
    cleaned := upper(trim(name_input));
    cleaned := regexp_replace(cleaned, '[^A-Z\s]', '', 'g');
    cleaned := regexp_replace(cleaned, '\s+', ' ', 'g');
    RETURN NULLIF(cleaned, '');
END;
$$;

-- Normalization function for school admission numbers
CREATE OR REPLACE FUNCTION public.normalize_admission_id(admn_input TEXT)
RETURNS TEXT IMMUTABLE LANGUAGE plpgsql AS $$
DECLARE
    cleaned TEXT;
BEGIN
    IF admn_input IS NULL OR trim(admn_input) = '' THEN
        RETURN NULL;
    END IF;
    cleaned := upper(regexp_replace(trim(admn_input), '[^A-Z0-9]', '', 'g'));
    RETURN NULLIF(cleaned, '');
END;
$$;

-- -----------------------------------------------------------------------------
-- FUNCTION EXECUTION PRIVILEGES (EXPLICIT SECURITY HARDENING)
-- -----------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION public.current_community_id() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.current_community_id() TO authenticated, service_role;

REVOKE EXECUTE ON FUNCTION public.current_user_role() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.current_user_role() TO authenticated, service_role;

REVOKE EXECUTE ON FUNCTION public.is_community_admin() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.is_community_admin() TO authenticated, service_role;

REVOKE EXECUTE ON FUNCTION public.normalize_person_name(TEXT) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.normalize_person_name(TEXT) TO authenticated, service_role;

REVOKE EXECUTE ON FUNCTION public.normalize_admission_id(TEXT) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.normalize_admission_id(TEXT) TO authenticated, service_role;

-- =============================================================================
-- 1. COMMUNITIES TABLE (Tenant Workspace)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.communities (
    id UUID PRIMARY KEY DEFAULT extensions.uuid_generate_v4(),
    name TEXT NOT NULL,
    code TEXT NOT NULL UNIQUE,
    creator_name TEXT NOT NULL,
    creator_email TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_communities_code ON public.communities(code);

-- =============================================================================
-- 2. DOCTORS / CLINICAL STAFF TABLE
-- Exactly two application roles enforced: 'community_admin' and 'worker'
-- Legacy 'doctor' mapped to clinical reviewer capabilities
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.doctors (
    id TEXT PRIMARY KEY,
    auth_id UUID UNIQUE,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    specialization TEXT DEFAULT 'General Physician',
    avatar_url TEXT,
    phone TEXT,
    community_id UUID REFERENCES public.communities(id) ON DELETE SET NULL,
    community_code TEXT,
    community_role TEXT NOT NULL DEFAULT 'worker' CHECK (community_role IN ('community_admin', 'worker')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    pin_hash TEXT,
    pin_salt TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_doctors_email ON public.doctors(email);
CREATE INDEX IF NOT EXISTS idx_doctors_auth_id ON public.doctors(auth_id);
CREATE INDEX IF NOT EXISTS idx_doctors_community ON public.doctors(community_id);
CREATE INDEX IF NOT EXISTS idx_doctors_role ON public.doctors(community_role);

-- =============================================================================
-- 3. CAMPS TABLE (Screening Sessions)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.camps (
    id UUID PRIMARY KEY DEFAULT extensions.uuid_generate_v4(),
    name TEXT NOT NULL,
    date_str DATE,
    expected_records INTEGER NOT NULL DEFAULT 100,
    location TEXT DEFAULT 'Chennai Health Camp',
    created_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    target_group TEXT NOT NULL DEFAULT 'paediatric' CHECK (target_group IN ('paediatric', 'adult')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_camps_community ON public.camps(community_id);
CREATE INDEX IF NOT EXISTS idx_camps_date ON public.camps(date_str);
CREATE INDEX IF NOT EXISTS idx_camps_target_group ON public.camps(target_group);

-- =============================================================================
-- 4. STUDENTS TABLE (Longitudinal Student Identity - Additive Structure)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.students (
    id TEXT PRIMARY KEY,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    school_name TEXT NOT NULL,
    canonical_school_name TEXT NOT NULL,
    admission_id TEXT,
    canonical_admission_id TEXT,
    full_name TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    dob DATE,
    gender TEXT CHECK (gender IN ('Male', 'Female', 'Other', 'M', 'F', 'O')),
    parent_guardian_name TEXT,
    emergency_contact_phone TEXT,
    address TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_students_comm_school ON public.students(community_id, canonical_school_name);
CREATE INDEX IF NOT EXISTS idx_students_admn ON public.students(community_id, canonical_school_name, canonical_admission_id)
    WHERE canonical_admission_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_students_demog ON public.students(community_id, canonical_school_name, canonical_name, dob);

-- =============================================================================
-- 5. SCREENING EVENTS TABLE (Camp Participation Junction - Additive Structure)
-- Blocks duplicate screening of same student in same camp
-- Allows same student in different camps
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.screening_events (
    id TEXT PRIMARY KEY,
    camp_id UUID NOT NULL REFERENCES public.camps(id) ON DELETE CASCADE,
    student_id TEXT NOT NULL REFERENCES public.students(id) ON DELETE RESTRICT,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    class_and_section TEXT,
    status TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('registered', 'in_progress', 'completed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    -- ATOMIC CONCURRENCY GUARD
    CONSTRAINT uq_screening_event_student_camp UNIQUE (camp_id, student_id)
);

CREATE INDEX IF NOT EXISTS idx_sevt_camp ON public.screening_events(camp_id);
CREATE INDEX IF NOT EXISTS idx_sevt_student ON public.screening_events(student_id);
CREATE INDEX IF NOT EXISTS idx_sevt_comm ON public.screening_events(community_id);

-- =============================================================================
-- 6. PAEDIATRIC RECORDS TABLE (80 Columns - Clinical Findings)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.paediatric_records (
    id TEXT PRIMARY KEY,
    camp_id UUID NOT NULL REFERENCES public.camps(id) ON DELETE RESTRICT,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    student_id TEXT REFERENCES public.students(id) ON DELETE SET NULL,
    screening_event_id TEXT REFERENCES public.screening_events(id) ON DELETE SET NULL,
    person_name TEXT NOT NULL,
    age INTEGER,
    gender TEXT,
    height NUMERIC(5,2),
    weight NUMERIC(5,2),
    bmi NUMERIC(4,2),
    bmi_centile NUMERIC(5,2),
    bmi_classification TEXT,
    blood_pressure TEXT,
    bp_percentile NUMERIC(5,2),
    bp_classification TEXT,
    pulse INTEGER,
    spinal_caliper_atr NUMERIC(4,1),
    head_circumference NUMERIC(4,1),
    muac NUMERIC(4,1),
    screening_type TEXT DEFAULT 'School',
    school_name TEXT,
    class_and_section TEXT,
    admission_id TEXT,
    moc_doc_id TEXT,
    dob DATE,
    blood_group TEXT,
    parent_guardian_name TEXT,
    emergency_contact_phone TEXT,
    address TEXT,
    birth_history TEXT,
    milestones TEXT,
    immunization_status TEXT,
    dietary_habits TEXT,
    known_allergies TEXT,
    vital_signs_status TEXT,
    gait_status TEXT,
    ears_hearing_status TEXT,
    otoscopy_findings TEXT,
    oral_cavity_throat TEXT,
    lymph_nodes TEXT,
    systemic_findings JSONB DEFAULT '{}'::jsonb,
    vision_distant_right TEXT,
    vision_distant_left TEXT,
    color_vision TEXT,
    squint_strabismus TEXT,
    dental_caries TEXT,
    malocclusion TEXT,
    oral_hygiene TEXT,
    examination_details TEXT,
    referral_specialist TEXT,
    referral_reason TEXT,
    referral_details TEXT,
    paediatric_alerts JSONB DEFAULT '[]'::jsonb,
    consent_given BOOLEAN DEFAULT FALSE,
    consent_signature TEXT,
    status TEXT NOT NULL DEFAULT 'needs_review' CHECK (status IN ('needs_review', 'reviewed', 'approved', 'failed')),
    missing_fields JSONB DEFAULT '[]'::jsonb,
    uncertain_fields JSONB DEFAULT '[]'::jsonb,
    extraction_notes TEXT,
    structured_record JSONB DEFAULT '{}'::jsonb,
    page1_preview TEXT,
    page2_preview TEXT,
    reviewer_notes TEXT,
    reviewed_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    reviewed_at TIMESTAMPTZ,
    approved_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    approved_at TIMESTAMPTZ,
    scanned_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    edit_history JSONB DEFAULT '[]'::jsonb,
    version INTEGER DEFAULT 1,
    confidence_scores JSONB DEFAULT '{}'::jsonb,
    locked_by TEXT,
    locked_at TIMESTAMPTZ,
    original_ai_extraction JSONB DEFAULT '{}'::jsonb,
    quality_warning_bypassed BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    quality_bypassed BOOLEAN DEFAULT FALSE,
    template_id TEXT,
    template_version TEXT,
    form_family TEXT DEFAULT 'paediatric'
);

CREATE INDEX IF NOT EXISTS idx_paed_records_camp ON public.paediatric_records(camp_id);
CREATE INDEX IF NOT EXISTS idx_paed_records_comm ON public.paediatric_records(community_id);
CREATE INDEX IF NOT EXISTS idx_paed_records_status ON public.paediatric_records(status);
CREATE INDEX IF NOT EXISTS idx_paed_records_student ON public.paediatric_records(student_id);
CREATE INDEX IF NOT EXISTS idx_paed_records_created ON public.paediatric_records(created_at);

-- =============================================================================
-- 7. ADULT RECORDS TABLE (67 Columns - Workplace & Community Clinical Findings)
-- Fully preserved without modification
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.adult_records (
    id TEXT PRIMARY KEY,
    camp_id UUID NOT NULL REFERENCES public.camps(id) ON DELETE RESTRICT,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    person_name TEXT NOT NULL,
    age INTEGER,
    gender TEXT,
    height NUMERIC(5,2),
    weight NUMERIC(5,2),
    blood_pressure TEXT,
    pulse INTEGER,
    rbs NUMERIC(5,1),
    waist_circumference NUMERIC(4,1),
    ecg_notes TEXT,
    echo_notes TEXT,
    examination_details TEXT,
    referral_details TEXT,
    marital_status TEXT,
    parent_spouse_name TEXT,
    no_of_children INTEGER,
    address TEXT,
    mobile_number TEXT,
    blood_group TEXT,
    dob DATE,
    admission_id TEXT,
    moc_doc_id TEXT,
    school_college_name TEXT,
    staff_student_type TEXT,
    shift TEXT,
    year_of_study TEXT,
    course_dept TEXT,
    section TEXT,
    medical_history JSONB DEFAULT '{}'::jsonb,
    family_history JSONB DEFAULT '{}'::jsonb,
    vision_category TEXT,
    distant_vision_right TEXT,
    distant_vision_left TEXT,
    dental_status TEXT,
    dental_abnormality TEXT,
    dental_advice TEXT,
    consent_given BOOLEAN DEFAULT FALSE,
    consent_signature TEXT,
    status TEXT NOT NULL DEFAULT 'needs_review' CHECK (status IN ('needs_review', 'reviewed', 'approved', 'failed')),
    missing_fields JSONB DEFAULT '[]'::jsonb,
    uncertain_fields JSONB DEFAULT '[]'::jsonb,
    extraction_notes TEXT,
    structured_record JSONB DEFAULT '{}'::jsonb,
    page1_preview TEXT,
    page2_preview TEXT,
    reviewer_notes TEXT,
    reviewed_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    reviewed_at TIMESTAMPTZ,
    approved_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    approved_at TIMESTAMPTZ,
    scanned_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    edit_history JSONB DEFAULT '[]'::jsonb,
    version INTEGER DEFAULT 1,
    confidence_scores JSONB DEFAULT '{}'::jsonb,
    locked_by TEXT,
    locked_at TIMESTAMPTZ,
    original_ai_extraction JSONB DEFAULT '{}'::jsonb,
    quality_warning_bypassed BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    quality_bypassed BOOLEAN DEFAULT FALSE,
    template_id TEXT,
    template_version TEXT,
    form_family TEXT DEFAULT 'adult'
);

CREATE INDEX IF NOT EXISTS idx_adult_records_camp ON public.adult_records(camp_id);
CREATE INDEX IF NOT EXISTS idx_adult_records_comm ON public.adult_records(community_id);
CREATE INDEX IF NOT EXISTS idx_adult_records_status ON public.adult_records(status);
CREATE INDEX IF NOT EXISTS idx_adult_records_created ON public.adult_records(created_at);

-- =============================================================================
-- 8. RECORDS TABLE (Concrete 42-Column Monolithic / Historical Table)
-- Maintained as a concrete table per Task 3 rules
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.records (
    id TEXT PRIMARY KEY,
    camp_id UUID NOT NULL REFERENCES public.camps(id) ON DELETE RESTRICT,
    person_name TEXT NOT NULL,
    age INTEGER,
    gender TEXT,
    height NUMERIC(5,2),
    weight NUMERIC(5,2),
    blood_pressure TEXT,
    examination_details TEXT,
    referral_details TEXT,
    missing_fields JSONB DEFAULT '[]'::jsonb,
    uncertain_fields JSONB DEFAULT '[]'::jsonb,
    extraction_notes TEXT,
    structured_record JSONB DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'needs_review' CHECK (status IN ('needs_review', 'reviewed', 'approved', 'failed')),
    page1_preview TEXT,
    page2_preview TEXT,
    reviewer_notes TEXT,
    reviewed_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    reviewed_at TIMESTAMPTZ,
    scanned_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    target_group TEXT NOT NULL DEFAULT 'paediatric',
    is_paediatric BOOLEAN NOT NULL DEFAULT TRUE,
    paediatric_alerts JSONB DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    edit_history JSONB DEFAULT '[]'::jsonb,
    version INTEGER DEFAULT 1,
    confidence_scores JSONB DEFAULT '{}'::jsonb,
    consent_given BOOLEAN DEFAULT FALSE,
    consent_signature TEXT,
    locked_by TEXT,
    locked_at TIMESTAMPTZ,
    approved_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    approved_at TIMESTAMPTZ,
    original_ai_extraction JSONB DEFAULT '{}'::jsonb,
    quality_warning_bypassed BOOLEAN DEFAULT FALSE,
    quality_bypassed BOOLEAN DEFAULT FALSE,
    template_id TEXT,
    template_version TEXT,
    form_family TEXT DEFAULT 'paediatric'
);

CREATE INDEX IF NOT EXISTS idx_records_camp ON public.records(camp_id);
CREATE INDEX IF NOT EXISTS idx_records_comm ON public.records(community_id);
CREATE INDEX IF NOT EXISTS idx_records_status ON public.records(status);
CREATE INDEX IF NOT EXISTS idx_records_created ON public.records(created_at);

-- =============================================================================
-- 9. FILES TABLE (Physical Scan Uploads & Export Artifacts)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.files (
    id TEXT PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    record_id TEXT,
    file_type TEXT DEFAULT 'scan',
    original_filename TEXT,
    storage_path TEXT NOT NULL,
    mime_type TEXT DEFAULT 'image/jpeg',
    file_size BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_files_org ON public.files(org_id);
CREATE INDEX IF NOT EXISTS idx_files_record ON public.files(record_id);

-- =============================================================================
-- 10. RECORD AUDIT LOG TABLE (Immutable Clinical Change Journal)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.record_audit_log (
    id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL,
    org_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    user_id TEXT,
    user_role TEXT,
    action TEXT NOT NULL,
    field_name TEXT,
    old_value TEXT,
    new_value TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_audit_record ON public.record_audit_log(record_id);
CREATE INDEX IF NOT EXISTS idx_audit_org ON public.record_audit_log(org_id);
CREATE INDEX IF NOT EXISTS idx_audit_time ON public.record_audit_log(created_at);

-- =============================================================================
-- 11. CAMP LIVE EVENTS TABLE (Zero-PHI Realtime Notification Bus - Additive)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.camp_live_events (
    event_id BIGSERIAL PRIMARY KEY,
    camp_id UUID NOT NULL REFERENCES public.camps(id) ON DELETE CASCADE,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN ('CAMP_DATA_UPDATED', 'INTAKE_COMPLETED', 'RECORD_APPROVED')),
    sequence_num BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_live_events_cursor ON public.camp_live_events(camp_id, event_id);
CREATE INDEX IF NOT EXISTS idx_live_events_comm ON public.camp_live_events(community_id);

-- Enable publication strictly for metadata notification (Zero PHI, Idempotent)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_publication_tables 
        WHERE pubname = 'supabase_realtime' 
          AND schemaname = 'public' 
          AND tablename = 'camp_live_events'
    ) THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.camp_live_events;
    END IF;
END $$;

-- =============================================================================
-- 12. USAGE LEDGER TABLE (AI Extraction Model Accounting & Token Tracking)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.usage_ledger (
    id BIGSERIAL PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    record_id TEXT,
    action TEXT NOT NULL,
    model TEXT NOT NULL,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    tokens_think INTEGER DEFAULT 0,
    seconds NUMERIC(6,3) DEFAULT 0.0,
    cost_rs NUMERIC(8,4) DEFAULT 0.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    provider TEXT DEFAULT 'anthropic',
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_ledger_org ON public.usage_ledger(org_id);
CREATE INDEX IF NOT EXISTS idx_ledger_record ON public.usage_ledger(record_id);

-- =============================================================================
-- 13. SCAN HASHES TABLE (Deduplication Cache)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.scan_hashes (
    hash TEXT PRIMARY KEY,
    org_id UUID REFERENCES public.communities(id) ON DELETE CASCADE,
    record_id TEXT,
    result_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_scan_hashes_org ON public.scan_hashes(org_id);

-- =============================================================================
-- 14. AUTH LOCKOUTS TABLE (Brute-force Login Protection)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.auth_lockouts (
    account_key TEXT PRIMARY KEY,
    attempts INTEGER DEFAULT 0,
    locked_until TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- =============================================================================
-- 15. AUTH OTPS TABLE (Salted Passwordless Login Tokens)
-- Cleartext otp_code dropped; uses salted SHA-256 otp_hash
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.auth_otps (
    recipient TEXT PRIMARY KEY,
    otp_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_auth_otps_exp ON public.auth_otps(expires_at);

-- =============================================================================
-- 16. INVITES TABLE (Community Staff Onboarding Tokens)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.invites (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
    email TEXT,
    role TEXT NOT NULL DEFAULT 'worker' CHECK (role IN ('community_admin', 'worker')),
    expires_at TIMESTAMPTZ NOT NULL,
    is_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    created_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_invites_code ON public.invites(code);
CREATE INDEX IF NOT EXISTS idx_invites_comm ON public.invites(community_id);

-- =============================================================================
-- 17. APP SETTINGS TABLE (Global Key-Value Configuration)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.app_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- =============================================================================
-- 18. ORGS TABLE (Billing & Scan Quotas)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.orgs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    plan TEXT DEFAULT 'starter',
    papers_included INTEGER DEFAULT 100,
    addon_papers INTEGER DEFAULT 0,
    papers_used INTEGER DEFAULT 0,
    renews_on DATE,
    rollover_papers INTEGER DEFAULT 0,
    ai_paused BOOLEAN DEFAULT FALSE,
    daily_cap INTEGER DEFAULT 500
);

-- =============================================================================
-- 19. INVOICES TABLE (Billing Records)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.invoices (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES public.orgs(id) ON DELETE CASCADE,
    number TEXT NOT NULL UNIQUE,
    period TEXT,
    amount_rs NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    gst_rs NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('paid', 'pending', 'void')),
    pdf_path TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_invoices_org ON public.invoices(org_id);

-- =============================================================================
-- 20. PAYMENTS TABLE (Razorpay Transaction Ledger)
-- =============================================================================
CREATE TABLE IF NOT EXISTS public.payments (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES public.orgs(id) ON DELETE CASCADE,
    razorpay_payment_id TEXT UNIQUE,
    papers INTEGER NOT NULL DEFAULT 0,
    amount_rs NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    gst_rs NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    status TEXT NOT NULL DEFAULT 'created',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_payments_org ON public.payments(org_id);

-- =============================================================================
-- ROW LEVEL SECURITY (RLS) POLICIES & TENANT ISOLATION
-- =============================================================================

-- Enable RLS across all multi-tenant tables
ALTER TABLE public.communities ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.doctors ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camps ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.students ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.screening_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.paediatric_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.adult_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.files ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.record_audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camp_live_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.usage_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scan_hashes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.invites ENABLE ROW LEVEL SECURITY;

-- -----------------------------------------------------------------------------
-- SERVICE ROLE BYPASS POLICIES (SAFELY REPEATABLE / IDEMPOTENT)
-- Backend services executing with the service_role key have full authority
-- -----------------------------------------------------------------------------
DROP POLICY IF EXISTS service_role_all_communities ON public.communities;
CREATE POLICY service_role_all_communities ON public.communities FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_doctors ON public.doctors;
CREATE POLICY service_role_all_doctors ON public.doctors FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_camps ON public.camps;
CREATE POLICY service_role_all_camps ON public.camps FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_students ON public.students;
CREATE POLICY service_role_all_students ON public.students FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_screening_events ON public.screening_events;
CREATE POLICY service_role_all_screening_events ON public.screening_events FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_paediatric_records ON public.paediatric_records;
CREATE POLICY service_role_all_paediatric_records ON public.paediatric_records FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_adult_records ON public.adult_records;
CREATE POLICY service_role_all_adult_records ON public.adult_records FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_records ON public.records;
CREATE POLICY service_role_all_records ON public.records FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_files ON public.files;
CREATE POLICY service_role_all_files ON public.files FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_audit ON public.record_audit_log;
CREATE POLICY service_role_all_audit ON public.record_audit_log FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_live ON public.camp_live_events;
CREATE POLICY service_role_all_live ON public.camp_live_events FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_ledger ON public.usage_ledger;
CREATE POLICY service_role_all_ledger ON public.usage_ledger FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_scan_hashes ON public.scan_hashes;
CREATE POLICY service_role_all_scan_hashes ON public.scan_hashes FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_invites ON public.invites;
CREATE POLICY service_role_all_invites ON public.invites FOR ALL TO service_role USING (true) WITH CHECK (true);

-- -----------------------------------------------------------------------------
-- TENANT ISOLATION POLICIES (SAFELY REPEATABLE / IDEMPOTENT)
-- -----------------------------------------------------------------------------

-- Communities: Users can view their own community
DROP POLICY IF EXISTS tenant_select_communities ON public.communities;
CREATE POLICY tenant_select_communities ON public.communities
    FOR SELECT TO authenticated
    USING (id = public.current_community_id());

-- Doctors: Users can view staff within their community
DROP POLICY IF EXISTS tenant_select_doctors ON public.doctors;
CREATE POLICY tenant_select_doctors ON public.doctors
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

-- Camps: Users can view camps within their community; only community_admin can create/modify
DROP POLICY IF EXISTS tenant_select_camps ON public.camps;
CREATE POLICY tenant_select_camps ON public.camps
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_admin_insert_camps ON public.camps;
CREATE POLICY tenant_admin_insert_camps ON public.camps
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id() AND public.is_community_admin());

DROP POLICY IF EXISTS tenant_admin_update_camps ON public.camps;
CREATE POLICY tenant_admin_update_camps ON public.camps
    FOR UPDATE TO authenticated
    USING (community_id = public.current_community_id() AND public.is_community_admin())
    WITH CHECK (community_id = public.current_community_id() AND public.is_community_admin());

-- Students: Tenant-isolated student directory
DROP POLICY IF EXISTS tenant_select_students ON public.students;
CREATE POLICY tenant_select_students ON public.students
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_students ON public.students;
CREATE POLICY tenant_insert_students ON public.students
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id());

-- Screening Events: Tenant-isolated screening participation
DROP POLICY IF EXISTS tenant_select_screening_events ON public.screening_events;
CREATE POLICY tenant_select_screening_events ON public.screening_events
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_screening_events ON public.screening_events;
CREATE POLICY tenant_insert_screening_events ON public.screening_events
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id());

-- Paediatric Records: Tenant-isolated clinical examinations
DROP POLICY IF EXISTS tenant_select_paediatric_records ON public.paediatric_records;
CREATE POLICY tenant_select_paediatric_records ON public.paediatric_records
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_paediatric_records ON public.paediatric_records;
CREATE POLICY tenant_insert_paediatric_records ON public.paediatric_records
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_update_paediatric_records ON public.paediatric_records;
CREATE POLICY tenant_update_paediatric_records ON public.paediatric_records
    FOR UPDATE TO authenticated
    USING (community_id = public.current_community_id())
    WITH CHECK (community_id = public.current_community_id());

-- Adult Records: Tenant-isolated adult examinations
DROP POLICY IF EXISTS tenant_select_adult_records ON public.adult_records;
CREATE POLICY tenant_select_adult_records ON public.adult_records
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_adult_records ON public.adult_records;
CREATE POLICY tenant_insert_adult_records ON public.adult_records
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_update_adult_records ON public.adult_records;
CREATE POLICY tenant_update_adult_records ON public.adult_records
    FOR UPDATE TO authenticated
    USING (community_id = public.current_community_id())
    WITH CHECK (community_id = public.current_community_id());

-- Records (Monolithic Table): Tenant-isolated legacy records
DROP POLICY IF EXISTS tenant_select_records ON public.records;
CREATE POLICY tenant_select_records ON public.records
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_records ON public.records;
CREATE POLICY tenant_insert_records ON public.records
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_update_records ON public.records;
CREATE POLICY tenant_update_records ON public.records
    FOR UPDATE TO authenticated
    USING (community_id = public.current_community_id())
    WITH CHECK (community_id = public.current_community_id());

-- Files: Tenant-isolated file metadata
DROP POLICY IF EXISTS tenant_select_files ON public.files;
CREATE POLICY tenant_select_files ON public.files
    FOR SELECT TO authenticated
    USING (org_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_files ON public.files;
CREATE POLICY tenant_insert_files ON public.files
    FOR INSERT TO authenticated
    WITH CHECK (org_id = public.current_community_id());

-- Record Audit Log: Tenant-isolated append-only audit trail
DROP POLICY IF EXISTS tenant_select_audit ON public.record_audit_log;
CREATE POLICY tenant_select_audit ON public.record_audit_log
    FOR SELECT TO authenticated
    USING (org_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_insert_audit ON public.record_audit_log;
CREATE POLICY tenant_insert_audit ON public.record_audit_log
    FOR INSERT TO authenticated
    WITH CHECK (org_id = public.current_community_id());

-- Camp Live Events: Tenant-isolated notification bus
DROP POLICY IF EXISTS tenant_select_live_events ON public.camp_live_events;
CREATE POLICY tenant_select_live_events ON public.camp_live_events
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

-- Invites: Only community_admin can manage invites
DROP POLICY IF EXISTS tenant_select_invites ON public.invites;
CREATE POLICY tenant_select_invites ON public.invites
    FOR SELECT TO authenticated
    USING (community_id = public.current_community_id());

DROP POLICY IF EXISTS tenant_admin_insert_invites ON public.invites;
CREATE POLICY tenant_admin_insert_invites ON public.invites
    FOR INSERT TO authenticated
    WITH CHECK (community_id = public.current_community_id() AND public.is_community_admin());


-- =============================================================================
-- INK2INSIGHTS (I2I) — STAGING DATABASE RECONCILIATION MIGRATION 002
-- Migration: 002_final_architecture_reconciliation.sql
-- Target: Supabase PostgreSQL (Staging: ktagitgsggysrlizwhtv)
-- Safety: Fully Idempotent, Zero CASCADE drops, Non-destructive Backfill
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. IMMUTABLE PARSING HELPERS (FOR ROBUST CLINICAL BACKFILL)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.safe_parse_date(val TEXT)
RETURNS DATE LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF val IS NULL OR TRIM(val) = '' THEN
        RETURN NULL;
    END IF;
    IF val ~ '^\d{4}-\d{2}-\d{2}$' THEN
        BEGIN
            RETURN val::DATE;
        EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
            RETURN NULL;
        END;
    END IF;
    IF val ~ '^\d{2}[-/.]\d{2}[-/.]\d{4}$' THEN
        BEGIN
            RETURN to_date(val, 'DD/MM/YYYY');
        EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
            RETURN NULL;
        END;
    END IF;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.safe_parse_numeric(val TEXT, p_precision INT, p_scale INT)
RETURNS NUMERIC LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    v_num NUMERIC;
    v_max NUMERIC;
BEGIN
    IF val IS NULL OR TRIM(val) = '' THEN
        RETURN NULL;
    END IF;
    IF val ~ '^-?\d+(\.\d+)?$' THEN
        BEGIN
            v_num := round(val::NUMERIC, p_scale);
            v_max := (10 ^ (p_precision - p_scale)) - (10 ^ (-p_scale));
            IF v_num >= -v_max AND v_num <= v_max THEN
                RETURN v_num;
            END IF;
        EXCEPTION WHEN numeric_value_out_of_range OR invalid_text_representation THEN
            RETURN NULL;
        END;
    END IF;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.safe_parse_integer(val TEXT, p_min INT, p_max INT)
RETURNS INTEGER LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    v_int BIGINT;
BEGIN
    IF val IS NULL OR TRIM(val) = '' THEN
        RETURN NULL;
    END IF;
    IF val ~ '^\d+$' THEN
        BEGIN
            v_int := val::BIGINT;
            IF v_int >= p_min AND v_int <= p_max THEN
                RETURN v_int::INTEGER;
            END IF;
        EXCEPTION WHEN numeric_value_out_of_range OR invalid_text_representation THEN
            RETURN NULL;
        END;
    END IF;
    RETURN NULL;
END;
$$;

-- -----------------------------------------------------------------------------
-- 2. AUTHENTICATED IDENTITY & AUTHORITATIVE EMAIL VERIFICATION HELPERS
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.current_doctor_id()
RETURNS TEXT STABLE LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
    SELECT d.id FROM public.doctors d WHERE d.auth_id = auth.uid() LIMIT 1;
$$;

REVOKE EXECUTE ON FUNCTION public.current_doctor_id() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.current_doctor_id() TO authenticated, service_role;

-- Authoritative check against auth.users database table
CREATE OR REPLACE FUNCTION public.is_email_verified()
RETURNS BOOLEAN STABLE LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, auth AS $$
DECLARE
    v_confirmed_at TIMESTAMPTZ;
BEGIN
    SELECT email_confirmed_at INTO v_confirmed_at
    FROM auth.users
    WHERE id = auth.uid();
    
    RETURN (v_confirmed_at IS NOT NULL);
END;
$$;

REVOKE EXECUTE ON FUNCTION public.is_email_verified() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.is_email_verified() TO authenticated, service_role;

-- -----------------------------------------------------------------------------
-- 3. CRYPTOGRAPHICALLY SECURE CAMP CODE GENERATOR (SERVICE-ROLE ONLY)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.generate_unique_camp_code()
RETURNS TEXT LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chars TEXT := '23456789ABCDEFGHJKMNPQRSTUVWXYZ'; -- Exactly 31 chars
    result TEXT;
    bytes BYTEA;
    collision_found BOOLEAN;
    attempt_count INTEGER := 0;
BEGIN
    LOOP
        attempt_count := attempt_count + 1;
        bytes := gen_random_bytes(6);
        result := 'CAMP-' ||
            substr(chars, (get_byte(bytes, 0) % 31) + 1, 1) ||
            substr(chars, (get_byte(bytes, 1) % 31) + 1, 1) ||
            substr(chars, (get_byte(bytes, 2) % 31) + 1, 1) ||
            substr(chars, (get_byte(bytes, 3) % 31) + 1, 1) ||
            substr(chars, (get_byte(bytes, 4) % 31) + 1, 1) ||
            substr(chars, (get_byte(bytes, 5) % 31) + 1, 1);
        
        SELECT EXISTS(SELECT 1 FROM public.camps WHERE camp_code = result) INTO collision_found;
        IF NOT collision_found THEN
            RETURN result;
        END IF;

        IF attempt_count >= 50 THEN
            RAISE EXCEPTION 'CAMP_CODE_GENERATION_FAILED: Exceeded maximum collision retry attempts' USING ERRCODE = '54000';
        END IF;
    END LOOP;
END;
$$;

-- Restrict generator strictly to service_role (prevent unauthorized worker invocation)
REVOKE EXECUTE ON FUNCTION public.generate_unique_camp_code() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.generate_unique_camp_code() TO service_role;

-- -----------------------------------------------------------------------------
-- 4. ROLE RECONCILIATION FOR DOCTORS TABLE
-- -----------------------------------------------------------------------------
UPDATE public.doctors d
SET community_role = CASE
    WHEN d.community_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.communities c 
        WHERE c.id = d.community_id 
          AND LOWER(TRIM(c.creator_email)) = LOWER(TRIM(d.email))
    ) THEN 'community_admin'
    ELSE 'worker'
END
WHERE d.community_role IS NULL 
   OR d.community_role NOT IN ('community_admin', 'worker');

ALTER TABLE public.doctors ALTER COLUMN community_role SET DEFAULT 'worker';
ALTER TABLE public.doctors ALTER COLUMN community_role SET NOT NULL;

-- Target only specific role check constraint names
ALTER TABLE public.doctors DROP CONSTRAINT IF EXISTS doctors_community_role_check;
ALTER TABLE public.doctors DROP CONSTRAINT IF EXISTS chk_doctors_community_role;

ALTER TABLE public.doctors
    ADD CONSTRAINT chk_doctors_community_role
    CHECK (community_role IN ('community_admin', 'worker'));

-- -----------------------------------------------------------------------------
-- 5. CAMPS ENHANCEMENTS, DELETION TRIGGER & COMPOSITE INTEGRITY
-- -----------------------------------------------------------------------------
ALTER TABLE public.camps 
    ADD COLUMN IF NOT EXISTS camp_code TEXT,
    ADD COLUMN IF NOT EXISTS is_archived BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS archived_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL;

UPDATE public.camps
SET camp_code = public.generate_unique_camp_code()
WHERE camp_code IS NULL;

ALTER TABLE public.camps ALTER COLUMN camp_code SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint 
        WHERE conname = 'uq_camps_camp_code' 
          AND conrelid = 'public.camps'::regclass
    ) THEN
        ALTER TABLE public.camps ADD CONSTRAINT uq_camps_camp_code UNIQUE (camp_code);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_camps_community_archived ON public.camps(community_id, is_archived);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint 
        WHERE conname = 'uq_camps_id_community' 
          AND conrelid = 'public.camps'::regclass
    ) THEN
        ALTER TABLE public.camps ADD CONSTRAINT uq_camps_id_community UNIQUE (id, community_id);
    END IF;
END $$;

-- Enforce Empty-Camp-Only Deletion at Database Level (Foolproof Guard)
DROP TRIGGER IF EXISTS trg_camps_empty_before_delete ON public.camps;
CREATE OR REPLACE FUNCTION public.check_camp_empty_before_delete()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.screening_events WHERE camp_id = OLD.id) OR
       EXISTS (SELECT 1 FROM public.paediatric_records WHERE camp_id = OLD.id) OR
       EXISTS (SELECT 1 FROM public.adult_records WHERE camp_id = OLD.id) OR
       EXISTS (SELECT 1 FROM public.records WHERE camp_id = OLD.id) THEN
        RAISE EXCEPTION 'CAMP_DELETE_FORBIDDEN: Camp contains clinical or screening history and cannot be physically deleted. Archive the camp instead (set is_archived = true).'
        USING ERRCODE = '23503';
    END IF;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_camps_empty_before_delete ON public.camps;
CREATE TRIGGER trg_camps_empty_before_delete
    BEFORE DELETE ON public.camps
    FOR EACH ROW
    EXECUTE FUNCTION public.check_camp_empty_before_delete();

-- -----------------------------------------------------------------------------
-- 6. HARDEN SCREENING EVENTS DELETION INTEGRITY (TARGETED CAMP_ID FK ONLY)
-- -----------------------------------------------------------------------------
DO $$
DECLARE
    r RECORD;
    v_is_correct BOOLEAN := FALSE;
BEGIN
    SELECT (con.confdeltype = 'r') INTO v_is_correct
    FROM pg_constraint con
    WHERE con.conrelid = 'public.screening_events'::regclass
      AND con.confrelid = 'public.camps'::regclass
      AND con.contype = 'f'
      AND con.conname = 'fk_screening_events_camp';

    IF v_is_correct IS TRUE THEN
        RETURN;
    END IF;

    -- Drop only foreign keys specifically linking camp_id to camps(id)
    FOR r IN (
        SELECT con.conname
        FROM pg_constraint con
        WHERE con.conrelid = 'public.screening_events'::regclass
          AND con.confrelid = 'public.camps'::regclass
          AND con.contype = 'f'
          AND con.conkey = ARRAY[(
              SELECT attnum FROM pg_attribute 
              WHERE attrelid = 'public.screening_events'::regclass 
                AND attname = 'camp_id'
          )]
    ) LOOP
        EXECUTE 'ALTER TABLE public.screening_events DROP CONSTRAINT ' || quote_ident(r.conname);
    END LOOP;

    ALTER TABLE public.screening_events 
        ADD CONSTRAINT fk_screening_events_camp 
        FOREIGN KEY (camp_id) REFERENCES public.camps(id) 
        ON UPDATE CASCADE ON DELETE RESTRICT;
END $$;

-- -----------------------------------------------------------------------------
-- 7. RECONCILE / CREATE CAMP MEMBERS JUNCTION TABLE
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.camp_members (
    id TEXT PRIMARY KEY,
    camp_id UUID NOT NULL,
    community_id UUID NOT NULL,
    user_id TEXT NOT NULL REFERENCES public.doctors(id) ON DELETE CASCADE,
    joined_via TEXT NOT NULL CHECK (joined_via IN ('camp_code', 'invite', 'admin_assigned')) DEFAULT 'camp_code',
    joined_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint 
        WHERE conname = 'fk_camp_members_camp_community' 
          AND conrelid = 'public.camp_members'::regclass
    ) THEN
        ALTER TABLE public.camp_members 
            ADD CONSTRAINT fk_camp_members_camp_community 
            FOREIGN KEY (camp_id, community_id) 
            REFERENCES public.camps(id, community_id) 
            ON DELETE RESTRICT;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint 
        WHERE conname = 'uq_camp_member' 
          AND conrelid = 'public.camp_members'::regclass
    ) THEN
        ALTER TABLE public.camp_members ADD CONSTRAINT uq_camp_member UNIQUE (camp_id, user_id);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_camp_members_user ON public.camp_members(user_id);
CREATE INDEX IF NOT EXISTS idx_camp_members_camp ON public.camp_members(camp_id);
CREATE INDEX IF NOT EXISTS idx_camp_members_comm ON public.camp_members(community_id);

-- -----------------------------------------------------------------------------
-- 8. ATOMIC CAMP JOINING RPC (WITH CONCURRENCY LOCKS & WORKER ROLE ENFORCEMENT)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rpc_join_camp_by_code(p_camp_code TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_auth_uid UUID := auth.uid();
    v_doctor RECORD;
    v_camp RECORD;
    v_already_member BOOLEAN;
    v_membership_id TEXT;
BEGIN
    IF v_auth_uid IS NULL THEN
        RAISE EXCEPTION 'AUTH_REQUIRED: Authentication session required' USING ERRCODE = '42501';
    END IF;

    IF NOT public.is_email_verified() THEN
        RAISE EXCEPTION 'EMAIL_NOT_VERIFIED: Verified email required to join a camp' USING ERRCODE = '42501';
    END IF;

    -- Row-level exclusive lock on doctor profile
    SELECT * INTO v_doctor FROM public.doctors WHERE auth_id = v_auth_uid FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'USER_PROFILE_NOT_FOUND: User profile does not exist' USING ERRCODE = 'P0002';
    END IF;

    -- Explicit requirement: community_role = 'worker'
    IF v_doctor.community_role != 'worker' THEN
        RAISE EXCEPTION 'ROLE_INELIGIBLE: Only workers can join camps via camp code. Administrators inherit community-wide camp access.' USING ERRCODE = '42501';
    END IF;

    -- Shared lock on camp row to block concurrent archival
    SELECT * INTO v_camp FROM public.camps WHERE camp_code = UPPER(TRIM(p_camp_code)) FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'CAMP_NOT_FOUND: Invalid camp code' USING ERRCODE = 'P0002';
    END IF;

    IF v_camp.is_archived THEN
        RAISE EXCEPTION 'CAMP_ARCHIVED: This camp is archived and cannot be joined' USING ERRCODE = '22023';
    END IF;

    -- Safe community association check
    IF v_doctor.community_id IS NULL THEN
        UPDATE public.doctors 
        SET community_id = v_camp.community_id, updated_at = CURRENT_TIMESTAMP 
        WHERE id = v_doctor.id;
    ELSIF v_doctor.community_id != v_camp.community_id THEN
        RAISE EXCEPTION 'CROSS_COMMUNITY_JOIN_PROHIBITED: Worker is already associated with another community' USING ERRCODE = '42501';
    END IF;

    -- Duplicate check
    SELECT EXISTS(
        SELECT 1 FROM public.camp_members WHERE camp_id = v_camp.id AND user_id = v_doctor.id
    ) INTO v_already_member;

    IF v_already_member THEN
        RAISE EXCEPTION 'ALREADY_CAMP_MEMBER: Worker is already a member of this camp' USING ERRCODE = '23505';
    END IF;

    v_membership_id := 'cm_' || encode(gen_random_bytes(8), 'hex');

    INSERT INTO public.camp_members (id, camp_id, community_id, user_id, joined_via, is_active)
    VALUES (v_membership_id, v_camp.id, v_camp.community_id, v_doctor.id, 'camp_code', TRUE);

    RETURN jsonb_build_object(
        'success', true,
        'membership_id', v_membership_id,
        'camp_id', v_camp.id,
        'camp_name', v_camp.name,
        'community_id', v_camp.community_id
    );
END;
$$;

REVOKE EXECUTE ON FUNCTION public.rpc_join_camp_by_code(TEXT) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.rpc_join_camp_by_code(TEXT) TO authenticated, service_role;

-- -----------------------------------------------------------------------------
-- 9. RECONCILE / CREATE EXPORT AUDIT LOG TABLE
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.export_audit_log (
    id TEXT PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    camp_id UUID,
    user_id TEXT NOT NULL REFERENCES public.doctors(id) ON DELETE RESTRICT,
    user_email TEXT NOT NULL,
    export_type TEXT NOT NULL CHECK (export_type IN ('community_excel', 'camp_excel', 'paediatric_excel', 'adult_excel')),
    record_count INTEGER NOT NULL DEFAULT 0,
    ip_address TEXT,
    exported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint 
        WHERE conname = 'fk_export_audit_camp_community' 
          AND conrelid = 'public.export_audit_log'::regclass
    ) THEN
        ALTER TABLE public.export_audit_log 
            ADD CONSTRAINT fk_export_audit_camp_community 
            FOREIGN KEY (camp_id, org_id) 
            REFERENCES public.camps(id, community_id) 
            ON DELETE RESTRICT;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_export_audit_org ON public.export_audit_log(org_id);
CREATE INDEX IF NOT EXISTS idx_export_audit_camp ON public.export_audit_log(camp_id);
CREATE INDEX IF NOT EXISTS idx_export_audit_user ON public.export_audit_log(user_id);
CREATE INDEX IF NOT EXISTS idx_export_audit_time ON public.export_audit_log(exported_at);

-- -----------------------------------------------------------------------------
-- 10. EXTEND INVITES TABLE (RESTRICTED DELETION & COMMUNITY MATCHING)
-- -----------------------------------------------------------------------------
ALTER TABLE public.invites
    ADD COLUMN IF NOT EXISTS camp_id UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint 
        WHERE conname = 'fk_invites_camp_community' 
          AND conrelid = 'public.invites'::regclass
    ) THEN
        ALTER TABLE public.invites 
            ADD CONSTRAINT fk_invites_camp_community 
            FOREIGN KEY (camp_id, community_id) 
            REFERENCES public.camps(id, community_id) 
            ON DELETE RESTRICT;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_invites_camp ON public.invites(camp_id);

-- -----------------------------------------------------------------------------
-- 11. PAEDIATRIC RECORDS SCHEMA ALIGNMENT (Forms 9.3 & 9.7)
-- -----------------------------------------------------------------------------
ALTER TABLE public.paediatric_records
    -- Demographics & Medical History (Form 9.3)
    ADD COLUMN IF NOT EXISTS parent_email TEXT,
    ADD COLUMN IF NOT EXISTS current_medication TEXT,
    ADD COLUMN IF NOT EXISTS past_surgery TEXT,
    ADD COLUMN IF NOT EXISTS behaviour_concerns TEXT,
    ADD COLUMN IF NOT EXISTS other_medical_issues TEXT,
    ADD COLUMN IF NOT EXISTS family_adults_count INTEGER,
    ADD COLUMN IF NOT EXISTS family_minors_count INTEGER,
    ADD COLUMN IF NOT EXISTS pediatrician_name TEXT,
    ADD COLUMN IF NOT EXISTS consent_screening BOOLEAN,
    ADD COLUMN IF NOT EXISTS consent_first_aid BOOLEAN,
    ADD COLUMN IF NOT EXISTS consent_data_research BOOLEAN,

    -- Examination & Biometrics (Form 9.7)
    ADD COLUMN IF NOT EXISTS exam_date DATE,
    ADD COLUMN IF NOT EXISTS waist_circumference NUMERIC(4,1),
    ADD COLUMN IF NOT EXISTS vital_signs_details TEXT,
    ADD COLUMN IF NOT EXISTS gait_details TEXT,
    ADD COLUMN IF NOT EXISTS otoscope_right_ear TEXT,
    ADD COLUMN IF NOT EXISTS otoscope_left_ear TEXT,
    ADD COLUMN IF NOT EXISTS sys_nose TEXT,
    ADD COLUMN IF NOT EXISTS sys_throat TEXT,
    ADD COLUMN IF NOT EXISTS sys_skin TEXT,
    ADD COLUMN IF NOT EXISTS sys_hair TEXT,
    ADD COLUMN IF NOT EXISTS sys_other_systems TEXT,
    ADD COLUMN IF NOT EXISTS vision_aid_status TEXT,
    ADD COLUMN IF NOT EXISTS dental_status TEXT,
    ADD COLUMN IF NOT EXISTS dental_abnormality TEXT,
    ADD COLUMN IF NOT EXISTS dental_advice TEXT,
    ADD COLUMN IF NOT EXISTS doctor_name TEXT,
    ADD COLUMN IF NOT EXISTS doctor_signature TEXT;

-- -----------------------------------------------------------------------------
-- 12. NON-DESTRUCTIVE HISTORICAL PAEDIATRIC BACKFILL (GUARDED EXTRACTIONS)
-- -----------------------------------------------------------------------------
UPDATE public.paediatric_records
SET
    parent_email = COALESCE(parent_email, NULLIF(TRIM(structured_record->'personal_information'->>'email'), '')),
    current_medication = COALESCE(current_medication, NULLIF(TRIM(structured_record->'medical_history'->>'current_medication'), '')),
    past_surgery = COALESCE(past_surgery, NULLIF(TRIM(structured_record->'medical_history'->>'past_surgery'), '')),
    behaviour_concerns = COALESCE(behaviour_concerns, NULLIF(TRIM(structured_record->'medical_history'->>'behaviour_concerns'), '')),
    other_medical_issues = COALESCE(other_medical_issues, NULLIF(TRIM(structured_record->'medical_history'->>'other_medical_issues'), '')),
    family_adults_count = COALESCE(family_adults_count, public.safe_parse_integer(structured_record->'family_history'->>'family_adults_count', 0, 100)),
    family_minors_count = COALESCE(family_minors_count, public.safe_parse_integer(structured_record->'family_history'->>'family_minors_count', 0, 100)),
    pediatrician_name = COALESCE(pediatrician_name, NULLIF(TRIM(structured_record->'personal_information'->>'pediatrician_name'), '')),
    
    consent_screening = COALESCE(
        consent_screening, 
        CASE 
            WHEN structured_record->'consent'->>'consent_screening' ILIKE 'yes' OR structured_record->'consent'->>'consent_screening' = 'true' THEN TRUE 
            WHEN structured_record->'consent'->>'consent_screening' ILIKE 'no' OR structured_record->'consent'->>'consent_screening' = 'false' THEN FALSE 
            ELSE NULL 
        END
    ),
    consent_first_aid = COALESCE(
        consent_first_aid, 
        CASE 
            WHEN structured_record->'consent'->>'consent_first_aid' ILIKE 'yes' OR structured_record->'consent'->>'consent_first_aid' = 'true' THEN TRUE 
            WHEN structured_record->'consent'->>'consent_first_aid' ILIKE 'no' OR structured_record->'consent'->>'consent_first_aid' = 'false' THEN FALSE 
            ELSE NULL 
        END
    ),
    consent_data_research = COALESCE(
        consent_data_research, 
        CASE 
            WHEN structured_record->'consent'->>'consent_data_research' ILIKE 'yes' OR structured_record->'consent'->>'consent_data_research' = 'true' THEN TRUE 
            WHEN structured_record->'consent'->>'consent_data_research' ILIKE 'no' OR structured_record->'consent'->>'consent_data_research' = 'false' THEN FALSE 
            ELSE NULL 
        END
    ),
    
    exam_date = COALESCE(exam_date, public.safe_parse_date(structured_record->'health_assessment'->>'exam_date')),
    waist_circumference = COALESCE(waist_circumference, public.safe_parse_numeric(structured_record->'vitals'->>'waist_circumference', 4, 1)),
    
    vital_signs_details = COALESCE(vital_signs_details, NULLIF(TRIM(structured_record->'vitals'->>'vital_signs_details'), '')),
    gait_details = COALESCE(gait_details, NULLIF(TRIM(structured_record->'systemic_examination'->>'gait_details'), '')),
    otoscope_right_ear = COALESCE(otoscope_right_ear, NULLIF(TRIM(structured_record->'systemic_examination'->>'otoscope_right_ear'), '')),
    otoscope_left_ear = COALESCE(otoscope_left_ear, NULLIF(TRIM(structured_record->'systemic_examination'->>'otoscope_left_ear'), '')),
    sys_nose = COALESCE(sys_nose, NULLIF(TRIM(structured_record->'systemic_examination'->>'sys_nose'), '')),
    sys_throat = COALESCE(sys_throat, NULLIF(TRIM(structured_record->'systemic_examination'->>'sys_throat'), '')),
    sys_skin = COALESCE(sys_skin, NULLIF(TRIM(structured_record->'systemic_examination'->>'sys_skin'), '')),
    sys_hair = COALESCE(sys_hair, NULLIF(TRIM(structured_record->'systemic_examination'->>'sys_hair'), '')),
    sys_other_systems = COALESCE(sys_other_systems, NULLIF(TRIM(structured_record->'systemic_examination'->>'sys_other_systems'), '')),
    vision_aid_status = COALESCE(vision_aid_status, NULLIF(TRIM(structured_record->'vision_assessment'->>'vision_aid_status'), '')),
    dental_status = COALESCE(dental_status, NULLIF(TRIM(structured_record->'dental_assessment'->>'dental_status'), '')),
    dental_abnormality = COALESCE(dental_abnormality, NULLIF(TRIM(structured_record->'dental_assessment'->>'dental_abnormality'), '')),
    dental_advice = COALESCE(dental_advice, NULLIF(TRIM(structured_record->'dental_assessment'->>'dental_advice'), '')),
    doctor_name = COALESCE(doctor_name, NULLIF(TRIM(structured_record->'health_assessment'->>'doctor_name'), '')),
    doctor_signature = COALESCE(doctor_signature, NULLIF(TRIM(structured_record->'health_assessment'->>'doctor_signature'), ''))
WHERE structured_record IS NOT NULL AND structured_record != '{}'::jsonb;

-- -----------------------------------------------------------------------------
-- 13. COMPREHENSIVE RLS POLICIES (EMAIL VERIFICATION & WORKER SCOPING)
-- -----------------------------------------------------------------------------
ALTER TABLE public.camp_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.export_audit_log ENABLE ROW LEVEL SECURITY;

-- 13.1 Service Role Full Bypass
DROP POLICY IF EXISTS service_role_all_camp_members ON public.camp_members;
CREATE POLICY service_role_all_camp_members ON public.camp_members 
    FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_export_audit ON public.export_audit_log;
CREATE POLICY service_role_all_export_audit ON public.export_audit_log 
    FOR ALL TO service_role USING (true) WITH CHECK (true);

-- 13.2 Camps Policies
DROP POLICY IF EXISTS tenant_select_camps ON public.camps;
CREATE POLICY tenant_select_camps ON public.camps
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND (
            public.is_community_admin()
            OR (
                is_archived = FALSE AND EXISTS (
                    SELECT 1 FROM public.camp_members cm
                    WHERE cm.camp_id = public.camps.id
                      AND cm.user_id = public.current_doctor_id()
                      AND cm.is_active = TRUE
                )
            )
        )
    );

DROP POLICY IF EXISTS tenant_admin_insert_camps ON public.camps;
CREATE POLICY tenant_admin_insert_camps ON public.camps
    FOR INSERT TO authenticated
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    );

DROP POLICY IF EXISTS tenant_admin_update_camps ON public.camps;
CREATE POLICY tenant_admin_update_camps ON public.camps
    FOR UPDATE TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    )
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    );

DROP POLICY IF EXISTS tenant_admin_delete_camps ON public.camps;
CREATE POLICY tenant_admin_delete_camps ON public.camps
    FOR DELETE TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    );

-- 13.3 Camp Members Policies
DROP POLICY IF EXISTS tenant_select_camp_members ON public.camp_members;
CREATE POLICY tenant_select_camp_members ON public.camp_members
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND (
            public.is_community_admin() OR user_id = public.current_doctor_id()
        )
    );

DROP POLICY IF EXISTS tenant_admin_manage_camp_members ON public.camp_members;
CREATE POLICY tenant_admin_manage_camp_members ON public.camp_members
    FOR ALL TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    )
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    );

-- 13.4 Paediatric Records Policies
DROP POLICY IF EXISTS tenant_select_paediatric_records ON public.paediatric_records;
CREATE POLICY tenant_select_paediatric_records ON public.paediatric_records
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.paediatric_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_insert_paediatric_records ON public.paediatric_records;
CREATE POLICY tenant_insert_paediatric_records ON public.paediatric_records
    FOR INSERT TO authenticated
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.paediatric_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_update_paediatric_records ON public.paediatric_records;
CREATE POLICY tenant_update_paediatric_records ON public.paediatric_records
    FOR UPDATE TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.paediatric_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    )
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.paediatric_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

-- 13.5 Adult Records Policies (Preserves adult workflows)
DROP POLICY IF EXISTS tenant_select_adult_records ON public.adult_records;
CREATE POLICY tenant_select_adult_records ON public.adult_records
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.adult_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_insert_adult_records ON public.adult_records;
CREATE POLICY tenant_insert_adult_records ON public.adult_records
    FOR INSERT TO authenticated
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.adult_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_update_adult_records ON public.adult_records;
CREATE POLICY tenant_update_adult_records ON public.adult_records
    FOR UPDATE TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.adult_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    )
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.adult_records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

-- 13.6 Monolithic Records Policies
DROP POLICY IF EXISTS tenant_select_records ON public.records;
CREATE POLICY tenant_select_records ON public.records
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_insert_records ON public.records;
CREATE POLICY tenant_insert_records ON public.records
    FOR INSERT TO authenticated
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_update_records ON public.records;
CREATE POLICY tenant_update_records ON public.records
    FOR UPDATE TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    )
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.records.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

-- 13.7 Students Directory Policies (Scoped: Workers view students screened in assigned camps)
DROP POLICY IF EXISTS tenant_select_students ON public.students;
CREATE POLICY tenant_select_students ON public.students
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.screening_events se
                JOIN public.camp_members cm ON se.camp_id = cm.camp_id
                WHERE se.student_id = public.students.id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_insert_students ON public.students;
CREATE POLICY tenant_insert_students ON public.students
    FOR INSERT TO authenticated
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
    );

-- 13.8 Screening Events Policies
DROP POLICY IF EXISTS tenant_select_screening_events ON public.screening_events;
CREATE POLICY tenant_select_screening_events ON public.screening_events
    FOR SELECT TO authenticated
    USING (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.screening_events.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

DROP POLICY IF EXISTS tenant_insert_screening_events ON public.screening_events;
CREATE POLICY tenant_insert_screening_events ON public.screening_events
    FOR INSERT TO authenticated
    WITH CHECK (
        community_id = public.current_community_id() 
        AND public.is_email_verified()
        AND (
            public.is_community_admin()
            OR EXISTS (
                SELECT 1 FROM public.camp_members cm
                WHERE cm.camp_id = public.screening_events.camp_id
                  AND cm.user_id = public.current_doctor_id()
                  AND cm.is_active = TRUE
            )
        )
    );

-- 13.9 Export Audit Log Policies (Admins Read-Only; Writes Strictly Service-Role)
DROP POLICY IF EXISTS tenant_admin_select_export_audit ON public.export_audit_log;
CREATE POLICY tenant_admin_select_export_audit ON public.export_audit_log
    FOR SELECT TO authenticated
    USING (
        org_id = public.current_community_id() 
        AND public.is_email_verified() 
        AND public.is_community_admin()
    );

COMMIT;


-- ============================================================================
-- PHASE 2C: USERS, PROFILES, MEMBERSHIPS & INVITATIONS TABLES
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.users (
    id UUID PRIMARY KEY DEFAULT extensions.uuid_generate_v4(),
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT,
    password_salt TEXT,
    full_name TEXT NOT NULL,
    phone TEXT,
    avatar_url TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    email_verified BOOLEAN NOT NULL DEFAULT FALSE,
    email_verified_at TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.user_profiles (
    user_id UUID PRIMARY KEY REFERENCES public.users(id) ON DELETE CASCADE,
    specialization TEXT DEFAULT 'General Physician',
    medical_license_number TEXT,
    qualification TEXT,
    bio TEXT,
    default_pin_hash TEXT,
    default_pin_salt TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.community_memberships (
    id UUID PRIMARY KEY DEFAULT extensions.uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
    role_id TEXT NOT NULL DEFAULT 'doctor',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('pending', 'pending_approval', 'active', 'rejected', 'removed')),
    joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by UUID,
    approved_at TIMESTAMPTZ,
    rejected_by UUID,
    rejected_at TIMESTAMPTZ,
    rejection_reason TEXT,
    UNIQUE (user_id, community_id)
);

CREATE TABLE IF NOT EXISTS public.invitations (
    id UUID PRIMARY KEY DEFAULT extensions.uuid_generate_v4(),
    code TEXT NOT NULL UNIQUE,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
    email TEXT,
    role_id TEXT NOT NULL DEFAULT 'doctor',
    max_uses INTEGER NOT NULL DEFAULT 1,
    use_count INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ NOT NULL,
    is_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    created_by UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    requires_admin_approval BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS public.invitation_responses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invitation_id UUID NOT NULL REFERENCES public.invitations(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    community_id UUID NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
    response TEXT NOT NULL CHECK (response IN ('accepted', 'declined')),
    responded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    metadata JSONB
);

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.community_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.invitation_responses ENABLE ROW LEVEL SECURITY;


-- ============================================================================
-- I2I CLINICAL INTELLIGENCE PLATFORM
-- PHASE 2C: COMMUNITY MEMBERSHIP & INVITATION TRANSACTION FUNCTIONS
-- ============================================================================
-- Status: PROPOSED MIGRATION — NOT EXECUTED
-- DO NOT EXECUTE WITHOUT EXPLICIT APPROVAL
--
-- Compatible with: PostgreSQL 13+ / Supabase PostgreSQL
--
-- SECURITY:
--   * SECURITY DEFINER functions use a fixed search_path.
--   * Function execution is revoked from PUBLIC, anon and authenticated.
--   * Only service_role receives EXECUTE permission.
--   * Flask must verify the Supabase JWT before calling these functions.
--   * Flask must derive user ID, email, email verification and account type
--     from trusted authentication data, not request-body values.
--   * public.users is checked for matching user ID, email and active status.
--   * Email verification and account_type remain trusted Flask assertions.
--
-- SCHEMA ASSUMPTIONS VERIFIED IN THE LIVE DATABASE:
--   * community_memberships already has the required status constraint.
--   * community_memberships already has approval/rejection audit columns.
--   * invitations already has requires_admin_approval.
--   * invitation_responses already exists with its required constraints.
--   * Existing database role field_worker represents the application User.
--
-- THIS IS A FUNCTIONS-ONLY MIGRATION:
--   It intentionally does not alter tables, constraints or indexes.
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 1. REVOKE PRIVILEGES FROM ALL EXISTING FUNCTIONS WITH THESE NAMES
-- ----------------------------------------------------------------------------
-- This includes obsolete overloads. Known obsolete signatures are dropped
-- below without CASCADE, so dependencies cause a safe failure instead of
-- silently deleting dependent objects.
-- ----------------------------------------------------------------------------

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT p.oid::regprocedure AS func_signature
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n
          ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND p.prokind = 'f'
          AND p.proname IN (
              'rpc_redeem_invitation_atomic',
              'rpc_accept_invitation_atomic',
              'rpc_decline_invitation_atomic',
              'rpc_create_community_atomic',
              'rpc_admin_review_membership_atomic',
              'rpc_approve_membership_atomic'
          )
    LOOP
        EXECUTE pg_catalog.format(
            'REVOKE ALL ON FUNCTION %s FROM PUBLIC, anon, authenticated, service_role',
            r.func_signature
        );
    END LOOP;
END;
$$;

-- ----------------------------------------------------------------------------
-- 2. DROP KNOWN OBSOLETE FUNCTION OVERLOADS
-- ----------------------------------------------------------------------------
-- Current canonical signatures are retained and replaced below.
-- No CASCADE is used.
-- ----------------------------------------------------------------------------

DROP FUNCTION IF EXISTS public.rpc_redeem_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN
);

DROP FUNCTION IF EXISTS public.rpc_redeem_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT, TEXT, JSONB
);

DROP FUNCTION IF EXISTS public.rpc_accept_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN
);

DROP FUNCTION IF EXISTS public.rpc_accept_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT, TEXT, JSONB
);

DROP FUNCTION IF EXISTS public.rpc_decline_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT, JSONB
);

DROP FUNCTION IF EXISTS public.rpc_create_community_atomic(
    TEXT, TEXT, UUID, TEXT, TEXT, JSONB
);

DROP FUNCTION IF EXISTS public.rpc_create_community_atomic(
    TEXT, TEXT, UUID, TEXT, TEXT, TEXT, JSONB
);

DROP FUNCTION IF EXISTS public.rpc_approve_membership_atomic(
    UUID, UUID, BOOLEAN, TEXT
);

DROP FUNCTION IF EXISTS public.rpc_admin_review_membership_atomic(
    UUID, UUID, BOOLEAN, TEXT
);


-- ============================================================================
-- 3. READ-ONLY INVITATION PREVIEW
-- ============================================================================
-- Function:
--   rpc_redeem_invitation_atomic(
--       p_code,
--       p_user_id,
--       p_user_email,
--       p_email_verified,
--       p_account_type
--   )
--
-- This function ONLY validates and previews an invitation.
-- It does not increment use_count, insert a response, or create membership.
-- The acceptance function below performs those writes atomically.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.rpc_redeem_invitation_atomic(
    p_code TEXT,
    p_user_id UUID,
    p_user_email TEXT,
    p_email_verified BOOLEAN,
    p_account_type TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_user RECORD;
    v_inv RECORD;
    v_comm RECORD;
    v_existing_resp RECORD;
    v_existing_mem RECORD;
    v_target_role RECORD;

    v_clean_code TEXT;
    v_clean_email TEXT;
    v_clean_account_type TEXT;
BEGIN
    -- 1. Validate required inputs.

    IF p_code IS NULL OR pg_catalog.btrim(p_code) = '' THEN
        RAISE EXCEPTION
            'INVALID_CODE: Invitation code is required and cannot be empty.';
    END IF;

    IF p_user_id IS NULL THEN
        RAISE EXCEPTION
            'INVALID_USER: User ID is required.';
    END IF;

    IF p_user_email IS NULL OR pg_catalog.btrim(p_user_email) = '' THEN
        RAISE EXCEPTION
            'INVALID_EMAIL: User email is required and cannot be empty.';
    END IF;

    IF p_account_type IS NULL OR pg_catalog.btrim(p_account_type) = '' THEN
        RAISE EXCEPTION
            'INVALID_ACCOUNT_TYPE: Trusted account type is required.';
    END IF;

    v_clean_account_type := pg_catalog.lower(
        pg_catalog.btrim(p_account_type)
    );

    IF v_clean_account_type NOT IN ('doctor', 'user') THEN
        RAISE EXCEPTION
            'INVALID_ACCOUNT_TYPE: Account type must be doctor or user.';
    END IF;

    IF p_email_verified IS NOT TRUE THEN
        RAISE EXCEPTION
            'EMAIL_NOT_VERIFIED: Account email must be verified.';
    END IF;

    v_clean_code := pg_catalog.upper(pg_catalog.btrim(p_code));
    v_clean_email := pg_catalog.lower(pg_catalog.btrim(p_user_email));

    -- 2. Confirm the supplied identity matches an active application user.
    -- Email verification itself must be established by Flask from Supabase.

    SELECT id, email, status
    INTO v_user
    FROM public.users
    WHERE id = p_user_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'USER_NOT_FOUND: No application user exists for this user ID.';
    END IF;

    IF v_user.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION
            'USER_INACTIVE: The application user account is not active.';
    END IF;

    IF pg_catalog.lower(pg_catalog.btrim(v_user.email))
       IS DISTINCT FROM v_clean_email THEN
        RAISE EXCEPTION
            'USER_EMAIL_MISMATCH: Supplied email does not match the application user.';
    END IF;

    -- 3. Find invitation.

    SELECT *
    INTO v_inv
    FROM public.invitations
    WHERE code = v_clean_code;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'INVITATION_NOT_FOUND: Invitation code does not exist.';
    END IF;

    -- 4. Verify associated community exists and is active.

    SELECT id, name, is_active
    INTO v_comm
    FROM public.communities
    WHERE id = v_inv.community_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'COMMUNITY_NOT_FOUND: The invitation community does not exist.';
    END IF;

    IF v_comm.is_active IS NOT TRUE THEN
        RAISE EXCEPTION
            'COMMUNITY_INACTIVE: This community is inactive or archived.';
    END IF;

    -- 5. Validate invitation status and expiry.

    IF v_inv.is_revoked IS NOT FALSE THEN
        RAISE EXCEPTION
            'INVITATION_REVOKED: This invitation has been revoked or is invalid.';
    END IF;

    IF v_inv.expires_at IS NULL OR v_inv.expires_at <= pg_catalog.now() THEN
        RAISE EXCEPTION
            'INVITATION_EXPIRED: This invitation has expired or has an invalid expiry.';
    END IF;

    -- 6. Validate invitation capacity.

    IF v_inv.max_uses IS NULL OR v_inv.use_count IS NULL THEN
        RAISE EXCEPTION
            'INVITATION_INVALID_CAPACITY: Usage counters cannot be NULL.';
    END IF;

    IF v_inv.max_uses <= 0 THEN
        RAISE EXCEPTION
            'INVITATION_INVALID_CAPACITY: max_uses must be greater than zero.';
    END IF;

    IF v_inv.use_count < 0 THEN
        RAISE EXCEPTION
            'INVITATION_INVALID_CAPACITY: use_count cannot be negative.';
    END IF;

    IF v_inv.use_count >= v_inv.max_uses THEN
        RAISE EXCEPTION
            'INVITATION_EXHAUSTED: This invitation has reached its maximum uses (% of %).',
            v_inv.use_count,
            v_inv.max_uses;
    END IF;

    -- 7. Validate optional email targeting.

    IF v_inv.email IS NOT NULL
       AND pg_catalog.btrim(v_inv.email) <> ''
       AND pg_catalog.lower(pg_catalog.btrim(v_inv.email))
           IS DISTINCT FROM v_clean_email THEN
        RAISE EXCEPTION
            'INVITATION_EMAIL_MISMATCH: This invitation was issued for another email.';
    END IF;

    -- 8. Standard invitations cannot grant administrative roles.

    IF v_inv.role_id IN ('community_admin', 'super_admin') THEN
        RAISE EXCEPTION
            'PRIVILEGED_ROLE_PROHIBITED: Administrative roles cannot be granted through standard invitation redemption.';
    END IF;

    -- 9. Enforce account type to community role compatibility.
    -- The database role field_worker represents the application User account.

    IF v_clean_account_type = 'doctor'
       AND v_inv.role_id IS DISTINCT FROM 'doctor' THEN
        RAISE EXCEPTION
            'ROLE_INCOMPATIBLE: Doctor accounts may only receive the doctor community role.';
    END IF;

    IF v_clean_account_type = 'user'
       AND v_inv.role_id IS DISTINCT FROM 'field_worker' THEN
        RAISE EXCEPTION
            'ROLE_INCOMPATIBLE: User accounts may only receive the field_worker database role.';
    END IF;

    -- 10. Confirm the invitation role exists.

    SELECT id
    INTO v_target_role
    FROM public.roles
    WHERE id = v_inv.role_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'INVALID_ROLE: The invitation role does not exist.';
    END IF;

    -- 11. Enforce invitation response finality.

    SELECT id, response
    INTO v_existing_resp
    FROM public.invitation_responses
    WHERE invitation_id = v_inv.id
      AND user_id = p_user_id;

    IF FOUND THEN
        IF v_existing_resp.response = 'accepted' THEN
            RAISE EXCEPTION
                'ALREADY_REDEEMED: You have already accepted this invitation.';
        ELSIF v_existing_resp.response = 'declined' THEN
            RAISE EXCEPTION
                'INVITATION_PREVIOUSLY_DECLINED: You have already declined this invitation. A new invitation is required.';
        END IF;
    END IF;

    -- 12. Prevent automatic reactivation or duplicate membership.

    SELECT id, status
    INTO v_existing_mem
    FROM public.community_memberships
    WHERE community_id = v_inv.community_id
      AND user_id = p_user_id;

    IF FOUND THEN
        IF v_existing_mem.status = 'active' THEN
            RAISE EXCEPTION
                'ALREADY_ACTIVE_MEMBER: You are already an active community member.';
        ELSIF v_existing_mem.status = 'pending' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_PENDING_APPROVAL: Your membership is already awaiting approval.';
        ELSIF v_existing_mem.status = 'revoked' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_REVOKED: A revoked membership cannot be reactivated through invitation redemption.';
        ELSIF v_existing_mem.status = 'rejected' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_PREVIOUSLY_REJECTED: A newly authorized invitation is required.';
        ELSIF v_existing_mem.status = 'inactive' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_INACTIVE: An inactive membership cannot be automatically reactivated.';
        ELSE
            RAISE EXCEPTION
                'MEMBERSHIP_EXISTS: A membership already exists in state "%".',
                v_existing_mem.status;
        END IF;
    END IF;

    -- 13. Return preview only. No database writes occur in this function.

    RETURN pg_catalog.jsonb_build_object(
        'valid', TRUE,
        'invitation_id', v_inv.id,
        'community_id', v_inv.community_id,
        'community_name', v_comm.name,
        'role_id', v_inv.role_id,
        'requires_admin_approval', v_inv.requires_admin_approval,
        'will_require_approval', v_inv.requires_admin_approval,
        'expires_at', v_inv.expires_at,
        'max_uses', v_inv.max_uses,
        'use_count', v_inv.use_count,
        'message', 'Invitation code is valid.'
    );
END;
$$;

REVOKE ALL ON FUNCTION public.rpc_redeem_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT
) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rpc_redeem_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT
) TO service_role;


-- ============================================================================
-- 4. ATOMIC INVITATION ACCEPTANCE
-- ============================================================================
-- Performs all acceptance writes in one database transaction:
--   1. Lock invitation.
--   2. Validate user, invitation and community.
--   3. Serialize same-user/same-community acceptances.
--   4. Increment invitation use_count.
--   5. Insert accepted response.
--   6. Insert membership as active or pending.
--
-- If any step fails, PostgreSQL rolls back the entire function transaction.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.rpc_accept_invitation_atomic(
    p_code TEXT,
    p_user_id UUID,
    p_user_email TEXT,
    p_email_verified BOOLEAN,
    p_account_type TEXT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_user RECORD;
    v_inv RECORD;
    v_comm RECORD;
    v_existing_resp RECORD;
    v_existing_mem RECORD;
    v_target_role RECORD;

    v_status TEXT;
    v_clean_code TEXT;
    v_clean_email TEXT;
    v_clean_account_type TEXT;
    v_rows_updated INTEGER;
BEGIN
    -- 1. Validate required inputs.

    IF p_code IS NULL OR pg_catalog.btrim(p_code) = '' THEN
        RAISE EXCEPTION
            'INVALID_CODE: Invitation code is required.';
    END IF;

    IF p_user_id IS NULL THEN
        RAISE EXCEPTION
            'INVALID_USER: User ID is required.';
    END IF;

    IF p_user_email IS NULL OR pg_catalog.btrim(p_user_email) = '' THEN
        RAISE EXCEPTION
            'INVALID_EMAIL: User email is required.';
    END IF;

    IF p_account_type IS NULL OR pg_catalog.btrim(p_account_type) = '' THEN
        RAISE EXCEPTION
            'INVALID_ACCOUNT_TYPE: Trusted account type is required.';
    END IF;

    v_clean_account_type := pg_catalog.lower(
        pg_catalog.btrim(p_account_type)
    );

    IF v_clean_account_type NOT IN ('doctor', 'user') THEN
        RAISE EXCEPTION
            'INVALID_ACCOUNT_TYPE: Account type must be doctor or user.';
    END IF;

    IF p_email_verified IS NOT TRUE THEN
        RAISE EXCEPTION
            'EMAIL_NOT_VERIFIED: Account email must be verified.';
    END IF;

    v_clean_code := pg_catalog.upper(pg_catalog.btrim(p_code));
    v_clean_email := pg_catalog.lower(pg_catalog.btrim(p_user_email));

    -- 2. Validate application user identity.

    SELECT id, email, status
    INTO v_user
    FROM public.users
    WHERE id = p_user_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'USER_NOT_FOUND: No application user exists for this user ID.';
    END IF;

    IF v_user.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION
            'USER_INACTIVE: The application user account is not active.';
    END IF;

    IF pg_catalog.lower(pg_catalog.btrim(v_user.email))
       IS DISTINCT FROM v_clean_email THEN
        RAISE EXCEPTION
            'USER_EMAIL_MISMATCH: Supplied email does not match the application user.';
    END IF;

    -- 3. Lock invitation to serialize acceptance and decline for this code.

    SELECT *
    INTO v_inv
    FROM public.invitations
    WHERE code = v_clean_code
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'INVITATION_NOT_FOUND: Invitation code does not exist.';
    END IF;

    -- 4. Verify community is active.

    SELECT id, name, is_active
    INTO v_comm
    FROM public.communities
    WHERE id = v_inv.community_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'COMMUNITY_NOT_FOUND: The invitation community does not exist.';
    END IF;

    IF v_comm.is_active IS NOT TRUE THEN
        RAISE EXCEPTION
            'COMMUNITY_INACTIVE: This community is inactive or archived.';
    END IF;

    -- 5. Serialize acceptance of different codes by the same user
    --    for the same community.
    --
    -- The unique constraint on (user_id, community_id) remains the final
    -- database-level duplicate membership safeguard.

    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtext(p_user_id::TEXT),
        pg_catalog.hashtext(v_inv.community_id::TEXT)
    );

    -- 6. Revalidate invitation state while its row is locked.

    IF v_inv.is_revoked IS NOT FALSE THEN
        RAISE EXCEPTION
            'INVITATION_REVOKED: This invitation has been revoked or is invalid.';
    END IF;

    IF v_inv.expires_at IS NULL OR v_inv.expires_at <= pg_catalog.now() THEN
        RAISE EXCEPTION
            'INVITATION_EXPIRED: This invitation has expired or has an invalid expiry.';
    END IF;

    IF v_inv.max_uses IS NULL OR v_inv.use_count IS NULL THEN
        RAISE EXCEPTION
            'INVITATION_INVALID_CAPACITY: Usage counters cannot be NULL.';
    END IF;

    IF v_inv.max_uses <= 0 OR v_inv.use_count < 0 THEN
        RAISE EXCEPTION
            'INVITATION_INVALID_CAPACITY: Invitation usage counters are invalid.';
    END IF;

    IF v_inv.use_count >= v_inv.max_uses THEN
        RAISE EXCEPTION
            'INVITATION_EXHAUSTED: This invitation has reached its maximum uses (% of %).',
            v_inv.use_count,
            v_inv.max_uses;
    END IF;

    -- 7. Validate optional email targeting.

    IF v_inv.email IS NOT NULL
       AND pg_catalog.btrim(v_inv.email) <> ''
       AND pg_catalog.lower(pg_catalog.btrim(v_inv.email))
           IS DISTINCT FROM v_clean_email THEN
        RAISE EXCEPTION
            'INVITATION_EMAIL_MISMATCH: This invitation was issued for another email.';
    END IF;

    -- 8. Prevent administrative role assignment through invitations.

    IF v_inv.role_id IN ('community_admin', 'super_admin') THEN
        RAISE EXCEPTION
            'PRIVILEGED_ROLE_PROHIBITED: Administrative roles cannot be granted through standard invitation redemption.';
    END IF;

    -- 9. Validate account type and invitation role.

    IF v_clean_account_type = 'doctor'
       AND v_inv.role_id IS DISTINCT FROM 'doctor' THEN
        RAISE EXCEPTION
            'ROLE_INCOMPATIBLE: Doctor accounts may only receive the doctor community role.';
    END IF;

    IF v_clean_account_type = 'user'
       AND v_inv.role_id IS DISTINCT FROM 'field_worker' THEN
        RAISE EXCEPTION
            'ROLE_INCOMPATIBLE: User accounts may only receive the field_worker database role.';
    END IF;

    SELECT id
    INTO v_target_role
    FROM public.roles
    WHERE id = v_inv.role_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'INVALID_ROLE: The invitation role does not exist.';
    END IF;

    -- 10. Check for a previous response to this invitation.

    SELECT id, response
    INTO v_existing_resp
    FROM public.invitation_responses
    WHERE invitation_id = v_inv.id
      AND user_id = p_user_id
    FOR UPDATE;

    IF FOUND THEN
        IF v_existing_resp.response = 'accepted' THEN
            RAISE EXCEPTION
                'ALREADY_REDEEMED: You have already accepted this invitation.';
        ELSIF v_existing_resp.response = 'declined' THEN
            RAISE EXCEPTION
                'INVITATION_PREVIOUSLY_DECLINED: You have already declined this invitation. A new invitation is required.';
        END IF;
    END IF;

    -- 11. Prevent duplicate or automatic membership reactivation.

    SELECT id, status
    INTO v_existing_mem
    FROM public.community_memberships
    WHERE community_id = v_inv.community_id
      AND user_id = p_user_id;

    IF FOUND THEN
        IF v_existing_mem.status = 'active' THEN
            RAISE EXCEPTION
                'ALREADY_ACTIVE_MEMBER: You are already an active community member.';
        ELSIF v_existing_mem.status = 'pending' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_PENDING_APPROVAL: Your membership is already awaiting approval.';
        ELSIF v_existing_mem.status = 'revoked' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_REVOKED: A revoked membership cannot be reactivated through invitation redemption.';
        ELSIF v_existing_mem.status = 'rejected' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_PREVIOUSLY_REJECTED: A newly authorized invitation is required.';
        ELSIF v_existing_mem.status = 'inactive' THEN
            RAISE EXCEPTION
                'MEMBERSHIP_INACTIVE: An inactive membership cannot be automatically reactivated.';
        ELSE
            RAISE EXCEPTION
                'MEMBERSHIP_EXISTS: A membership already exists in state "%".',
                v_existing_mem.status;
        END IF;
    END IF;

    -- 12. Determine membership state.
    -- Admin-created invitations activate immediately.
    -- Doctor-member-created invitations require Admin approval.

    IF v_inv.requires_admin_approval IS TRUE THEN
        v_status := 'pending';
    ELSE
        v_status := 'active';
    END IF;

    -- 13. Increment usage with a guarded update.

    UPDATE public.invitations
    SET use_count = use_count + 1
    WHERE id = v_inv.id
      AND is_revoked IS FALSE
      AND expires_at > pg_catalog.now()
      AND use_count = v_inv.use_count
      AND use_count < max_uses;

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;

    IF v_rows_updated <> 1 THEN
        RAISE EXCEPTION
            'INVITATION_USAGE_UPDATE_FAILED: Invitation capacity changed or the invitation is no longer valid.';
    END IF;

    -- 14. Record accepted response.

    INSERT INTO public.invitation_responses (
        invitation_id,
        user_id,
        community_id,
        response,
        responded_at
    )
    VALUES (
        v_inv.id,
        p_user_id,
        v_inv.community_id,
        'accepted',
        pg_catalog.now()
    );

    -- 15. Create membership.

    INSERT INTO public.community_memberships (
        user_id,
        community_id,
        role_id,
        status,
        joined_at,
        updated_at
    )
    VALUES (
        p_user_id,
        v_inv.community_id,
        v_inv.role_id,
        v_status,
        pg_catalog.now(),
        pg_catalog.now()
    );

    -- 16. Return result.

    RETURN pg_catalog.jsonb_build_object(
        'success', TRUE,
        'status', v_status,
        'community_id', v_inv.community_id,
        'community_name', v_comm.name,
        'role_id', v_inv.role_id,
        'message',
        CASE
            WHEN v_status = 'active'
                THEN 'Successfully joined community workspace.'
            ELSE
                'Invitation accepted. Membership is pending Community Admin approval.'
        END
    );
END;
$$;

REVOKE ALL ON FUNCTION public.rpc_accept_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT
) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rpc_accept_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN, TEXT
) TO service_role;


-- ============================================================================
-- 5. ATOMIC INVITATION DECLINE
-- ============================================================================
-- Records a persistent declined response.
-- Does not increment invitation use_count.
-- A declined invitation cannot subsequently be accepted by the same user.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.rpc_decline_invitation_atomic(
    p_code TEXT,
    p_user_id UUID,
    p_user_email TEXT,
    p_email_verified BOOLEAN
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_user RECORD;
    v_inv RECORD;
    v_comm RECORD;
    v_existing_resp RECORD;

    v_clean_code TEXT;
    v_clean_email TEXT;
BEGIN
    -- 1. Validate inputs.

    IF p_code IS NULL OR pg_catalog.btrim(p_code) = '' THEN
        RAISE EXCEPTION
            'INVALID_CODE: Invitation code is required.';
    END IF;

    IF p_user_id IS NULL THEN
        RAISE EXCEPTION
            'INVALID_USER: User ID is required.';
    END IF;

    IF p_user_email IS NULL OR pg_catalog.btrim(p_user_email) = '' THEN
        RAISE EXCEPTION
            'INVALID_EMAIL: User email is required.';
    END IF;

    IF p_email_verified IS NOT TRUE THEN
        RAISE EXCEPTION
            'EMAIL_NOT_VERIFIED: Account email must be verified.';
    END IF;

    v_clean_code := pg_catalog.upper(pg_catalog.btrim(p_code));
    v_clean_email := pg_catalog.lower(pg_catalog.btrim(p_user_email));

    -- 2. Validate application user identity.

    SELECT id, email, status
    INTO v_user
    FROM public.users
    WHERE id = p_user_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'USER_NOT_FOUND: No application user exists for this user ID.';
    END IF;

    IF v_user.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION
            'USER_INACTIVE: The application user account is not active.';
    END IF;

    IF pg_catalog.lower(pg_catalog.btrim(v_user.email))
       IS DISTINCT FROM v_clean_email THEN
        RAISE EXCEPTION
            'USER_EMAIL_MISMATCH: Supplied email does not match the application user.';
    END IF;

    -- 3. Lock invitation to serialize against acceptance on the same code.

    SELECT *
    INTO v_inv
    FROM public.invitations
    WHERE code = v_clean_code
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'INVITATION_NOT_FOUND: Invitation code does not exist.';
    END IF;

    -- 4. Verify associated community.

    SELECT id, is_active
    INTO v_comm
    FROM public.communities
    WHERE id = v_inv.community_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'COMMUNITY_NOT_FOUND: The invitation community does not exist.';
    END IF;

    IF v_comm.is_active IS NOT TRUE THEN
        RAISE EXCEPTION
            'COMMUNITY_INACTIVE: This community is inactive or archived.';
    END IF;

    -- 5. Validate invitation state.

    IF v_inv.is_revoked IS NOT FALSE THEN
        RAISE EXCEPTION
            'INVITATION_REVOKED: This invitation has been revoked or is invalid.';
    END IF;

    IF v_inv.expires_at IS NULL OR v_inv.expires_at <= pg_catalog.now() THEN
        RAISE EXCEPTION
            'INVITATION_EXPIRED: This invitation has expired or has an invalid expiry.';
    END IF;

    -- 6. Validate optional email targeting.

    IF v_inv.email IS NOT NULL
       AND pg_catalog.btrim(v_inv.email) <> ''
       AND pg_catalog.lower(pg_catalog.btrim(v_inv.email))
           IS DISTINCT FROM v_clean_email THEN
        RAISE EXCEPTION
            'INVITATION_EMAIL_MISMATCH: This invitation was issued for another email.';
    END IF;

    -- 7. Enforce response finality.

    SELECT id, response
    INTO v_existing_resp
    FROM public.invitation_responses
    WHERE invitation_id = v_inv.id
      AND user_id = p_user_id
    FOR UPDATE;

    IF FOUND THEN
        IF v_existing_resp.response = 'accepted' THEN
            RAISE EXCEPTION
                'ALREADY_ACCEPTED: You have already accepted this invitation and cannot decline it.';
        ELSIF v_existing_resp.response = 'declined' THEN
            RAISE EXCEPTION
                'ALREADY_DECLINED: You have already declined this invitation.';
        END IF;
    END IF;

    -- 8. Record decline. No invitation usage increment occurs.

    INSERT INTO public.invitation_responses (
        invitation_id,
        user_id,
        community_id,
        response,
        responded_at
    )
    VALUES (
        v_inv.id,
        p_user_id,
        v_inv.community_id,
        'declined',
        pg_catalog.now()
    );

    RETURN pg_catalog.jsonb_build_object(
        'success', TRUE,
        'message', 'Invitation declined.'
    );
END;
$$;

REVOKE ALL ON FUNCTION public.rpc_decline_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN
) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rpc_decline_invitation_atomic(
    TEXT, UUID, TEXT, BOOLEAN
) TO service_role;


-- ============================================================================
-- 6. ATOMIC COMMUNITY CREATION
-- ============================================================================
-- Creates a community and the founder's active community_admin membership.
--
-- The creator must:
--   * Exist in public.users.
--   * Have active account status.
--   * Have a matching email and full name.
--   * Be a verified Doctor according to trusted Flask authentication data.
--
-- The function uses the canonical name and email stored in public.users.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.rpc_create_community_atomic(
    p_name TEXT,
    p_code TEXT,
    p_creator_id UUID,
    p_creator_name TEXT,
    p_creator_email TEXT,
    p_user_role TEXT,
    p_email_verified BOOLEAN
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_creator RECORD;

    v_comm_id UUID;
    v_mem_id UUID;

    v_clean_name TEXT;
    v_clean_code TEXT;
    v_clean_creator_name TEXT;
    v_clean_creator_email TEXT;

    v_constraint_name TEXT;
    v_err_message TEXT;
BEGIN
    -- 1. Validate inputs.

    IF p_creator_id IS NULL THEN
        RAISE EXCEPTION
            'INVALID_CREATOR: Creator user ID is required.';
    END IF;

    IF p_creator_name IS NULL OR pg_catalog.btrim(p_creator_name) = '' THEN
        RAISE EXCEPTION
            'CREATOR_NAME_REQUIRED: Creator name is required.';
    END IF;

    IF p_creator_email IS NULL OR pg_catalog.btrim(p_creator_email) = '' THEN
        RAISE EXCEPTION
            'INVALID_EMAIL: Creator email is required.';
    END IF;

    v_clean_name := pg_catalog.btrim(COALESCE(p_name, ''));
    v_clean_code := pg_catalog.upper(
        pg_catalog.btrim(COALESCE(p_code, ''))
    );

    IF v_clean_name = '' THEN
        RAISE EXCEPTION
            'COMMUNITY_NAME_REQUIRED: Community name cannot be empty.';
    END IF;

    IF v_clean_code = '' THEN
        RAISE EXCEPTION
            'COMMUNITY_CODE_REQUIRED: Community code cannot be empty.';
    END IF;

    v_clean_creator_name := pg_catalog.btrim(p_creator_name);
    v_clean_creator_email := pg_catalog.lower(
        pg_catalog.btrim(p_creator_email)
    );

    -- 2. Load canonical creator information from public.users.

    SELECT id, email, full_name, status
    INTO v_creator
    FROM public.users
    WHERE id = p_creator_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'CREATOR_NOT_FOUND: Creator does not exist in public.users.';
    END IF;

    IF v_creator.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION
            'CREATOR_INACTIVE: Creator account is not active.';
    END IF;

    IF pg_catalog.lower(pg_catalog.btrim(v_creator.email))
       IS DISTINCT FROM v_clean_creator_email THEN
        RAISE EXCEPTION
            'CREATOR_EMAIL_MISMATCH: Supplied creator email does not match the application user.';
    END IF;

    IF pg_catalog.btrim(v_creator.full_name)
       IS DISTINCT FROM v_clean_creator_name THEN
        RAISE EXCEPTION
            'CREATOR_NAME_MISMATCH: Supplied creator name does not match the application user.';
    END IF;

    -- 3. Validate trusted account type and email verification.
    -- Flask must derive these values from the verified Supabase identity.

    IF p_user_role IS NULL
       OR pg_catalog.lower(pg_catalog.btrim(p_user_role))
          IS DISTINCT FROM 'doctor' THEN
        RAISE EXCEPTION
            'FORBIDDEN: Only Doctor accounts may create communities.';
    END IF;

    IF p_email_verified IS NOT TRUE THEN
        RAISE EXCEPTION
            'EMAIL_NOT_VERIFIED: Doctor email must be verified to create a community.';
    END IF;

    -- 4. Prepare IDs.

    v_comm_id := pg_catalog.gen_random_uuid();
    v_mem_id := pg_catalog.gen_random_uuid();

    -- 5. Create community.
    -- Unique code conflicts are translated into a stable application error.

    BEGIN
        INSERT INTO public.communities (
            id,
            name,
            code,
            creator_id,
            creator_name,
            creator_email,
            is_active,
            created_at,
            updated_at
        )
        VALUES (
            v_comm_id,
            v_clean_name,
            v_clean_code,
            p_creator_id,
            v_creator.full_name,
            v_creator.email,
            TRUE,
            pg_catalog.now(),
            pg_catalog.now()
        );

    EXCEPTION
        WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS
                v_constraint_name = CONSTRAINT_NAME,
                v_err_message = MESSAGE_TEXT;

            IF COALESCE(v_constraint_name, v_err_message, '')
               ILIKE '%code%' THEN
                RAISE EXCEPTION
                    'COMMUNITY_CODE_TAKEN: Community code "%" is already in use.',
                    v_clean_code;

            ELSIF COALESCE(v_constraint_name, v_err_message, '')
                  ILIKE '%slug%' THEN
                RAISE EXCEPTION
                    'COMMUNITY_SLUG_TAKEN: Community slug is already in use.';

            ELSE
                RAISE EXCEPTION
                    'COMMUNITY_UNIQUE_VIOLATION: Unique constraint violation on "%".',
                    COALESCE(v_constraint_name, v_err_message, 'unknown');
            END IF;
    END;

    -- 6. Create founder membership as Community Admin.

    INSERT INTO public.community_memberships (
        id,
        user_id,
        community_id,
        role_id,
        status,
        joined_at,
        updated_at
    )
    VALUES (
        v_mem_id,
        p_creator_id,
        v_comm_id,
        'community_admin',
        'active',
        pg_catalog.now(),
        pg_catalog.now()
    );

    RETURN pg_catalog.jsonb_build_object(
        'success', TRUE,
        'community_id', v_comm_id,
        'name', v_clean_name,
        'code', v_clean_code,
        'role', 'community_admin'
    );
END;
$$;

REVOKE ALL ON FUNCTION public.rpc_create_community_atomic(
    TEXT, TEXT, UUID, TEXT, TEXT, TEXT, BOOLEAN
) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rpc_create_community_atomic(
    TEXT, TEXT, UUID, TEXT, TEXT, TEXT, BOOLEAN
) TO service_role;


-- ============================================================================
-- 7. ATOMIC COMMUNITY ADMIN MEMBERSHIP REVIEW
-- ============================================================================
-- Allows an active Community Admin to approve or reject a pending membership.
--
-- Authorizes only active community_admin members of the target community.
-- super_admin authority is deferred until global versus community-scoped
-- permissions have been explicitly finalized.
--
-- Validation & Locking approach:
--   1. Validate inputs.
--   2. Verify administrator exists in public.users and is active.
--   3. Read target membership metadata.
--   4. Reject self-review.
--   5. Lock administrator membership and verify community_admin role.
--   6. Lock and revalidate target membership under concurrency.
--   7. Verify target user exists in public.users and is active.
--   8. Update target membership and maintain consistent audit fields.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.rpc_admin_review_membership_atomic(
    p_membership_id UUID,
    p_admin_user_id UUID,
    p_decision TEXT,
    p_reason TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_admin_user RECORD;
    v_target_user RECORD;
    v_mem RECORD;

    v_admin_role TEXT;
    v_new_status TEXT;
    v_clean_decision TEXT;

    v_target_comm_id UUID;
    v_target_user_id UUID;
    v_target_status TEXT;

    v_rows_updated INTEGER;
BEGIN
    -- 1. Validate inputs.

    IF p_membership_id IS NULL THEN
        RAISE EXCEPTION
            'INVALID_MEMBERSHIP: Membership ID is required.';
    END IF;

    IF p_admin_user_id IS NULL THEN
        RAISE EXCEPTION
            'INVALID_ADMIN: Administrator user ID is required.';
    END IF;

    IF p_decision IS NULL OR pg_catalog.btrim(p_decision) = '' THEN
        RAISE EXCEPTION
            'INVALID_DECISION: Decision must be approved or rejected.';
    END IF;

    v_clean_decision := pg_catalog.lower(
        pg_catalog.btrim(p_decision)
    );

    IF v_clean_decision NOT IN ('approved', 'rejected') THEN
        RAISE EXCEPTION
            'INVALID_DECISION: Decision must be approved or rejected.';
    END IF;

    -- 2. Verify administrator exists in public.users and is active.

    SELECT id, status
    INTO v_admin_user
    FROM public.users
    WHERE id = p_admin_user_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'ADMIN_NOT_FOUND: Administrator user does not exist in public.users.';
    END IF;

    IF v_admin_user.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION
            'ADMIN_INACTIVE: Administrator user account is not active.';
    END IF;

    -- 3. Read target metadata without locking.

    SELECT community_id, user_id, status
    INTO v_target_comm_id, v_target_user_id, v_target_status
    FROM public.community_memberships
    WHERE id = p_membership_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'MEMBERSHIP_NOT_FOUND: Membership record does not exist.';
    END IF;

    IF v_target_status IS DISTINCT FROM 'pending' THEN
        RAISE EXCEPTION
            'MEMBERSHIP_NOT_PENDING: Only pending memberships can be reviewed. Current status is "%".',
            v_target_status;
    END IF;

    -- 4. Prevent self-review.

    IF v_target_user_id = p_admin_user_id THEN
        RAISE EXCEPTION
            'SELF_REVIEW_PROHIBITED: Administrators cannot review their own membership application.';
    END IF;

    -- 5. Lock and verify administrator authority.
    -- Temporarily authorizes only community_admin. super_admin authority
    -- is deferred until global versus community-scoped permissions are finalized.

    SELECT role_id
    INTO v_admin_role
    FROM public.community_memberships
    WHERE user_id = p_admin_user_id
      AND community_id = v_target_comm_id
      AND status = 'active'
    FOR SHARE;

    IF NOT FOUND
       OR v_admin_role IS NULL
       OR v_admin_role IS DISTINCT FROM 'community_admin' THEN
        RAISE EXCEPTION
            'FORBIDDEN: Caller is not an authorized active Community Admin for this community.';
    END IF;

    -- 6. Lock target membership.

    SELECT *
    INTO v_mem
    FROM public.community_memberships
    WHERE id = p_membership_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'MEMBERSHIP_NOT_FOUND: Target membership was deleted or is unavailable.';
    END IF;

    -- 7. Revalidate target identity and state after acquiring the lock.

    IF v_mem.community_id IS DISTINCT FROM v_target_comm_id THEN
        RAISE EXCEPTION
            'MEMBERSHIP_COMMUNITY_CHANGED: Target community changed concurrently.';
    END IF;

    IF v_mem.user_id IS DISTINCT FROM v_target_user_id THEN
        RAISE EXCEPTION
            'MEMBERSHIP_USER_CHANGED: Target user changed concurrently.';
    END IF;

    IF v_mem.status IS DISTINCT FROM 'pending' THEN
        RAISE EXCEPTION
            'MEMBERSHIP_NOT_PENDING: Target membership is no longer pending. Current status is "%".',
            v_mem.status;
    END IF;

    -- 8. Verify target user exists in public.users and is active before applying decision.

    SELECT id, status
    INTO v_target_user
    FROM public.users
    WHERE id = v_mem.user_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'TARGET_USER_NOT_FOUND: Target user does not exist in public.users.';
    END IF;

    IF v_target_user.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION
            'TARGET_USER_INACTIVE: Target user account is not active.';
    END IF;

    -- 9. Apply decision and maintain mutually consistent audit fields.

    IF v_clean_decision = 'approved' THEN

        v_new_status := 'active';

        UPDATE public.community_memberships
        SET status = 'active',
            approved_by = p_admin_user_id,
            approved_at = pg_catalog.now(),
            rejected_by = NULL,
            rejected_at = NULL,
            rejection_reason = NULL,
            updated_at = pg_catalog.now()
        WHERE id = p_membership_id;

    ELSE

        v_new_status := 'rejected';

        UPDATE public.community_memberships
        SET status = 'rejected',
            rejected_by = p_admin_user_id,
            rejected_at = pg_catalog.now(),
            rejection_reason = NULLIF(pg_catalog.btrim(p_reason), ''),
            approved_by = NULL,
            approved_at = NULL,
            updated_at = pg_catalog.now()
        WHERE id = p_membership_id;

    END IF;

    -- 10. Exactly one target row must have been updated.

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;

    IF v_rows_updated <> 1 THEN
        RAISE EXCEPTION
            'UPDATE_FAILED: Expected to update exactly one membership record; updated %.',
            v_rows_updated;
    END IF;

    RETURN pg_catalog.jsonb_build_object(
        'success', TRUE,
        'membership_id', p_membership_id,
        'status', v_new_status,
        'community_id', v_mem.community_id,
        'decision', v_clean_decision
    );
END;
$$;

REVOKE ALL ON FUNCTION public.rpc_admin_review_membership_atomic(
    UUID, UUID, TEXT, TEXT
) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rpc_admin_review_membership_atomic(
    UUID, UUID, TEXT, TEXT
) TO service_role;


-- ============================================================================
-- 8. COMPLETE
-- ============================================================================
-- This transaction contains function definitions and privilege changes only.
-- It does not alter tables, constraints, indexes or existing records.
--
-- Before any execution:
--   * Review the final live function catalog and privileges.
--   * Verify all function bodies and overloads.
--   * Confirm Flask routes call these exact signatures.
--   * Confirm Flask verifies JWT identity and trusted claims.
--   * Test acceptance, decline, duplicate requests and concurrency.
--   * Confirm the frontend no longer relies on localStorage for membership.
--
-- Do not execute until explicitly approved.
-- ============================================================================

COMMIT;


-- ============================================================================
-- PRIVATE STORAGE BUCKET FOR SCANNED FORM IMAGES
-- ============================================================================
INSERT INTO storage.buckets (id, name, public)
VALUES ('intake-scans', 'intake-scans', false)
ON CONFLICT (id) DO NOTHING;
