-- =============================================================================
-- PROPOSED - not applied to staging - owner review required
-- =============================================================================
-- Fixes 003 defect in public.rpc_release_expired_reservations(INTEGER):
-- Previously required ee.status = 'completed_unattached', which skipped
-- reservations where the worker crashed between rpc_reserve_paper and
-- rpc_mark_extraction_dispatched (ee.status = 'reserved_pending_dispatch').
--
-- This replacement keeps the existing completed_unattached branch intact and
-- adds a safe branch for provably never-dispatched stale reservations:
--   pr.status = 'reserved'
--   AND pr.created_at <= v_cutoff
--   AND ee.status = 'reserved_pending_dispatch'
--   AND ee.dispatched_at IS NULL
--   AND NOT EXISTS (SELECT 1 FROM public.extraction_provider_attempts epa WHERE epa.execution_id = ee.id)
-- =============================================================================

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
      AND pr.created_at <= v_cutoff
      AND pr.org_id = ee.org_id
      AND pr.community_id = ee.community_id
      AND (
          (
              pr.record_id IS NULL
              AND ee.status = 'completed_unattached'
              AND ee.record_id IS NULL
          )
          OR (
              ee.status = 'reserved_pending_dispatch'
              AND ee.dispatched_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM public.extraction_provider_attempts epa
                  WHERE epa.execution_id = ee.id
              )
          )
      );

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
      AND status IN ('completed_unattached', 'reserved_pending_dispatch')
    ORDER BY id ASC
    FOR UPDATE;

    FOR v_res IN
        SELECT pr.id AS res_id, pr.org_id, pr.request_id, ee.id AS exec_id, ee.status AS exec_status
        FROM public.paper_reservations pr
        JOIN public.extraction_executions ee ON ee.reservation_id = pr.id
        WHERE pr.id = ANY(v_locked_res_ids)
          AND pr.status = 'reserved'
          AND (
              (
                  pr.record_id IS NULL
                  AND ee.status = 'completed_unattached'
                  AND ee.record_id IS NULL
              )
              OR (
                  ee.status = 'reserved_pending_dispatch'
                  AND ee.dispatched_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM public.extraction_provider_attempts epa
                      WHERE epa.execution_id = ee.id
                  )
              )
          )
        ORDER BY pr.id ASC
    LOOP
        SELECT * INTO v_org FROM public.orgs WHERE id = v_res.org_id;
        IF v_org.papers_used <= 0 THEN
            RAISE EXCEPTION 'QUOTA_ACCOUNTING_INVARIANT_VIOLATION: org % has papers_used=%', v_org.id, v_org.papers_used USING ERRCODE = 'P0001';
        END IF;

        UPDATE public.paper_reservations
        SET status = 'expired_released',
            settlement_reason = CASE
                WHEN v_res.exec_status = 'completed_unattached' THEN 'expired_7d_unattached'
                ELSE 'expired_7d_undispatched'
            END,
            settled_at = v_now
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
            0, 0, 0, 0.0, 0.0,
            CASE
                WHEN v_res.exec_status = 'completed_unattached' THEN 'Auto-released unattached reservation after expiry window'
                ELSE 'Auto-released stale undispatched reservation after expiry window'
            END,
            v_now
        );

        v_count := v_count + 1;
    END LOOP;

    RETURN QUERY SELECT v_count, FALSE;
END;
$$;

REVOKE ALL ON FUNCTION public.rpc_release_expired_reservations(INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rpc_release_expired_reservations(INTEGER) TO service_role;
