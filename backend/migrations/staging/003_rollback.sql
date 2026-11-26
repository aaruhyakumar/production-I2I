-- =============================================================================
-- F-01 Stage 3.1A — Rollback SQL for Migration 003
-- =============================================================================
-- LIMITATIONS (READ CAREFULLY):
--   1. Safe ONLY before any Stage 3.1 billing/classification/grace data exists.
--      Aborts if ANY row exists in paper_reservations, extraction_executions,
--      reservation_reconciliations, or if usage_ledger has NULL model or
--      org_id absent from communities, or if records/orgs carry post-003 values.
--   2. Does NOT restore pre-003 RLS state or table privileges on public.orgs and
--      public.usage_ledger (capture those from 003_preflight_checks.sql first
--      and restore manually if needed).
--   3. Never uses CASCADE and never deletes clinical records.
--   4. Once live Stage 3.1 billing transactions exist, use a pre-migration
--      database snapshot restore or forward-fix migrations instead.
-- =============================================================================

BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.paper_reservations)
       OR EXISTS (SELECT 1 FROM public.extraction_executions)
       OR EXISTS (SELECT 1 FROM public.extraction_provider_attempts)
       OR EXISTS (SELECT 1 FROM public.reservation_reconciliations) THEN
        RAISE EXCEPTION 'ROLLBACK_003_ABORTED: Stage 3.1 reservation/execution/reconciliation rows exist.';
    END IF;

    IF EXISTS (SELECT 1 FROM public.usage_ledger WHERE model IS NULL) THEN
        RAISE EXCEPTION 'ROLLBACK_003_ABORTED: usage_ledger contains NULL model rows incompatible with old NOT NULL constraint.';
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.usage_ledger ul
        LEFT JOIN public.communities c ON c.id = ul.org_id
        WHERE c.id IS NULL
    ) THEN
        RAISE EXCEPTION 'ROLLBACK_003_ABORTED: usage_ledger.org_id contains values absent from public.communities.';
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.records
        WHERE billing_classification IN ('manual_free', 'chargeable_ai')
    ) THEN
        RAISE EXCEPTION 'ROLLBACK_003_ABORTED: records contains post-003 billing_classification values (manual_free / chargeable_ai).';
    END IF;

    IF EXISTS (SELECT 1 FROM public.orgs WHERE grace_pct <> 0.05) THEN
        RAISE EXCEPTION 'ROLLBACK_003_ABORTED: orgs contains customized grace_pct values.';
    END IF;
END;
$$;

DROP FUNCTION IF EXISTS public.rpc_scrub_expired_extraction_results(INTEGER);
DROP FUNCTION IF EXISTS public.rpc_reconcile_held_reservation(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT);
DROP FUNCTION IF EXISTS public.rpc_approve_record_and_settle(TEXT, TEXT, TEXT, TEXT, INTEGER);
DROP FUNCTION IF EXISTS public.rpc_release_paper(TEXT, TEXT, TEXT, TEXT, TEXT);
DROP FUNCTION IF EXISTS public.rpc_cancel_unattached_extraction(TEXT, TEXT, TEXT, TEXT);
DROP FUNCTION IF EXISTS public.rpc_release_expired_reservations(INTEGER);
DROP FUNCTION IF EXISTS public.rpc_create_record_and_attach_reservation(JSONB, JSONB, BOOLEAN, TEXT, TEXT, TEXT, TEXT, TEXT);
DROP FUNCTION IF EXISTS public.rpc_fail_or_mark_unknown_extraction(TEXT, TEXT, BIGINT, TEXT, TEXT, TEXT, INTEGER, TEXT);
DROP FUNCTION IF EXISTS public.rpc_complete_extraction_execution(TEXT, TEXT, BIGINT, TEXT, INTEGER, INTEGER, INTEGER, INTEGER, NUMERIC, NUMERIC, TEXT, JSONB);
DROP FUNCTION IF EXISTS public.rpc_mark_extraction_dispatched(TEXT, TEXT, BIGINT, TEXT, INTEGER, TEXT, BOOLEAN, INTEGER);
DROP FUNCTION IF EXISTS public.rpc_reserve_paper(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER, INTEGER);

DROP INDEX IF EXISTS public.uq_usage_ledger_attempt;
DROP INDEX IF EXISTS public.uq_usage_ledger_settlement_res;
DROP INDEX IF EXISTS public.uq_usage_ledger_reserve_res;

ALTER TABLE public.usage_ledger
    DROP COLUMN IF EXISTS attempt_id,
    DROP COLUMN IF EXISTS request_id,
    DROP COLUMN IF EXISTS reservation_id;

ALTER TABLE public.usage_ledger
    DROP CONSTRAINT IF EXISTS usage_ledger_org_id_fkey;

ALTER TABLE public.usage_ledger
    ADD CONSTRAINT usage_ledger_org_id_fkey
    FOREIGN KEY (org_id) REFERENCES public.communities(id) ON DELETE RESTRICT;

ALTER TABLE public.usage_ledger
    ALTER COLUMN model SET NOT NULL;

DROP TABLE IF EXISTS public.reservation_reconciliations;
DROP TABLE IF EXISTS public.extraction_provider_attempts;
DROP TABLE IF EXISTS public.extraction_executions;
DROP TABLE IF EXISTS public.paper_reservations;
DROP TABLE IF EXISTS public.community_billing_orgs;

ALTER TABLE public.records
    DROP CONSTRAINT IF EXISTS records_billing_classification_check,
    DROP COLUMN IF EXISTS billing_classification;

ALTER TABLE public.orgs
    DROP COLUMN IF EXISTS grace_pct;

COMMIT;
