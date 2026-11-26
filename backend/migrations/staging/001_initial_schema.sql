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
RETURNS TEXT STABLE LANGUAGE sql AS $$
    SELECT COALESCE(
        NULLIF(current_setting('app.community_id', true), ''),
        (NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'community_id'),
        (NULLIF(current_setting('request.jwt.claims', true), '')::jsonb ->> 'community_id')
    );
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
    id TEXT PRIMARY KEY,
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
    community_id TEXT REFERENCES public.communities(id) ON DELETE SET NULL,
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
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    date_str DATE,
    expected_records INTEGER NOT NULL DEFAULT 100,
    location TEXT DEFAULT 'Chennai Health Camp',
    created_by TEXT REFERENCES public.doctors(id) ON DELETE SET NULL,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    camp_id TEXT NOT NULL REFERENCES public.camps(id) ON DELETE CASCADE,
    student_id TEXT NOT NULL REFERENCES public.students(id) ON DELETE RESTRICT,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    camp_id TEXT NOT NULL REFERENCES public.camps(id) ON DELETE RESTRICT,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    camp_id TEXT NOT NULL REFERENCES public.camps(id) ON DELETE RESTRICT,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    camp_id TEXT NOT NULL REFERENCES public.camps(id) ON DELETE RESTRICT,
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
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    org_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    org_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    camp_id TEXT NOT NULL REFERENCES public.camps(id) ON DELETE CASCADE,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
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
    org_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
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
    org_id TEXT REFERENCES public.communities(id) ON DELETE CASCADE,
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
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE CASCADE,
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
