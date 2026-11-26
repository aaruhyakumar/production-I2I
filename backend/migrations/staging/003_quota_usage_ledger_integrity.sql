-- =============================================================================
-- F-01 Stage 3.1A: PostgreSQL Quota, Reservation & Usage Ledger Integrity
-- =============================================================================
-- STRICTLY ADDITIVE / NON-DESTRUCTIVE MIGRATION.
-- Does NOT provision org_default, invent plans/quotas, or map communities.
-- Safe historical backfill: all existing records -> 'legacy_unclassified'.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 0. PREFLIGHT ASSERTIONS: Schema compatibility, orphan orgs & duplicates
-- -----------------------------------------------------------------------------
DO $$
DECLARE
    v_missing_tables TEXT[];
    v_missing_cols TEXT[];
    v_orphan_count INTEGER;
    v_dup_ledger INTEGER;
BEGIN
    -- Verify required base tables exist
    SELECT pg_catalog.array_agg(t) INTO v_missing_tables
    FROM pg_catalog.unnest(ARRAY['orgs', 'communities', 'records', 'paediatric_records', 'adult_records', 'usage_ledger']) AS t
    WHERE NOT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = t
    );
    IF v_missing_tables IS NOT NULL THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: Missing required table(s): %', v_missing_tables;
    END IF;

    -- Verify critical columns & types
    SELECT pg_catalog.array_agg(req.tbl || '.' || req.col) INTO v_missing_cols
    FROM (VALUES
        ('orgs', 'id'), ('orgs', 'papers_included'), ('orgs', 'addon_papers'),
        ('orgs', 'papers_used'), ('orgs', 'rollover_papers'), ('orgs', 'ai_paused'), ('orgs', 'daily_cap'),
        ('communities', 'id'),
        ('records', 'id'), ('records', 'camp_id'), ('records', 'community_id'), ('records', 'person_name'),
        ('records', 'status'), ('records', 'structured_record'), ('records', 'uncertain_fields'), ('records', 'consent_given'),
        ('usage_ledger', 'id'), ('usage_ledger', 'org_id'), ('usage_ledger', 'record_id'), ('usage_ledger', 'action'), ('usage_ledger', 'model')
    ) AS req(tbl, col)
    WHERE NOT EXISTS (
        SELECT 1 FROM information_schema.columns c
        WHERE c.table_schema = 'public' AND c.table_name = req.tbl AND c.column_name = req.col
    );
    IF v_missing_cols IS NOT NULL THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: Missing required column(s): %', v_missing_cols;
    END IF;

    -- Abort if historical usage_ledger has orphan org_ids missing from public.orgs
    SELECT COUNT(*) INTO v_orphan_count
    FROM public.usage_ledger ul
    LEFT JOIN public.orgs o ON o.id = ul.org_id
    WHERE o.id IS NULL;

    IF v_orphan_count > 0 THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: % usage_ledger row(s) reference org_id not present in public.orgs.', v_orphan_count;
    END IF;

    -- Detect historical duplicate reserve/settlement rows per record_id (informational guard)
    SELECT COUNT(*) INTO v_dup_ledger
    FROM (
        SELECT record_id, action
        FROM public.usage_ledger
        WHERE record_id IS NOT NULL AND action IN ('reserve', 'release', 'expired_release', 'approve')
        GROUP BY record_id, action
        HAVING COUNT(*) > 1
    ) d;
    IF v_dup_ledger > 0 THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: % duplicate historical usage_ledger (record_id, action) group(s) detected.', v_dup_ledger;
    END IF;
END;
$$;

-- -----------------------------------------------------------------------------
-- 1. ORGS: Add grace_pct (preserves 5% grace default on orgs schema)
-- -----------------------------------------------------------------------------
ALTER TABLE public.orgs
    ADD COLUMN IF NOT EXISTS grace_pct NUMERIC(5,4) NOT NULL DEFAULT 0.05;

-- -----------------------------------------------------------------------------
-- 2. RECORDS: Safe historical billing_classification backfill sequence
--    1) Add nullable column
--    2) Backfill ALL existing records as 'legacy_unclassified'
--    3) Set DEFAULT 'manual_free' for future records
--    4) Set NOT NULL + CHECK constraint
-- -----------------------------------------------------------------------------
ALTER TABLE public.records
    ADD COLUMN IF NOT EXISTS billing_classification TEXT;

UPDATE public.records
SET billing_classification = 'legacy_unclassified'
WHERE billing_classification IS NULL;

ALTER TABLE public.records
    ALTER COLUMN billing_classification SET DEFAULT 'manual_free',
    ALTER COLUMN billing_classification SET NOT NULL;

ALTER TABLE public.records
    DROP CONSTRAINT IF EXISTS records_billing_classification_check;

ALTER TABLE public.records
    ADD CONSTRAINT records_billing_classification_check
    CHECK (billing_classification IN ('manual_free', 'chargeable_ai', 'legacy_unclassified'));

-- -----------------------------------------------------------------------------
-- 3. COMMUNITY_BILLING_ORGS: Explicit community -> billing org mapping
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.community_billing_orgs (
    community_id TEXT PRIMARY KEY REFERENCES public.communities(id) ON DELETE CASCADE,
    org_id TEXT NOT NULL REFERENCES public.orgs(id) ON DELETE RESTRICT,
    assigned_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now()
);

-- -----------------------------------------------------------------------------
-- 4. PAPER_RESERVATIONS: Reservation lifecycle & idempotency
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.paper_reservations (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES public.orgs(id) ON DELETE RESTRICT,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    record_id TEXT REFERENCES public.records(id) ON DELETE RESTRICT,
    request_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'reserved',
            'reconciliation_hold',
            'released',
            'expired_released',
            'approved',
            'reconciled_billed'
        )
    ),
    settlement_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now(),
    settled_at TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_paper_res_org_request
    ON public.paper_reservations (org_id, request_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_paper_res_active_record
    ON public.paper_reservations (record_id)
    WHERE status = 'reserved' AND record_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_paper_res_expiry
    ON public.paper_reservations (status, created_at)
    WHERE status = 'reserved' AND record_id IS NULL;

-- -----------------------------------------------------------------------------
-- 5. EXTRACTION_EXECUTIONS: Recoverable state machine & fingerprint lock
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.extraction_executions (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES public.orgs(id) ON DELETE RESTRICT,
    community_id TEXT NOT NULL REFERENCES public.communities(id) ON DELETE RESTRICT,
    request_id TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    img_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'reserved_pending_dispatch',
            'provider_dispatched',
            'completed_unattached',
            'attached',
            'cancelled_unattached',
            'expired_unattached',
            'failed_definite',
            'outcome_unknown',
            'reconciled_released',
            'reconciled_billed'
        )
    ),
    worker_id TEXT NOT NULL,
    lease_token BIGINT NOT NULL DEFAULT 1,
    lease_expires_at TIMESTAMPTZ NOT NULL,
    dispatched_at TIMESTAMPTZ,
    reservation_id TEXT REFERENCES public.paper_reservations(id) ON DELETE RESTRICT,
    record_id TEXT REFERENCES public.records(id) ON DELETE RESTRICT,
    result_json JSONB,
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_extract_org_request
    ON public.extraction_executions (org_id, request_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_extract_active_fingerprint
    ON public.extraction_executions (org_id, request_fingerprint)
    WHERE status IN (
        'reserved_pending_dispatch',
        'provider_dispatched',
        'outcome_unknown',
        'completed_unattached'
    );

CREATE INDEX IF NOT EXISTS idx_extract_reservation
    ON public.extraction_executions (reservation_id);

-- -----------------------------------------------------------------------------
-- 6. EXTRACTION_PROVIDER_ATTEMPTS: Per-attempt tracking & telemetry guard
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.extraction_provider_attempts (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL REFERENCES public.extraction_executions(id) ON DELETE RESTRICT,
    attempt_no INTEGER NOT NULL CHECK (attempt_no >= 1),
    model TEXT NOT NULL,
    is_fallback BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL CHECK (status IN ('dispatched', 'succeeded', 'rejected_definite', 'uncertain')),
    http_status INTEGER,
    tokens_in INTEGER NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
    tokens_out INTEGER NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
    tokens_think INTEGER NOT NULL DEFAULT 0 CHECK (tokens_think >= 0),
    cost_rs NUMERIC(8,4) NOT NULL DEFAULT 0.0 CHECK (cost_rs >= 0.0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now(),
    completed_at TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_attempt_exec_no
    ON public.extraction_provider_attempts (execution_id, attempt_no);

-- -----------------------------------------------------------------------------
-- 7. RESERVATION_RECONCILIATIONS: Admin reconciliation audit trail
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.reservation_reconciliations (
    id TEXT PRIMARY KEY,
    reservation_id TEXT NOT NULL REFERENCES public.paper_reservations(id) ON DELETE RESTRICT,
    execution_id TEXT NOT NULL REFERENCES public.extraction_executions(id) ON DELETE RESTRICT,
    org_id TEXT NOT NULL REFERENCES public.orgs(id) ON DELETE RESTRICT,
    admin_user_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('refund_release', 'bill_settled_no_record', 'keep_held')),
    reason TEXT NOT NULL,
    evidence_ref TEXT NOT NULL,
    previous_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now()
);

-- -----------------------------------------------------------------------------
-- 8. USAGE_LEDGER: Safe catalog-based FK replacement to orgs(id), NULL model
-- -----------------------------------------------------------------------------
ALTER TABLE public.usage_ledger
    ALTER COLUMN model DROP NOT NULL;

ALTER TABLE public.usage_ledger
    ADD COLUMN IF NOT EXISTS reservation_id TEXT REFERENCES public.paper_reservations(id) ON DELETE RESTRICT,
    ADD COLUMN IF NOT EXISTS request_id TEXT,
    ADD COLUMN IF NOT EXISTS attempt_id TEXT REFERENCES public.extraction_provider_attempts(id) ON DELETE RESTRICT;

DO $$
DECLARE
    v_composite_count INTEGER;
    v_single_count INTEGER;
    v_conname TEXT;
    v_ref_table REGCLASS;
    v_verified_count INTEGER;
BEGIN
    SELECT COUNT(*) INTO v_composite_count
    FROM pg_constraint c
    JOIN pg_attribute a
      ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
    WHERE c.conrelid = 'public.usage_ledger'::regclass
      AND c.contype = 'f'
      AND a.attname = 'org_id'
      AND pg_catalog.array_length(c.conkey, 1) > 1;

    IF v_composite_count > 0 THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: Composite foreign key involving usage_ledger.org_id detected (%).', v_composite_count;
    END IF;

    SELECT COUNT(*) INTO v_single_count
    FROM pg_constraint c
    JOIN pg_attribute a
      ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
    WHERE c.conrelid = 'public.usage_ledger'::regclass
      AND c.contype = 'f'
      AND a.attname = 'org_id'
      AND pg_catalog.array_length(c.conkey, 1) = 1;

    IF v_single_count > 1 THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: Multiple single-column foreign keys on usage_ledger.org_id (%).', v_single_count;
    ELSIF v_single_count = 1 THEN
        SELECT c.conname, c.confrelid
        INTO v_conname, v_ref_table
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.usage_ledger'::regclass
          AND c.contype = 'f'
          AND a.attname = 'org_id'
          AND pg_catalog.array_length(c.conkey, 1) = 1;

        IF v_ref_table <> 'public.communities'::regclass AND v_ref_table <> 'public.orgs'::regclass THEN
            RAISE EXCEPTION 'MIGRATION_003_ABORTED: Unexpected FK target % on usage_ledger.org_id (%).', v_ref_table, v_conname;
        END IF;

        IF v_ref_table = 'public.communities'::regclass THEN
            EXECUTE pg_catalog.format('ALTER TABLE public.usage_ledger DROP CONSTRAINT %I', v_conname);
            ALTER TABLE public.usage_ledger
                ADD CONSTRAINT usage_ledger_org_id_fkey
                FOREIGN KEY (org_id) REFERENCES public.orgs(id) ON DELETE RESTRICT;
        END IF;
    ELSE
        ALTER TABLE public.usage_ledger
            ADD CONSTRAINT usage_ledger_org_id_fkey
            FOREIGN KEY (org_id) REFERENCES public.orgs(id) ON DELETE RESTRICT;
    END IF;

    SELECT COUNT(*) INTO v_verified_count
    FROM pg_constraint c
    JOIN pg_attribute a
      ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
    WHERE c.conrelid = 'public.usage_ledger'::regclass
      AND c.contype = 'f'
      AND a.attname = 'org_id'
      AND pg_catalog.array_length(c.conkey, 1) = 1
      AND c.confrelid = 'public.orgs'::regclass
      AND c.confdeltype = 'r';

    IF v_verified_count <> 1 THEN
        RAISE EXCEPTION 'MIGRATION_003_ABORTED: Post-check failed for usage_ledger.org_id FK to public.orgs(id) ON DELETE RESTRICT.';
    END IF;
END;
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_usage_ledger_reserve_res
    ON public.usage_ledger (reservation_id)
    WHERE action = 'reserve' AND reservation_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_usage_ledger_settlement_res
    ON public.usage_ledger (reservation_id)
    WHERE action IN ('release', 'expired_release', 'approve', 'reconcile_billed') AND reservation_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_usage_ledger_attempt
    ON public.usage_ledger (attempt_id)
    WHERE attempt_id IS NOT NULL;

-- -----------------------------------------------------------------------------
-- 9. RLS & LEAST-PRIVILEGE GRANTS (preserve existing policies; no broad GRANT ALL)
-- -----------------------------------------------------------------------------
ALTER TABLE public.orgs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.community_billing_orgs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.paper_reservations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.extraction_executions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.extraction_provider_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.reservation_reconciliations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.usage_ledger ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE
    public.orgs,
    public.community_billing_orgs,
    public.paper_reservations,
    public.extraction_executions,
    public.extraction_provider_attempts,
    public.reservation_reconciliations,
    public.usage_ledger
FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE ON TABLE
    public.orgs,
    public.community_billing_orgs,
    public.paper_reservations,
    public.extraction_executions,
    public.extraction_provider_attempts,
    public.reservation_reconciliations,
    public.usage_ledger
TO service_role;

GRANT USAGE, SELECT ON SEQUENCE public.usage_ledger_id_seq TO service_role;

DROP POLICY IF EXISTS service_role_all_orgs ON public.orgs;
CREATE POLICY service_role_all_orgs ON public.orgs FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_comm_billing_orgs ON public.community_billing_orgs;
CREATE POLICY service_role_all_comm_billing_orgs ON public.community_billing_orgs FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_paper_reservations ON public.paper_reservations;
CREATE POLICY service_role_all_paper_reservations ON public.paper_reservations FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_extraction_executions ON public.extraction_executions;
CREATE POLICY service_role_all_extraction_executions ON public.extraction_executions FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_extraction_attempts ON public.extraction_provider_attempts;
CREATE POLICY service_role_all_extraction_attempts ON public.extraction_provider_attempts FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_reconciliations ON public.reservation_reconciliations;
CREATE POLICY service_role_all_reconciliations ON public.reservation_reconciliations FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS service_role_all_ledger ON public.usage_ledger;
CREATE POLICY service_role_all_ledger ON public.usage_ledger FOR ALL TO service_role USING (true) WITH CHECK (true);

-- =============================================================================
-- 10. SECURE ATOMIC RPCs (SECURITY DEFINER, SET search_path = '', service_role)
-- Global Lock Order:
--   1. records -> 2. orgs (id ASC) -> 3. paper_reservations (id ASC)
--   -> 4. extraction_executions (id ASC) -> 5. extraction_provider_attempts (id ASC)
--   -> 6. usage_ledger (id ASC) / reservation_reconciliations
-- =============================================================================

-- 10.1 rpc_reserve_paper (authoritative org quota & daily_cap; fail closed)
CREATE OR REPLACE FUNCTION public.rpc_reserve_paper(
    p_community_id TEXT,
    p_org_id TEXT,
    p_request_id TEXT,
    p_request_fingerprint TEXT,
    p_img_hash TEXT,
    p_worker_id TEXT,
    p_record_id TEXT DEFAULT NULL,
    p_lease_seconds INTEGER DEFAULT 60
)
RETURNS TABLE(
    reserved BOOLEAN,
    status_code TEXT,
    papers_left INTEGER,
    reservation_id TEXT,
    execution_id TEXT,
    lease_token BIGINT,
    replay_result_json JSONB
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_mapped_org TEXT;
    v_rec public.records%ROWTYPE;
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_exec public.extraction_executions%ROWTYPE;
    v_eff_limit INTEGER;
    v_today_scans INTEGER;
    v_utc_day_start TIMESTAMPTZ;
    v_new_res_id TEXT;
    v_new_exec_id TEXT;
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_community_id IS NULL OR pg_catalog.btrim(p_community_id) = '' THEN
        RAISE EXCEPTION 'MISSING_TENANT_IDENTITY: community_id is required' USING ERRCODE = 'P0001';
    END IF;
    IF p_request_id IS NULL OR pg_catalog.btrim(p_request_id) = '' THEN
        RAISE EXCEPTION 'REQUEST_ID_REQUIRED' USING ERRCODE = 'P0001';
    END IF;

    SELECT cbo.org_id INTO v_mapped_org
    FROM public.community_billing_orgs cbo
    WHERE cbo.community_id = p_community_id;

    IF v_mapped_org IS NULL OR (p_org_id IS NOT NULL AND v_mapped_org <> p_org_id) THEN
        RAISE EXCEPTION 'BILLING_ORG_UNMAPPED: community % is not mapped to org %', p_community_id, p_org_id USING ERRCODE = 'P0001';
    END IF;

    -- Tier 1: records (if p_record_id is supplied)
    IF p_record_id IS NOT NULL THEN
        SELECT * INTO v_rec FROM public.records WHERE id = p_record_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'RECORD_NOT_FOUND: record % not found', p_record_id USING ERRCODE = 'P0001';
        END IF;
        IF v_rec.community_id <> p_community_id THEN
            RAISE EXCEPTION 'TENANT_MISMATCH: record % does not belong to community %', p_record_id, p_community_id USING ERRCODE = 'P0001';
        END IF;
    END IF;

    -- Tier 2: orgs
    SELECT * INTO v_org FROM public.orgs WHERE id = v_mapped_org FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ORG_NOT_PROVISIONED: billing org % does not exist', v_mapped_org USING ERRCODE = 'P0001';
    END IF;

    -- Fail closed if org quota configuration is missing or invalid
    IF v_org.papers_included IS NULL OR v_org.papers_included < 0
       OR v_org.addon_papers IS NULL OR v_org.addon_papers < 0
       OR v_org.rollover_papers IS NULL OR v_org.rollover_papers < 0
       OR v_org.grace_pct IS NULL OR v_org.grace_pct < 0
       OR v_org.daily_cap IS NULL OR v_org.daily_cap <= 0 THEN
        RAISE EXCEPTION 'INVALID_QUOTA_CONFIG: org % has invalid quota settings', v_mapped_org USING ERRCODE = 'P0001';
    END IF;

    v_eff_limit := v_org.papers_included + v_org.addon_papers + v_org.rollover_papers
                   + pg_catalog.floor(v_org.papers_included * v_org.grace_pct)::INTEGER;

    -- Tier 3 -> Tier 4: lock paper_reservations BEFORE extraction_executions
    SELECT * INTO v_res
    FROM public.paper_reservations
    WHERE org_id = v_mapped_org AND request_id = p_request_id
    FOR UPDATE;

    SELECT * INTO v_exec
    FROM public.extraction_executions
    WHERE org_id = v_mapped_org AND request_id = p_request_id
    FOR UPDATE;

    IF FOUND THEN
        IF v_exec.request_fingerprint <> p_request_fingerprint THEN
            RAISE EXCEPTION 'REQUEST_FINGERPRINT_MISMATCH' USING ERRCODE = 'P0001';
        END IF;
        IF v_exec.record_id IS DISTINCT FROM p_record_id AND v_exec.record_id IS NOT NULL THEN
            RAISE EXCEPTION 'REQUEST_ID_CONFLICT' USING ERRCODE = 'P0001';
        END IF;

        IF v_exec.status = 'completed_unattached' THEN
            IF v_exec.result_json IS NULL THEN
                RETURN QUERY SELECT FALSE, 'EXTRACTION_RESULT_EXPIRED'::TEXT, GREATEST(0, v_eff_limit - v_org.papers_used),
                                    v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
                RETURN;
            END IF;
            RETURN QUERY SELECT TRUE, 'completed_replay'::TEXT, GREATEST(0, v_eff_limit - v_org.papers_used),
                                v_exec.reservation_id, v_exec.id, v_exec.lease_token, v_exec.result_json;
            RETURN;
        ELSIF v_exec.status IN ('reserved_pending_dispatch', 'provider_dispatched') THEN
            IF v_exec.lease_expires_at > v_now THEN
                IF v_exec.status = 'reserved_pending_dispatch' AND v_exec.worker_id = p_worker_id THEN
                    RETURN QUERY SELECT TRUE, 'reservation_replay'::TEXT, GREATEST(0, v_eff_limit - v_org.papers_used),
                                        v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
                ELSE
                    RETURN QUERY SELECT FALSE, 'EXTRACTION_IN_PROGRESS'::TEXT, GREATEST(0, v_eff_limit - v_org.papers_used),
                                        v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
                END IF;
                RETURN;
            ELSIF v_exec.status = 'reserved_pending_dispatch' THEN
                UPDATE public.extraction_executions
                SET worker_id = p_worker_id,
                    lease_token = lease_token + 1,
                    lease_expires_at = v_now + pg_catalog.make_interval(secs => GREATEST(10, p_lease_seconds)),
                    updated_at = v_now
                WHERE id = v_exec.id
                RETURNING * INTO v_exec;
                RETURN QUERY SELECT TRUE, 'resumed_pre_dispatch'::TEXT, GREATEST(0, v_eff_limit - v_org.papers_used),
                                    v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
                RETURN;
            ELSE
                IF v_res.id IS NOT NULL AND v_res.status = 'reserved' THEN
                    UPDATE public.paper_reservations SET status = 'reconciliation_hold' WHERE id = v_res.id;
                END IF;
                UPDATE public.extraction_executions SET status = 'outcome_unknown', updated_at = v_now WHERE id = v_exec.id;
                RETURN QUERY SELECT FALSE, 'EXTRACTION_OUTCOME_UNKNOWN'::TEXT, GREATEST(0, v_eff_limit - v_org.papers_used),
                                    v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
                RETURN;
            END IF;
        ELSIF v_exec.status = 'outcome_unknown' THEN
            RETURN QUERY SELECT FALSE, 'EXTRACTION_OUTCOME_UNKNOWN'::TEXT, 0, v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
            RETURN;
        ELSE
            RETURN QUERY SELECT FALSE, 'REQUEST_ALREADY_SETTLED'::TEXT, 0, v_exec.reservation_id, v_exec.id, v_exec.lease_token, NULL::JSONB;
            RETURN;
        END IF;
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.extraction_executions ee
        WHERE ee.org_id = v_mapped_org
          AND ee.request_fingerprint = p_request_fingerprint
          AND ee.status IN ('reserved_pending_dispatch', 'provider_dispatched', 'outcome_unknown', 'completed_unattached')
    ) THEN
        RETURN QUERY SELECT FALSE, 'DUPLICATE_ACTIVE_OR_UNRESOLVED_EXTRACTION'::TEXT, 0, NULL::TEXT, NULL::TEXT, 0::BIGINT, NULL::JSONB;
        RETURN;
    END IF;

    IF v_org.ai_paused THEN
        RETURN QUERY SELECT FALSE, 'ai_paused'::TEXT, 0, NULL::TEXT, NULL::TEXT, 0::BIGINT, NULL::JSONB;
        RETURN;
    END IF;

    -- Daily quota: count reservations created during current UTC day (never subtract prior-day releases)
    v_utc_day_start := (pg_catalog.date_trunc('day', v_now AT TIME ZONE 'UTC') AT TIME ZONE 'UTC');
    SELECT COUNT(*)
    INTO v_today_scans
    FROM public.paper_reservations pr
    WHERE pr.org_id = v_mapped_org
      AND pr.created_at >= v_utc_day_start;

    IF v_today_scans >= v_org.daily_cap THEN
        RETURN QUERY SELECT FALSE, 'daily_cap_reached'::TEXT, 0, NULL::TEXT, NULL::TEXT, 0::BIGINT, NULL::JSONB;
        RETURN;
    END IF;

    IF v_org.papers_used >= v_eff_limit THEN
        RETURN QUERY SELECT FALSE, 'limit_reached'::TEXT, 0, NULL::TEXT, NULL::TEXT, 0::BIGINT, NULL::JSONB;
        RETURN;
    END IF;

    v_new_res_id := 'res_' || pg_catalog.replace(pg_catalog.gen_random_uuid()::TEXT, '-', '');
    v_new_exec_id := 'exec_' || pg_catalog.replace(pg_catalog.gen_random_uuid()::TEXT, '-', '');

    INSERT INTO public.paper_reservations (
        id, org_id, community_id, record_id, request_id, status, created_at
    ) VALUES (
        v_new_res_id, v_mapped_org, p_community_id, p_record_id, p_request_id, 'reserved', v_now
    );

    INSERT INTO public.extraction_executions (
        id, org_id, community_id, request_id, request_fingerprint, img_hash, status,
        worker_id, lease_token, lease_expires_at, reservation_id, record_id, created_at, updated_at
    ) VALUES (
        v_new_exec_id, v_mapped_org, p_community_id, p_request_id, p_request_fingerprint, p_img_hash,
        'reserved_pending_dispatch', p_worker_id, 1,
        v_now + pg_catalog.make_interval(secs => GREATEST(10, p_lease_seconds)),
        v_new_res_id, p_record_id, v_now, v_now
    );

    UPDATE public.orgs
    SET papers_used = papers_used + 1
    WHERE id = v_mapped_org;

    IF p_record_id IS NOT NULL THEN
        UPDATE public.records
        SET billing_classification = 'chargeable_ai'
        WHERE id = p_record_id;
    END IF;

    INSERT INTO public.usage_ledger (
        org_id, record_id, reservation_id, request_id, action, model,
        tokens_in, tokens_out, tokens_think, seconds, cost_rs, created_at
    ) VALUES (
        v_mapped_org, p_record_id, v_new_res_id, p_request_id, 'reserve', NULL,
        0, 0, 0, 0.0, 0.0, v_now
    );

    RETURN QUERY SELECT TRUE, 'reserved'::TEXT, GREATEST(0, v_eff_limit - (v_org.papers_used + 1)),
                        v_new_res_id, v_new_exec_id, 1::BIGINT, NULL::JSONB;
END;
$$;

-- 10.2 rpc_mark_extraction_dispatched (unexpired lease, reserved_pending_dispatch only, Claude-only, no fallback)
CREATE OR REPLACE FUNCTION public.rpc_mark_extraction_dispatched(
    p_execution_id TEXT,
    p_worker_id TEXT,
    p_lease_token BIGINT,
    p_attempt_id TEXT,
    p_attempt_no INTEGER,
    p_model TEXT,
    p_is_fallback BOOLEAN DEFAULT FALSE,
    p_lease_seconds INTEGER DEFAULT 240
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_exec public.extraction_executions%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_is_fallback IS DISTINCT FROM FALSE THEN
        RAISE EXCEPTION 'FALLBACK_DISALLOWED: fallback provider calls are disabled under quota-protected extraction' USING ERRCODE = 'P0001';
    END IF;
    IF p_model IS NULL OR pg_catalog.btrim(p_model) = '' OR pg_catalog.lower(p_model) NOT LIKE 'claude-%' THEN
        RAISE EXCEPTION 'UNAPPROVED_MODEL: only Anthropic Claude models are permitted (got %)', p_model USING ERRCODE = 'P0001';
    END IF;

    SELECT * INTO v_exec FROM public.extraction_executions WHERE id = p_execution_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_NOT_FOUND' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 2 -> Tier 3 -> Tier 4 -> Tier 5
    PERFORM id FROM public.orgs WHERE id = v_exec.org_id FOR UPDATE;
    SELECT * INTO v_res FROM public.paper_reservations WHERE id = v_exec.reservation_id FOR UPDATE;
    IF NOT FOUND OR v_res.status <> 'reserved' THEN
        RAISE EXCEPTION 'INVALID_RESERVATION_STATE_FOR_DISPATCH' USING ERRCODE = 'P0001';
    END IF;

    SELECT * INTO v_exec
    FROM public.extraction_executions
    WHERE id = p_execution_id
      AND worker_id = p_worker_id
      AND lease_token = p_lease_token
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'STALE_WORKER_FENCED' USING ERRCODE = 'P0001';
    END IF;
    IF v_exec.lease_expires_at <= v_now THEN
        RAISE EXCEPTION 'LEASE_EXPIRED' USING ERRCODE = 'P0001';
    END IF;
    IF v_exec.status <> 'reserved_pending_dispatch' THEN
        RAISE EXCEPTION 'REDISPATCH_DISALLOWED: execution status is %', v_exec.status USING ERRCODE = 'P0001';
    END IF;

    PERFORM id FROM public.extraction_provider_attempts
    WHERE execution_id = v_exec.id
    ORDER BY id ASC
    FOR UPDATE;

    IF EXISTS (SELECT 1 FROM public.extraction_provider_attempts WHERE execution_id = v_exec.id) THEN
        RAISE EXCEPTION 'DUPLICATE_ATTEMPT_DISALLOWED' USING ERRCODE = 'P0001';
    END IF;

    UPDATE public.extraction_executions
    SET status = 'provider_dispatched',
        dispatched_at = v_now,
        lease_expires_at = v_now + pg_catalog.make_interval(secs => GREATEST(30, p_lease_seconds)),
        updated_at = v_now
    WHERE id = v_exec.id;

    INSERT INTO public.extraction_provider_attempts (
        id, execution_id, attempt_no, model, is_fallback, status, created_at
    ) VALUES (
        p_attempt_id, v_exec.id, p_attempt_no, p_model, FALSE, 'dispatched', v_now
    );

    RETURN TRUE;
END;
$$;

-- 10.3 rpc_complete_extraction_execution (Tier 2 -> 3 -> 4 -> 5 -> 6; validates relationships & nonnegative telemetry)
CREATE OR REPLACE FUNCTION public.rpc_complete_extraction_execution(
    p_execution_id TEXT,
    p_worker_id TEXT,
    p_lease_token BIGINT,
    p_attempt_id TEXT,
    p_http_status INTEGER,
    p_tokens_in INTEGER,
    p_tokens_out INTEGER,
    p_tokens_think INTEGER,
    p_seconds NUMERIC,
    p_cost_rs NUMERIC,
    p_notes TEXT,
    p_result_json JSONB
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_exec public.extraction_executions%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_att public.extraction_provider_attempts%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_tokens_in < 0 OR p_tokens_out < 0 OR p_tokens_think < 0 OR p_seconds < 0 OR p_cost_rs < 0 THEN
        RAISE EXCEPTION 'INVALID_NEGATIVE_TELEMETRY' USING ERRCODE = 'P0001';
    END IF;

    SELECT * INTO v_exec FROM public.extraction_executions WHERE id = p_execution_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_NOT_FOUND' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 2: orgs -> Tier 3: paper_reservations -> Tier 4: extraction_executions
    PERFORM id FROM public.orgs WHERE id = v_exec.org_id FOR UPDATE;
    SELECT * INTO v_res FROM public.paper_reservations WHERE id = v_exec.reservation_id FOR UPDATE;
    IF NOT FOUND
       OR v_res.org_id <> v_exec.org_id
       OR v_res.community_id <> v_exec.community_id
       OR v_res.request_id <> v_exec.request_id
       OR v_res.status <> 'reserved' THEN
        RAISE EXCEPTION 'RESERVATION_EXECUTION_MISMATCH' USING ERRCODE = 'P0001';
    END IF;

    SELECT * INTO v_exec FROM public.extraction_executions WHERE id = p_execution_id FOR UPDATE;
    IF v_exec.worker_id <> p_worker_id OR v_exec.lease_token <> p_lease_token THEN
        RAISE EXCEPTION 'STALE_WORKER_FENCED' USING ERRCODE = 'P0001';
    END IF;
    IF v_exec.status = 'completed_unattached' THEN
        SELECT * INTO v_att
        FROM public.extraction_provider_attempts
        WHERE id = p_attempt_id AND execution_id = v_exec.id
        FOR UPDATE;

        IF FOUND AND v_att.status = 'succeeded' THEN
            RETURN TRUE;
        END IF;

        RAISE EXCEPTION 'INVALID_EXECUTION_STATE_FOR_COMPLETE: %', v_exec.status USING ERRCODE = 'P0001';
    END IF;

    IF v_exec.status <> 'provider_dispatched' THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_STATE_FOR_COMPLETE: %', v_exec.status USING ERRCODE = 'P0001';
    END IF;

    -- Tier 5: extraction_provider_attempts
    SELECT * INTO v_att FROM public.extraction_provider_attempts
    WHERE id = p_attempt_id AND execution_id = v_exec.id FOR UPDATE;
    IF NOT FOUND OR v_att.status <> 'dispatched' THEN
        RAISE EXCEPTION 'INVALID_ATTEMPT_STATE_FOR_COMPLETE' USING ERRCODE = 'P0001';
    END IF;

    UPDATE public.extraction_provider_attempts
    SET status = 'succeeded',
        http_status = p_http_status,
        tokens_in = p_tokens_in,
        tokens_out = p_tokens_out,
        tokens_think = p_tokens_think,
        cost_rs = p_cost_rs,
        completed_at = v_now
    WHERE id = v_att.id;

    UPDATE public.extraction_executions
    SET status = CASE WHEN v_exec.record_id IS NULL THEN 'completed_unattached' ELSE 'attached' END,
        result_json = CASE WHEN v_exec.record_id IS NULL THEN p_result_json ELSE NULL END,
        updated_at = v_now
    WHERE id = v_exec.id;

    -- Tier 6: usage_ledger
    INSERT INTO public.usage_ledger (
        org_id, record_id, reservation_id, request_id, attempt_id, action,
        provider, model, tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
    ) VALUES (
        v_exec.org_id, v_exec.record_id, v_exec.reservation_id, v_exec.request_id, v_att.id,
        'extract_call', 'anthropic', v_att.model,
        p_tokens_in, p_tokens_out, p_tokens_think, p_seconds, p_cost_rs, p_notes, v_now
    );

    RETURN TRUE;
END;
$$;

-- 10.4 rpc_fail_or_mark_unknown_extraction (outcome_unknown requires dispatched evidence)
CREATE OR REPLACE FUNCTION public.rpc_fail_or_mark_unknown_extraction(
    p_execution_id TEXT,
    p_worker_id TEXT,
    p_lease_token BIGINT,
    p_outcome TEXT,
    p_error_code TEXT,
    p_attempt_id TEXT DEFAULT NULL,
    p_http_status INTEGER DEFAULT NULL,
    p_reason TEXT DEFAULT 'extraction_failed'
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_exec public.extraction_executions%ROWTYPE;
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_att public.extraction_provider_attempts%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_outcome NOT IN ('failed_definite', 'definite_failure', 'outcome_unknown') THEN
        RAISE EXCEPTION 'INVALID_OUTCOME' USING ERRCODE = 'P0001';
    END IF;

    SELECT * INTO v_exec FROM public.extraction_executions WHERE id = p_execution_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_NOT_FOUND' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 2: orgs
    SELECT * INTO v_org FROM public.orgs WHERE id = v_exec.org_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ORG_NOT_PROVISIONED' USING ERRCODE = 'P0001'; END IF;

    -- Tier 3: paper_reservations
    SELECT * INTO v_res FROM public.paper_reservations WHERE id = v_exec.reservation_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'RESERVATION_NOT_FOUND' USING ERRCODE = 'P0001'; END IF;

    -- Tier 4: extraction_executions
    SELECT * INTO v_exec FROM public.extraction_executions
    WHERE id = p_execution_id AND worker_id = p_worker_id AND lease_token = p_lease_token FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'STALE_WORKER_FENCED' USING ERRCODE = 'P0001';
    END IF;
    IF v_exec.status NOT IN ('reserved_pending_dispatch', 'provider_dispatched') THEN
        RAISE EXCEPTION 'INVALID_EXECUTION_STATE: %', v_exec.status USING ERRCODE = 'P0001';
    END IF;

    -- Normalize the test/API alias to the internal outcome name
    IF p_outcome = 'definite_failure' THEN
        p_outcome := 'failed_definite';
    END IF;

    -- Do not permit outcome_unknown without evidence of provider dispatch
    IF p_outcome = 'outcome_unknown' AND v_exec.status <> 'provider_dispatched' THEN
        RAISE EXCEPTION 'OUTCOME_UNKNOWN_REQUIRES_DISPATCHED_STATE' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 5: extraction_provider_attempts
    IF p_attempt_id IS NOT NULL THEN
        SELECT * INTO v_att FROM public.extraction_provider_attempts
        WHERE id = p_attempt_id AND execution_id = v_exec.id FOR UPDATE;
        IF NOT FOUND OR v_att.status <> 'dispatched' THEN
            RAISE EXCEPTION 'INVALID_ATTEMPT_STATE' USING ERRCODE = 'P0001';
        END IF;
        UPDATE public.extraction_provider_attempts
        SET status = CASE WHEN p_outcome = 'failed_definite' THEN 'rejected_definite' ELSE 'uncertain' END,
            http_status = p_http_status,
            completed_at = v_now
        WHERE id = v_att.id;
    ELSIF p_outcome = 'outcome_unknown' THEN
        IF NOT EXISTS (
            SELECT 1 FROM public.extraction_provider_attempts
            WHERE execution_id = v_exec.id AND status = 'dispatched'
        ) THEN
            RAISE EXCEPTION 'OUTCOME_UNKNOWN_REQUIRES_DISPATCHED_ATTEMPT' USING ERRCODE = 'P0001';
        END IF;
        UPDATE public.extraction_provider_attempts
        SET status = 'uncertain', http_status = p_http_status, completed_at = v_now
        WHERE execution_id = v_exec.id AND status = 'dispatched';
    END IF;

    IF p_outcome = 'failed_definite' THEN
        IF v_res.status = 'reserved' THEN
            IF v_org.papers_used <= 0 THEN
                RAISE EXCEPTION 'QUOTA_ACCOUNTING_INVARIANT_VIOLATION' USING ERRCODE = 'P0001';
            END IF;
            UPDATE public.paper_reservations
            SET status = 'released', settlement_reason = p_reason, settled_at = v_now
            WHERE id = v_res.id;

            UPDATE public.orgs SET papers_used = papers_used - 1 WHERE id = v_org.id;

            INSERT INTO public.usage_ledger (
                org_id, record_id, reservation_id, request_id, action, model,
                tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
            ) VALUES (
                v_org.id, v_res.record_id, v_res.id, v_exec.request_id, 'release', NULL,
                0, 0, 0, 0.0, 0.0, COALESCE(p_reason, '') || ':' || COALESCE(p_error_code, ''), v_now
            );
        END IF;
        UPDATE public.extraction_executions
        SET status = 'failed_definite', error_code = p_error_code, result_json = NULL, updated_at = v_now
        WHERE id = v_exec.id;
        RETURN 'released';
    ELSE
        IF v_res.status = 'reserved' THEN
            UPDATE public.paper_reservations SET status = 'reconciliation_hold' WHERE id = v_res.id;
        END IF;
        UPDATE public.extraction_executions
        SET status = 'outcome_unknown', error_code = p_error_code, updated_at = v_now
        WHERE id = v_exec.id;
        RETURN 'reconciliation_hold';
    END IF;
END;
$$;

-- 10.5 rpc_create_record_and_attach_reservation
CREATE OR REPLACE FUNCTION public.rpc_create_record_and_attach_reservation(
    p_record_json JSONB,
    p_detail_json JSONB,
    p_is_paediatric BOOLEAN,
    p_community_id TEXT,
    p_org_id TEXT DEFAULT NULL,
    p_execution_id TEXT DEFAULT NULL,
    p_reservation_id TEXT DEFAULT NULL,
    p_request_id TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_rec_id TEXT := NULLIF(pg_catalog.btrim(p_record_json->>'id'), '');
    v_camp_id TEXT := NULLIF(pg_catalog.btrim(COALESCE(p_record_json->>'camp_id', p_detail_json->>'camp_id')), '');
    v_person_name TEXT := NULLIF(pg_catalog.btrim(COALESCE(p_record_json->>'person_name', p_detail_json->>'person_name')), '');
    v_existing_rec public.records%ROWTYPE;
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_exec public.extraction_executions%ROWTYPE;
    v_mapped_org TEXT;
    v_now TIMESTAMPTZ := pg_catalog.now();
    v_is_ai BOOLEAN := (p_reservation_id IS NOT NULL);
    v_rec_defaults JSONB;
    v_rec_overrides JSONB;
    v_rec_merged JSONB;
    v_det_defaults JSONB;
    v_det_overrides JSONB;
    v_det_merged JSONB;
BEGIN
    IF v_rec_id IS NULL THEN RAISE EXCEPTION 'RECORD_ID_REQUIRED' USING ERRCODE = 'P0001'; END IF;
    IF p_community_id IS NULL OR pg_catalog.btrim(p_community_id) = '' THEN RAISE EXCEPTION 'COMMUNITY_ID_REQUIRED' USING ERRCODE = 'P0001'; END IF;
    IF v_camp_id IS NULL THEN RAISE EXCEPTION 'CAMP_ID_REQUIRED' USING ERRCODE = 'P0001'; END IF;
    IF v_person_name IS NULL THEN RAISE EXCEPTION 'PERSON_NAME_REQUIRED' USING ERRCODE = 'P0001'; END IF;

    -- Tier 1: records (locks if idempotent retry)
    SELECT * INTO v_existing_rec FROM public.records WHERE id = v_rec_id FOR UPDATE;
    IF FOUND THEN
        IF v_existing_rec.community_id <> p_community_id THEN
            RAISE EXCEPTION 'TENANT_MISMATCH' USING ERRCODE = 'P0001';
        END IF;
        IF v_is_ai THEN
            SELECT * INTO v_res FROM public.paper_reservations WHERE id = p_reservation_id;
            IF FOUND AND v_res.record_id = v_rec_id AND v_res.community_id = p_community_id THEN
                RETURN pg_catalog.to_jsonb(v_existing_rec);
            END IF;
            RAISE EXCEPTION 'RECORD_ALREADY_EXISTS_CONFLICT' USING ERRCODE = 'P0001';
        END IF;
        RETURN pg_catalog.to_jsonb(v_existing_rec);
    END IF;

    IF v_is_ai THEN
        SELECT cbo.org_id INTO v_mapped_org FROM public.community_billing_orgs cbo WHERE cbo.community_id = p_community_id;
        IF v_mapped_org IS NULL OR (p_org_id IS NOT NULL AND v_mapped_org <> p_org_id) THEN
            RAISE EXCEPTION 'BILLING_ORG_UNMAPPED' USING ERRCODE = 'P0001';
        END IF;

        -- Tier 2: orgs
        SELECT * INTO v_org FROM public.orgs WHERE id = v_mapped_org FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'ORG_NOT_PROVISIONED' USING ERRCODE = 'P0001'; END IF;

        -- Tier 3: paper_reservations
        SELECT * INTO v_res FROM public.paper_reservations
        WHERE id = p_reservation_id AND org_id = v_mapped_org AND community_id = p_community_id AND request_id = p_request_id
        FOR UPDATE;
        IF NOT FOUND OR v_res.status <> 'reserved' OR v_res.record_id IS NOT NULL THEN
            RAISE EXCEPTION 'RESERVATION_INVALID_FOR_ATTACH' USING ERRCODE = 'P0001';
        END IF;

        -- Tier 4: extraction_executions
        SELECT * INTO v_exec FROM public.extraction_executions
        WHERE id = p_execution_id AND reservation_id = p_reservation_id
          AND org_id = v_mapped_org AND community_id = p_community_id AND request_id = p_request_id
        FOR UPDATE;
        IF NOT FOUND OR v_exec.status <> 'completed_unattached' OR v_exec.record_id IS NOT NULL THEN
            RAISE EXCEPTION 'EXECUTION_INVALID_FOR_ATTACH' USING ERRCODE = 'P0001';
        END IF;
    END IF;

    v_rec_defaults := pg_catalog.jsonb_build_object(
        'missing_fields', '[]'::jsonb,
        'uncertain_fields', '[]'::jsonb,
        'structured_record', '{}'::jsonb,
        'paediatric_alerts', '[]'::jsonb,
        'edit_history', '[]'::jsonb,
        'version', 1,
        'confidence_scores', '{}'::jsonb,
        'consent_given', FALSE,
        'original_ai_extraction', '{}'::jsonb,
        'quality_warning_bypassed', FALSE,
        'quality_bypassed', FALSE,
        'form_family', CASE WHEN p_is_paediatric THEN 'paediatric' ELSE 'adult' END
    );
    v_rec_overrides := pg_catalog.jsonb_build_object(
        'id', v_rec_id,
        'camp_id', v_camp_id,
        'community_id', p_community_id,
        'person_name', v_person_name,
        'status', 'needs_review',
        'target_group', CASE WHEN p_is_paediatric THEN 'paediatric' ELSE 'adult' END,
        'is_paediatric', p_is_paediatric,
        'billing_classification', CASE WHEN v_is_ai THEN 'chargeable_ai' ELSE 'manual_free' END,
        'approved_by', NULL,
        'approved_at', NULL,
        'created_at', v_now,
        'updated_at', v_now
    );
    v_rec_merged := v_rec_defaults || pg_catalog.jsonb_strip_nulls(COALESCE(p_record_json, '{}'::jsonb)) || v_rec_overrides;

    INSERT INTO public.records
    SELECT (pg_catalog.jsonb_populate_record(NULL::public.records, v_rec_merged)).*;

    IF p_is_paediatric THEN
        v_det_defaults := pg_catalog.jsonb_build_object(
            'screening_type', 'School',
            'systemic_findings', '{}'::jsonb,
            'paediatric_alerts', '[]'::jsonb,
            'consent_given', FALSE,
            'missing_fields', '[]'::jsonb,
            'uncertain_fields', '[]'::jsonb,
            'structured_record', '{}'::jsonb,
            'edit_history', '[]'::jsonb,
            'version', 1,
            'confidence_scores', '{}'::jsonb,
            'original_ai_extraction', '{}'::jsonb,
            'quality_warning_bypassed', FALSE,
            'quality_bypassed', FALSE,
            'form_family', 'paediatric'
        );
        v_det_overrides := pg_catalog.jsonb_build_object(
            'id', v_rec_id,
            'camp_id', v_camp_id,
            'community_id', p_community_id,
            'person_name', v_person_name,
            'status', 'needs_review',
            'approved_by', NULL,
            'approved_at', NULL,
            'created_at', v_now,
            'updated_at', v_now
        );
        v_det_merged := v_det_defaults || pg_catalog.jsonb_strip_nulls(COALESCE(p_detail_json, '{}'::jsonb)) || v_det_overrides;

        INSERT INTO public.paediatric_records
        SELECT (pg_catalog.jsonb_populate_record(NULL::public.paediatric_records, v_det_merged)).*;
    ELSE
        v_det_defaults := pg_catalog.jsonb_build_object(
            'medical_history', '{}'::jsonb,
            'family_history', '{}'::jsonb,
            'consent_given', FALSE,
            'missing_fields', '[]'::jsonb,
            'uncertain_fields', '[]'::jsonb,
            'structured_record', '{}'::jsonb,
            'edit_history', '[]'::jsonb,
            'version', 1,
            'confidence_scores', '{}'::jsonb,
            'original_ai_extraction', '{}'::jsonb,
            'quality_warning_bypassed', FALSE,
            'quality_bypassed', FALSE,
            'form_family', 'adult'
        );
        v_det_overrides := pg_catalog.jsonb_build_object(
            'id', v_rec_id,
            'camp_id', v_camp_id,
            'community_id', p_community_id,
            'person_name', v_person_name,
            'status', 'needs_review',
            'approved_by', NULL,
            'approved_at', NULL,
            'created_at', v_now,
            'updated_at', v_now
        );
        v_det_merged := v_det_defaults || pg_catalog.jsonb_strip_nulls(COALESCE(p_detail_json, '{}'::jsonb)) || v_det_overrides;

        INSERT INTO public.adult_records
        SELECT (pg_catalog.jsonb_populate_record(NULL::public.adult_records, v_det_merged)).*;
    END IF;

    IF v_is_ai THEN
        UPDATE public.paper_reservations SET record_id = v_rec_id WHERE id = v_res.id;
        UPDATE public.extraction_executions
        SET status = 'attached', record_id = v_rec_id, result_json = NULL, updated_at = v_now
        WHERE id = v_exec.id;

        PERFORM id FROM public.usage_ledger WHERE reservation_id = v_res.id ORDER BY id ASC FOR UPDATE;
        UPDATE public.usage_ledger SET record_id = v_rec_id WHERE reservation_id = v_res.id;
    END IF;

    SELECT * INTO v_existing_rec FROM public.records WHERE id = v_rec_id;
    RETURN pg_catalog.to_jsonb(v_existing_rec);
END;
$$;

-- 10.6 rpc_release_expired_reservations (strict Tier 2 -> Tier 3 -> Tier 4 -> Tier 6 batch)
CREATE OR REPLACE FUNCTION public.rpc_release_expired_reservations(
    p_expiry_days INTEGER DEFAULT 7
)
RETURNS TABLE(released_count INTEGER, lock_busy BOOLEAN)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_cutoff TIMESTAMPTZ := pg_catalog.now() - pg_catalog.make_interval(days => GREATEST(1, p_expiry_days));
    v_now TIMESTAMPTZ := pg_catalog.now();
    v_org_ids TEXT[];
    v_res_ids TEXT[];
    v_locked_res_ids TEXT[];
    v_res RECORD;
    v_org public.orgs%ROWTYPE;
    v_count INTEGER := 0;
BEGIN
    IF NOT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtext('rpc_release_expired_reservations')) THEN
        RETURN QUERY SELECT 0, TRUE;
        RETURN;
    END IF;

    SELECT pg_catalog.array_agg(DISTINCT pr.org_id ORDER BY pr.org_id),
           pg_catalog.array_agg(pr.id ORDER BY pr.id)
    INTO v_org_ids, v_res_ids
    FROM public.paper_reservations pr
    JOIN public.extraction_executions ee ON ee.reservation_id = pr.id
    WHERE pr.status = 'reserved'
      AND pr.record_id IS NULL
      AND pr.created_at <= v_cutoff
      AND pr.org_id = ee.org_id
      AND pr.community_id = ee.community_id
      AND ee.status = 'completed_unattached'
      AND ee.record_id IS NULL;

    IF v_res_ids IS NULL OR pg_catalog.array_length(v_res_ids, 1) IS NULL THEN
        RETURN QUERY SELECT 0, FALSE;
        RETURN;
    END IF;

    -- Tier 2: orgs
    PERFORM id FROM public.orgs WHERE id = ANY(v_org_ids) ORDER BY id ASC FOR UPDATE;

    -- Tier 3: paper_reservations
    SELECT pg_catalog.array_agg(id ORDER BY id)
    INTO v_locked_res_ids
    FROM (
        SELECT pr.id
        FROM public.paper_reservations pr
        WHERE pr.id = ANY(v_res_ids)
          AND pr.status = 'reserved'
          AND pr.record_id IS NULL
        ORDER BY pr.id ASC
        FOR UPDATE SKIP LOCKED
    ) locked_pr;

    IF v_locked_res_ids IS NULL OR pg_catalog.array_length(v_locked_res_ids, 1) IS NULL THEN
        RETURN QUERY SELECT 0, FALSE;
        RETURN;
    END IF;

    -- Tier 4: extraction_executions
    PERFORM id
    FROM public.extraction_executions
    WHERE reservation_id = ANY(v_locked_res_ids)
      AND status = 'completed_unattached'
      AND record_id IS NULL
    ORDER BY id ASC
    FOR UPDATE;

    FOR v_res IN
        SELECT pr.id AS res_id, pr.org_id, pr.request_id, ee.id AS exec_id
        FROM public.paper_reservations pr
        JOIN public.extraction_executions ee ON ee.reservation_id = pr.id
        WHERE pr.id = ANY(v_locked_res_ids)
          AND pr.status = 'reserved'
          AND pr.record_id IS NULL
          AND ee.status = 'completed_unattached'
          AND ee.record_id IS NULL
        ORDER BY pr.id ASC
    LOOP
        SELECT * INTO v_org FROM public.orgs WHERE id = v_res.org_id;
        IF v_org.papers_used <= 0 THEN
            RAISE EXCEPTION 'QUOTA_ACCOUNTING_INVARIANT_VIOLATION: org % has papers_used=%', v_org.id, v_org.papers_used USING ERRCODE = 'P0001';
        END IF;

        UPDATE public.paper_reservations
        SET status = 'expired_released', settlement_reason = 'expired_7d_unattached', settled_at = v_now
        WHERE id = v_res.res_id;

        UPDATE public.orgs SET papers_used = papers_used - 1 WHERE id = v_res.org_id;

        UPDATE public.extraction_executions
        SET status = 'expired_unattached', result_json = NULL, updated_at = v_now
        WHERE id = v_res.exec_id;

        INSERT INTO public.usage_ledger (
            org_id, record_id, reservation_id, request_id, action, model,
            tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
        ) VALUES (
            v_res.org_id, NULL, v_res.res_id, v_res.request_id, 'expired_release', NULL,
            0, 0, 0, 0.0, 0.0, 'Auto-released unattached reservation after expiry window', v_now
        );

        v_count := v_count + 1;
    END LOOP;

    RETURN QUERY SELECT v_count, FALSE;
END;
$$;

-- 10.7 rpc_cancel_unattached_extraction
CREATE OR REPLACE FUNCTION public.rpc_cancel_unattached_extraction(
    p_execution_id TEXT,
    p_reservation_id TEXT,
    p_community_id TEXT,
    p_org_id TEXT
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_mapped_org TEXT;
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_exec public.extraction_executions%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
    v_eff_limit INTEGER;
BEGIN
    SELECT cbo.org_id INTO v_mapped_org FROM public.community_billing_orgs cbo WHERE cbo.community_id = p_community_id;
    IF v_mapped_org IS NULL OR (p_org_id IS NOT NULL AND v_mapped_org <> p_org_id) THEN
        RAISE EXCEPTION 'BILLING_ORG_UNMAPPED' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 2: orgs
    SELECT * INTO v_org FROM public.orgs WHERE id = v_mapped_org FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ORG_NOT_PROVISIONED' USING ERRCODE = 'P0001'; END IF;
    IF v_org.grace_pct IS NULL OR v_org.grace_pct < 0 THEN RAISE EXCEPTION 'INVALID_QUOTA_CONFIG' USING ERRCODE = 'P0001'; END IF;

    -- Tier 3: paper_reservations
    SELECT * INTO v_res FROM public.paper_reservations
    WHERE id = p_reservation_id AND org_id = v_mapped_org AND community_id = p_community_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'RESERVATION_NOT_FOUND' USING ERRCODE = 'P0001'; END IF;
    IF v_res.record_id IS NOT NULL OR v_res.status <> 'reserved' THEN
        RAISE EXCEPTION 'RECORD_ALREADY_ATTACHED' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 4: extraction_executions
    SELECT * INTO v_exec FROM public.extraction_executions
    WHERE id = p_execution_id AND reservation_id = p_reservation_id AND org_id = v_mapped_org AND community_id = p_community_id FOR UPDATE;
    IF NOT FOUND OR v_exec.status <> 'completed_unattached' OR v_exec.record_id IS NOT NULL THEN
        RAISE EXCEPTION 'RECORD_ALREADY_ATTACHED' USING ERRCODE = 'P0001';
    END IF;

    IF v_org.papers_used <= 0 THEN
        RAISE EXCEPTION 'QUOTA_ACCOUNTING_INVARIANT_VIOLATION' USING ERRCODE = 'P0001';
    END IF;

    UPDATE public.paper_reservations
    SET status = 'released', settlement_reason = 'user_cancelled_unattached', settled_at = v_now
    WHERE id = v_res.id;

    UPDATE public.orgs SET papers_used = papers_used - 1 WHERE id = v_org.id RETURNING * INTO v_org;

    UPDATE public.extraction_executions
    SET status = 'cancelled_unattached', result_json = NULL, updated_at = v_now
    WHERE id = v_exec.id;

    INSERT INTO public.usage_ledger (
        org_id, record_id, reservation_id, request_id, action, model,
        tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
    ) VALUES (
        v_org.id, NULL, v_res.id, v_exec.request_id, 'release', NULL,
        0, 0, 0, 0.0, 0.0, 'user_cancelled_unattached', v_now
    );

    v_eff_limit := v_org.papers_included + v_org.addon_papers + v_org.rollover_papers
                   + pg_catalog.floor(v_org.papers_included * v_org.grace_pct)::INTEGER;
    RETURN GREATEST(0, v_eff_limit - v_org.papers_used);
END;
$$;

-- 10.8 rpc_release_paper (locks execution before releasing; rejects dispatched/uncertain)
CREATE OR REPLACE FUNCTION public.rpc_release_paper(
    p_community_id TEXT,
    p_org_id TEXT,
    p_record_id TEXT DEFAULT NULL,
    p_reservation_id TEXT DEFAULT NULL,
    p_reason TEXT DEFAULT 'manual_release'
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_mapped_org TEXT;
    v_rec public.records%ROWTYPE;
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_exec public.extraction_executions%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
    v_eff_limit INTEGER;
BEGIN
    SELECT cbo.org_id INTO v_mapped_org FROM public.community_billing_orgs cbo WHERE cbo.community_id = p_community_id;
    IF v_mapped_org IS NULL OR (p_org_id IS NOT NULL AND v_mapped_org <> p_org_id) THEN
        RAISE EXCEPTION 'BILLING_ORG_UNMAPPED' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 1: records
    IF p_record_id IS NOT NULL THEN
        SELECT * INTO v_rec FROM public.records WHERE id = p_record_id FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'RECORD_NOT_FOUND' USING ERRCODE = 'P0001'; END IF;
        IF v_rec.community_id <> p_community_id THEN RAISE EXCEPTION 'TENANT_MISMATCH' USING ERRCODE = 'P0001'; END IF;
        IF v_rec.status IN ('reviewed', 'approved') THEN RAISE EXCEPTION 'ALREADY_BILLED' USING ERRCODE = 'P0001'; END IF;
    END IF;

    -- Tier 2: orgs
    SELECT * INTO v_org FROM public.orgs WHERE id = v_mapped_org FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ORG_NOT_PROVISIONED' USING ERRCODE = 'P0001'; END IF;
    IF v_org.grace_pct IS NULL OR v_org.grace_pct < 0 THEN RAISE EXCEPTION 'INVALID_QUOTA_CONFIG' USING ERRCODE = 'P0001'; END IF;

    v_eff_limit := v_org.papers_included + v_org.addon_papers + v_org.rollover_papers
                   + pg_catalog.floor(v_org.papers_included * v_org.grace_pct)::INTEGER;

    -- Tier 3: paper_reservations (if p_record_id supplied, reservation MUST match it)
    SELECT * INTO v_res FROM public.paper_reservations
    WHERE org_id = v_mapped_org
      AND community_id = p_community_id
      AND status IN ('reserved', 'reconciliation_hold')
      AND (
          (p_reservation_id IS NOT NULL AND id = p_reservation_id AND (p_record_id IS NULL OR record_id = p_record_id))
          OR (p_reservation_id IS NULL AND p_record_id IS NOT NULL AND record_id = p_record_id)
      )
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN GREATEST(0, v_eff_limit - v_org.papers_used);
    END IF;

    IF v_res.status = 'reconciliation_hold' THEN
        RETURN 0;
    END IF;

    -- Tier 4: lock linked execution before releasing; reject if dispatched or outcome_unknown
    SELECT * INTO v_exec FROM public.extraction_executions
    WHERE reservation_id = v_res.id FOR UPDATE;
    IF FOUND AND v_exec.status IN ('provider_dispatched', 'outcome_unknown', 'reconciled_billed') THEN
        RETURN 0;
    END IF;

    IF v_org.papers_used <= 0 THEN
        RAISE EXCEPTION 'QUOTA_ACCOUNTING_INVARIANT_VIOLATION' USING ERRCODE = 'P0001';
    END IF;

    UPDATE public.paper_reservations
    SET status = 'released', settlement_reason = p_reason, settled_at = v_now
    WHERE id = v_res.id;

    UPDATE public.orgs SET papers_used = papers_used - 1 WHERE id = v_org.id RETURNING * INTO v_org;

    IF v_exec.id IS NOT NULL AND v_exec.status IN ('reserved_pending_dispatch', 'completed_unattached') THEN
        UPDATE public.extraction_executions
        SET status = CASE WHEN v_exec.status = 'completed_unattached' THEN 'cancelled_unattached' ELSE 'failed_definite' END,
            result_json = NULL,
            updated_at = v_now
        WHERE id = v_exec.id;
    END IF;

    INSERT INTO public.usage_ledger (
        org_id, record_id, reservation_id, request_id, action, model,
        tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
    ) VALUES (
        v_org.id, v_res.record_id, v_res.id, v_res.request_id, 'release', NULL,
        0, 0, 0, 0.0, 0.0, p_reason, v_now
    );

    RETURN GREATEST(0, v_eff_limit - v_org.papers_used);
END;
$$;

-- 10.9 rpc_approve_record_and_settle (authoritative org daily_cap; blocks reconciliation_hold)
CREATE OR REPLACE FUNCTION public.rpc_approve_record_and_settle(
    p_record_id TEXT,
    p_approved_by TEXT,
    p_community_id TEXT,
    p_org_id TEXT DEFAULT NULL
)
RETURNS TABLE(ok BOOLEAN, record_json JSONB, error_code TEXT)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_rec public.records%ROWTYPE;
    v_mapped_org TEXT;
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
    v_cs_val TEXT;
    v_eff_limit INTEGER;
    v_today_scans INTEGER;
    v_utc_day_start TIMESTAMPTZ;
    v_new_res_id TEXT;
BEGIN
    -- Tier 1: records
    SELECT * INTO v_rec FROM public.records WHERE id = p_record_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN QUERY SELECT FALSE, NULL::JSONB, 'Record not found'::TEXT;
        RETURN;
    END IF;
    IF v_rec.community_id <> p_community_id THEN
        RETURN QUERY SELECT FALSE, NULL::JSONB, 'TENANT_MISMATCH'::TEXT;
        RETURN;
    END IF;

    v_cs_val := COALESCE(
        v_rec.structured_record->'personal_information'->'consent_screening'->>'value',
        v_rec.structured_record->'personal_information'->>'consent_screening'
    );
    IF v_rec.consent_given IS FALSE
       OR (v_cs_val IS NOT NULL AND pg_catalog.lower(pg_catalog.btrim(v_cs_val)) IN ('no', 'false', 'denied', 'withheld', '0')) THEN
        RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'consent_withheld'::TEXT;
        RETURN;
    END IF;

    IF v_rec.uncertain_fields IS NOT NULL AND pg_catalog.jsonb_array_length(v_rec.uncertain_fields) > 0 THEN
        RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'flags_unresolved'::TEXT;
        RETURN;
    END IF;

    IF v_rec.status = 'approved' THEN
        RETURN QUERY SELECT TRUE, pg_catalog.to_jsonb(v_rec), NULL::TEXT;
        RETURN;
    END IF;

    IF v_rec.billing_classification IN ('manual_free', 'legacy_unclassified') THEN
        UPDATE public.records
        SET status = 'approved', approved_by = p_approved_by, approved_at = v_now,
            locked_by = NULL, locked_at = NULL, updated_at = v_now
        WHERE id = v_rec.id RETURNING * INTO v_rec;
        RETURN QUERY SELECT TRUE, pg_catalog.to_jsonb(v_rec), NULL::TEXT;
        RETURN;
    END IF;

    SELECT cbo.org_id INTO v_mapped_org FROM public.community_billing_orgs cbo WHERE cbo.community_id = p_community_id;
    IF v_mapped_org IS NULL OR (p_org_id IS NOT NULL AND v_mapped_org <> p_org_id) THEN
        RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'BILLING_ORG_UNMAPPED'::TEXT;
        RETURN;
    END IF;

    -- Tier 2: orgs
    SELECT * INTO v_org FROM public.orgs WHERE id = v_mapped_org FOR UPDATE;
    IF NOT FOUND THEN
        RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'ORG_NOT_PROVISIONED'::TEXT;
        RETURN;
    END IF;

    -- Tier 3: paper_reservations
    SELECT * INTO v_res FROM public.paper_reservations
    WHERE record_id = v_rec.id AND org_id = v_mapped_org
      AND status IN ('reserved', 'reconciliation_hold', 'approved', 'reconciled_billed')
    ORDER BY created_at DESC LIMIT 1
    FOR UPDATE;

    IF FOUND AND v_res.status = 'reconciliation_hold' THEN
        RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'RECONCILIATION_HOLD_ACTIVE'::TEXT;
        RETURN;
    ELSIF FOUND AND v_res.status IN ('approved', 'reconciled_billed') THEN
        UPDATE public.records
        SET status = 'approved', approved_by = p_approved_by, approved_at = v_now,
            locked_by = NULL, locked_at = NULL, updated_at = v_now
        WHERE id = v_rec.id RETURNING * INTO v_rec;
        RETURN QUERY SELECT TRUE, pg_catalog.to_jsonb(v_rec), NULL::TEXT;
        RETURN;
    ELSIF FOUND AND v_res.status = 'reserved' THEN
        UPDATE public.paper_reservations
        SET status = 'approved', settlement_reason = 'record_approved', settled_at = v_now
        WHERE id = v_res.id;

        INSERT INTO public.usage_ledger (
            org_id, record_id, reservation_id, request_id, action, model,
            tokens_in, tokens_out, tokens_think, seconds, cost_rs, created_at
        ) VALUES (
            v_org.id, v_rec.id, v_res.id, v_res.request_id, 'approve', NULL,
            0, 0, 0, 0.0, 0.0, v_now
        );
    ELSE
        IF v_org.papers_included IS NULL OR v_org.papers_included < 0
           OR v_org.addon_papers IS NULL OR v_org.addon_papers < 0
           OR v_org.rollover_papers IS NULL OR v_org.rollover_papers < 0
           OR v_org.grace_pct IS NULL OR v_org.grace_pct < 0
           OR v_org.daily_cap IS NULL OR v_org.daily_cap <= 0 THEN
            RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'INVALID_QUOTA_CONFIG'::TEXT;
            RETURN;
        END IF;

        IF v_org.ai_paused THEN
            RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'ai_paused'::TEXT;
            RETURN;
        END IF;

        v_utc_day_start := (pg_catalog.date_trunc('day', v_now AT TIME ZONE 'UTC') AT TIME ZONE 'UTC');
        SELECT COUNT(*)
        INTO v_today_scans
        FROM public.paper_reservations pr
        WHERE pr.org_id = v_org.id
          AND pr.created_at >= v_utc_day_start;

        IF v_today_scans >= v_org.daily_cap THEN
            RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'daily_cap_reached'::TEXT;
            RETURN;
        END IF;

        v_eff_limit := v_org.papers_included + v_org.addon_papers + v_org.rollover_papers
                       + pg_catalog.floor(v_org.papers_included * v_org.grace_pct)::INTEGER;
        IF v_org.papers_used >= v_eff_limit THEN
            RETURN QUERY SELECT FALSE, pg_catalog.to_jsonb(v_rec), 'limit_reached'::TEXT;
            RETURN;
        END IF;

        v_new_res_id := 'res_' || pg_catalog.replace(pg_catalog.gen_random_uuid()::TEXT, '-', '');
        INSERT INTO public.paper_reservations (
            id, org_id, community_id, record_id, request_id, status, settlement_reason, created_at, settled_at
        ) VALUES (
            v_new_res_id, v_org.id, p_community_id, v_rec.id, 'reapprove_' || v_new_res_id,
            'approved', 're_reserved_on_approval', v_now, v_now
        );

        UPDATE public.orgs SET papers_used = papers_used + 1 WHERE id = v_org.id;

        INSERT INTO public.usage_ledger (
            org_id, record_id, reservation_id, request_id, action, model,
            tokens_in, tokens_out, tokens_think, seconds, cost_rs, created_at
        ) VALUES
            (v_org.id, v_rec.id, v_new_res_id, 'reapprove_' || v_new_res_id, 'reserve', NULL, 0, 0, 0, 0.0, 0.0, v_now),
            (v_org.id, v_rec.id, v_new_res_id, 'reapprove_' || v_new_res_id, 'approve', NULL, 0, 0, 0, 0.0, 0.0, v_now);
    END IF;

    UPDATE public.records
    SET status = 'approved', approved_by = p_approved_by, approved_at = v_now,
        locked_by = NULL, locked_at = NULL, updated_at = v_now
    WHERE id = v_rec.id RETURNING * INTO v_rec;

    RETURN QUERY SELECT TRUE, pg_catalog.to_jsonb(v_rec), NULL::TEXT;
END;
$$;

-- 10.10 rpc_reconcile_held_reservation
-- SECURITY NOTE: service_role-only. Trusted Flask backend MUST verify community_admin
-- authority and tenant access BEFORE invoking this RPC; p_admin_user_id is for audit only.
CREATE OR REPLACE FUNCTION public.rpc_reconcile_held_reservation(
    p_reservation_id TEXT,
    p_org_id TEXT,
    p_admin_user_id TEXT,
    p_decision TEXT,
    p_reason TEXT,
    p_evidence_ref TEXT
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_org public.orgs%ROWTYPE;
    v_res public.paper_reservations%ROWTYPE;
    v_exec public.extraction_executions%ROWTYPE;
    v_rec_id TEXT;
    v_new_res_status TEXT;
    v_new_exec_status TEXT;
    v_reconcile_id TEXT := 'recn_' || pg_catalog.replace(pg_catalog.gen_random_uuid()::TEXT, '-', '');
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_decision NOT IN ('refund_release', 'bill_settled_no_record', 'keep_held') THEN
        RAISE EXCEPTION 'INVALID_DECISION' USING ERRCODE = 'P0001';
    END IF;
    IF p_evidence_ref IS NULL OR pg_catalog.btrim(p_evidence_ref) = '' THEN
        RAISE EXCEPTION 'EVIDENCE_REF_REQUIRED' USING ERRCODE = 'P0001';
    END IF;
    IF p_admin_user_id IS NULL OR pg_catalog.btrim(p_admin_user_id) = '' THEN
        RAISE EXCEPTION 'ADMIN_USER_ID_REQUIRED' USING ERRCODE = 'P0001';
    END IF;

    SELECT record_id INTO v_rec_id FROM public.paper_reservations WHERE id = p_reservation_id;
    -- Tier 1: records (if linked)
    IF v_rec_id IS NOT NULL THEN
        PERFORM id FROM public.records WHERE id = v_rec_id FOR UPDATE;
    END IF;

    -- Tier 2: orgs
    SELECT * INTO v_org FROM public.orgs WHERE id = p_org_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ORG_NOT_PROVISIONED' USING ERRCODE = 'P0001'; END IF;

    -- Tier 3: paper_reservations
    SELECT * INTO v_res FROM public.paper_reservations
    WHERE id = p_reservation_id AND org_id = p_org_id AND status = 'reconciliation_hold'
    FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'HELD_RESERVATION_NOT_FOUND' USING ERRCODE = 'P0001'; END IF;
    IF v_res.record_id IS DISTINCT FROM v_rec_id THEN
        RAISE EXCEPTION 'CONCURRENT_RECORD_STATE_CHANGED' USING ERRCODE = 'P0001';
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.reservation_reconciliations
        WHERE reservation_id = v_res.id AND decision <> 'keep_held'
    ) THEN
        RAISE EXCEPTION 'RESERVATION_ALREADY_RECONCILED' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 4: extraction_executions
    SELECT * INTO v_exec FROM public.extraction_executions
    WHERE reservation_id = v_res.id AND org_id = p_org_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'EXECUTION_NOT_FOUND' USING ERRCODE = 'P0001';
    END IF;

    -- Tier 5: extraction_provider_attempts
    PERFORM id FROM public.extraction_provider_attempts WHERE execution_id = v_exec.id ORDER BY id ASC FOR UPDATE;

    IF p_decision = 'keep_held' THEN
        v_new_res_status := 'reconciliation_hold';
        v_new_exec_status := v_exec.status;
    ELSIF p_decision = 'refund_release' THEN
        IF v_org.papers_used <= 0 THEN
            RAISE EXCEPTION 'QUOTA_ACCOUNTING_INVARIANT_VIOLATION' USING ERRCODE = 'P0001';
        END IF;
        v_new_res_status := 'released';
        v_new_exec_status := 'reconciled_released';
        UPDATE public.orgs SET papers_used = papers_used - 1 WHERE id = v_org.id;
        INSERT INTO public.usage_ledger (
            org_id, record_id, reservation_id, request_id, action, model,
            tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
        ) VALUES (
            v_org.id, v_res.record_id, v_res.id, v_res.request_id, 'release', NULL,
            0, 0, 0, 0.0, 0.0, 'admin_reconciliation:' || p_evidence_ref, v_now
        );
    ELSE
        v_new_res_status := 'reconciled_billed';
        v_new_exec_status := 'reconciled_billed';
        INSERT INTO public.usage_ledger (
            org_id, record_id, reservation_id, request_id, action, model,
            tokens_in, tokens_out, tokens_think, seconds, cost_rs, notes, created_at
        ) VALUES (
            v_org.id, v_res.record_id, v_res.id, v_res.request_id, 'reconcile_billed', NULL,
            0, 0, 0, 0.0, 0.0, 'admin_reconciliation:' || p_evidence_ref, v_now
        );
    END IF;

    UPDATE public.paper_reservations
    SET status = v_new_res_status, settlement_reason = p_reason,
        settled_at = CASE WHEN p_decision = 'keep_held' THEN NULL ELSE v_now END
    WHERE id = v_res.id;

    UPDATE public.extraction_executions
    SET status = v_new_exec_status, result_json = NULL, updated_at = v_now
    WHERE id = v_exec.id;

    INSERT INTO public.reservation_reconciliations (
        id, reservation_id, execution_id, org_id, admin_user_id,
        decision, reason, evidence_ref, previous_status, new_status, created_at
    ) VALUES (
        v_reconcile_id, v_res.id, v_exec.id, v_org.id, p_admin_user_id,
        p_decision, p_reason, p_evidence_ref, v_res.status, v_new_res_status, v_now
    );

    RETURN v_new_res_status;
END;
$$;

-- 10.11 rpc_scrub_expired_extraction_results (24h result_json retention scrub)
CREATE OR REPLACE FUNCTION public.rpc_scrub_expired_extraction_results(
    p_ttl_hours INTEGER DEFAULT 24
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_scrubbed INTEGER;
BEGIN
    UPDATE public.extraction_executions
    SET result_json = NULL,
        updated_at = pg_catalog.now()
    WHERE result_json IS NOT NULL
      AND status = 'completed_unattached'
      AND updated_at <= (pg_catalog.now() - pg_catalog.make_interval(hours => GREATEST(1, p_ttl_hours)));

    GET DIAGNOSTICS v_scrubbed = ROW_COUNT;
    RETURN v_scrubbed;
END;
$$;

-- -----------------------------------------------------------------------------
-- 11. RPC EXECUTE GRANTS (service_role ONLY)
-- -----------------------------------------------------------------------------
REVOKE ALL ON FUNCTION public.rpc_reserve_paper(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_reserve_paper(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_mark_extraction_dispatched(TEXT, TEXT, BIGINT, TEXT, INTEGER, TEXT, BOOLEAN, INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_mark_extraction_dispatched(TEXT, TEXT, BIGINT, TEXT, INTEGER, TEXT, BOOLEAN, INTEGER) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_complete_extraction_execution(TEXT, TEXT, BIGINT, TEXT, INTEGER, INTEGER, INTEGER, INTEGER, NUMERIC, NUMERIC, TEXT, JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_complete_extraction_execution(TEXT, TEXT, BIGINT, TEXT, INTEGER, INTEGER, INTEGER, INTEGER, NUMERIC, NUMERIC, TEXT, JSONB) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_fail_or_mark_unknown_extraction(TEXT, TEXT, BIGINT, TEXT, TEXT, TEXT, INTEGER, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_fail_or_mark_unknown_extraction(TEXT, TEXT, BIGINT, TEXT, TEXT, TEXT, INTEGER, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_create_record_and_attach_reservation(JSONB, JSONB, BOOLEAN, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_create_record_and_attach_reservation(JSONB, JSONB, BOOLEAN, TEXT, TEXT, TEXT, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_release_expired_reservations(INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_release_expired_reservations(INTEGER) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_cancel_unattached_extraction(TEXT, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_cancel_unattached_extraction(TEXT, TEXT, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_release_paper(TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_release_paper(TEXT, TEXT, TEXT, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_approve_record_and_settle(TEXT, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_approve_record_and_settle(TEXT, TEXT, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_reconcile_held_reservation(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_reconcile_held_reservation(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.rpc_scrub_expired_extraction_results(INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_scrub_expired_extraction_results(INTEGER) TO service_role;

COMMIT;
