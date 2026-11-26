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
DROP FUNCTION IF EXISTS public.safe_parse_date(TEXT);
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

DROP FUNCTION IF EXISTS public.safe_parse_numeric(TEXT, INT, INT);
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

DROP FUNCTION IF EXISTS public.safe_parse_integer(TEXT, INT, INT);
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
DROP FUNCTION IF EXISTS public.current_doctor_id();
CREATE OR REPLACE FUNCTION public.current_doctor_id()
RETURNS TEXT STABLE LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
    SELECT d.id FROM public.doctors d WHERE d.auth_id = auth.uid() LIMIT 1;
$$;

REVOKE EXECUTE ON FUNCTION public.current_doctor_id() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.current_doctor_id() TO authenticated, service_role;

-- Authoritative check against auth.users database table
DROP FUNCTION IF EXISTS public.is_email_verified();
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
DROP FUNCTION IF EXISTS public.generate_unique_camp_code();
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
DROP FUNCTION IF EXISTS public.check_camp_empty_before_delete();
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
    camp_id TEXT NOT NULL,
    community_id TEXT NOT NULL,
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
DROP FUNCTION IF EXISTS public.rpc_join_camp_by_code(TEXT);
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
    org_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    camp_id TEXT,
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
    ADD COLUMN IF NOT EXISTS camp_id TEXT;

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