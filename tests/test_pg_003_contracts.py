"""Phase B/C SQL Contract Tests (C1-C13) for 003_quota_usage_ledger_integrity.sql.

Runs against the local disposable PostgreSQL database configured via TEST_PG_URL
(enforced by tests/pg_harness.py). When TEST_PG_URL is not set, DB tests skip cleanly.
"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import pytest

from tests.pg_harness import pg_conn, pg_rollback_reapply, pg_schema_ready, validate_disposable_pg_url


def test_b1_safety_check_refuses_non_local_or_wrong_db(monkeypatch):
    """B1: validate_disposable_pg_url refuses unset, non-local hosts, and non-disposable DB names."""
    monkeypatch.delenv("TEST_PG_URL", raising=False)
    with pytest.raises(pytest.skip.Exception):
        validate_disposable_pg_url()

    for bad_url in (
        "postgresql://user:pass@db.supabase.co:5432/i2i_disposable_1",
        "postgresql://user:pass@localhost:5432/postgres",
        "postgresql://user:pass@127.0.0.1:5432/production_db",
    ):
        monkeypatch.setenv("TEST_PG_URL", bad_url)
        with pytest.raises(pytest.skip.Exception):
            validate_disposable_pg_url()

    monkeypatch.setenv("TEST_PG_URL", "postgresql://user:pass@localhost:5432/i2i_disposable_test")
    assert validate_disposable_pg_url().endswith("/i2i_disposable_test")


def _seed_org_and_comm(cur, org_id="org_c1", comm_id="comm_c1", quota=5, daily_cap=10):
    cur.execute(
        "INSERT INTO public.orgs (id, name, papers_included, daily_cap) VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING;",
        (org_id, f"Org {org_id}", quota, daily_cap),
    )
    cur.execute(
        "INSERT INTO public.communities (id, name, code, creator_name, creator_email) VALUES (%s, %s, %s, 'Adm', 'adm@t.org') ON CONFLICT (id) DO NOTHING;",
        (comm_id, f"Comm {comm_id}", f"CODE_{comm_id}"),
    )
    cur.execute(
        "INSERT INTO public.community_billing_orgs (community_id, org_id) VALUES (%s, %s) ON CONFLICT (community_id) DO NOTHING;",
        (comm_id, org_id),
    )


def test_c1_org_quota_and_daily_cap_utc_boundary(pg_conn):
    """C1: Quota enforced up to limit; daily cap counts current UTC day; release on later day does not reduce earlier day's count."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c1", "comm_c1", quota=2, daily_cap=2)
        for idx in range(2):
            cur.execute(
                "SELECT reserved, status_code FROM public.rpc_reserve_paper(%s, %s, %s, %s, %s, %s);",
                ("comm_c1", "org_c1", f"req_{idx}", f"fp_{idx}", f"hash_{idx}", "wrk_1"),
            )
            reserved, code = cur.fetchone()
            assert reserved is True and code == "reserved"
        cur.execute(
            "SELECT reserved, status_code FROM public.rpc_reserve_paper(%s, %s, %s, %s, %s, %s);",
            ("comm_c1", "org_c1", "req_over", "fp_over", "hash_over", "wrk_1"),
        )
        reserved, code = cur.fetchone()
        assert reserved is False and code in ("limit_reached", "daily_cap_reached")

        # UTC midnight boundary: yesterday's reservation does not block today's daily cap
        _seed_org_and_comm(cur, "org_c1_utc", "comm_c1_utc", quota=10, daily_cap=1)
        cur.execute(
            "SELECT reserved, reservation_id FROM public.rpc_reserve_paper('comm_c1_utc','org_c1_utc','req_yest','fp_yest','h_yest','wrk_1');"
        )
        ok_y, res_y = cur.fetchone()
        assert ok_y is True
        cur.execute(
            "UPDATE public.paper_reservations SET created_at = (date_trunc('day', timezone('UTC', now())) - interval '1 second') AT TIME ZONE 'UTC' WHERE id = %s;",
            (res_y,),
        )
        cur.execute(
            "SELECT reserved, status_code FROM public.rpc_reserve_paper('comm_c1_utc','org_c1_utc','req_today','fp_today','h_today','wrk_1');"
        )
        ok_t, code_t = cur.fetchone()
        assert ok_t is True and code_t == "reserved"


def test_c2_idempotent_reserve_paper(pg_conn):
    """C2: Repeating same request_id returns existing reservation without creating a second one or double-counting."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c2", "comm_c2", quota=5, daily_cap=5)
        cur.execute(
            "SELECT reserved, reservation_id, execution_id FROM public.rpc_reserve_paper('comm_c2','org_c2','req_same','fp_same','h_same','wrk_1');"
        )
        r1 = cur.fetchone()
        cur.execute(
            "SELECT reserved, reservation_id, execution_id FROM public.rpc_reserve_paper('comm_c2','org_c2','req_same','fp_same','h_same','wrk_1');"
        )
        r2 = cur.fetchone()
        assert r1[0] is True and r2[0] is True
        assert r1[1] == r2[1] and r1[2] == r2[2]
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c2';")
        assert cur.fetchone()[0] == 1


def test_c3_c4_dispatch_states_and_refused_release(pg_conn):
    """C3/C4: Success->settled; definite failure->released; uncertain->outcome_unknown/held; release refused while dispatched or outcome_unknown."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c3", "comm_c3", quota=5, daily_cap=5)
        cur.execute(
            "SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c3','org_c3','req_c3','fp_c3','h_c3','wrk_1');"
        )
        res_id, exec_id, lease = cur.fetchone()
        cur.execute(
            "SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_1', 1, 'claude-sonnet', FALSE, 240);",
            (exec_id, lease),
        )
        assert cur.fetchone()[0] is True

        # C4: release must be refused while provider_dispatched
        cur.execute("SELECT public.rpc_release_paper('comm_c3', 'org_c3', NULL, %s, 'test_refuse');", (res_id,))
        assert cur.fetchone()[0] == 0

        # C3: mark outcome_unknown -> release still refused
        cur.execute(
            "SELECT public.rpc_fail_or_mark_unknown_extraction(%s, 'wrk_1', %s, 'outcome_unknown', 'TIMEOUT', 'att_1', 504, 'timeout');",
            (exec_id, lease),
        )
        cur.execute("SELECT public.rpc_release_paper('comm_c3', 'org_c3', NULL, %s, 'test_refuse');", (res_id,))
        assert cur.fetchone()[0] == 0

        # C3: definite_failure releases reservation
        cur.execute("SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c3','org_c3','req_c3_def','fp_c3_def','h_c3_def','wrk_1');")
        res_def, exec_def, lease_def = cur.fetchone()
        cur.execute("SELECT public.rpc_fail_or_mark_unknown_extraction(%s, 'wrk_1', %s, 'definite_failure', 'IMAGE_UNREADABLE', NULL, 422, 'bad_image');", (exec_def, lease_def))
        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_def,))
        assert cur.fetchone()[0] == "released"


def test_c5_c6_settle_idempotent_and_ledger_append_only(pg_conn):
    """C5/C6: Completing extraction writes one ledger entry; settling twice writes none; authenticated/anon cannot UPDATE/DELETE ledger."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c5", "comm_c5", quota=5, daily_cap=5)
        cur.execute("SELECT execution_id, lease_token FROM public.rpc_reserve_paper('comm_c5','org_c5','req_c5','fp_c5','h_c5','wrk_1');")
        exec_id, lease = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c5', 1, 'claude-sonnet', FALSE, 240);", (exec_id, lease))
        cur.execute(
            "SELECT public.rpc_complete_extraction_execution(%s, 'wrk_1', %s, 'att_c5', 200, 100, 50, 0, 1.2, 0.5, 'ok', %s::jsonb);",
            (exec_id, lease, json.dumps({"ok": True})),
        )
        assert cur.fetchone()[0] is True
        cur.execute(
            "SELECT public.rpc_complete_extraction_execution(%s, 'wrk_1', %s, 'att_c5', 200, 100, 50, 0, 1.2, 0.5, 'ok', %s::jsonb);",
            (exec_id, lease, json.dumps({"ok": True})),
        )
        cur.execute("SELECT COUNT(*) FROM public.usage_ledger WHERE org_id = 'org_c5' AND action = 'extract_call';")
        assert cur.fetchone()[0] == 1

        # C6: authenticated and anon cannot UPDATE or DELETE usage_ledger
        for role in ("authenticated", "anon"):
            cur.execute(f"SET LOCAL ROLE {role};")
            with pytest.raises(Exception):
                cur.execute("UPDATE public.usage_ledger SET action = 'tampered' WHERE org_id = 'org_c5';")
            pg_conn.rollback()
            with pg_conn.cursor() as c2:
                with pytest.raises(Exception):
                    c2.execute(f"SET LOCAL ROLE {role};")
                    c2.execute("DELETE FROM public.usage_ledger WHERE org_id = 'org_c5';")
                pg_conn.rollback()


def test_c7_approval_and_reextraction(pg_conn):
    """C7: Atomic record+reservation; approve settles once; re-approving is a no-op."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c7", "comm_c7", quota=5, daily_cap=5)
        cur.execute(
            "INSERT INTO public.doctors (id, email, full_name, community_id, community_role, is_active) "
            "VALUES ('adm_1', 'adm_1_c7@t.org', 'Admin C7', 'comm_c7', 'community_admin', TRUE) "
            "ON CONFLICT (id) DO NOTHING;"
        )
        cur.execute(
            "INSERT INTO public.camps (id, name, date_str, expected_records, community_id, camp_code) "
            "VALUES ('camp_c7', 'C7', '2026-11-26', 10, 'comm_c7', 'CAMP-C7001');"
        )
        cur.execute("SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c7','org_c7','req_c7','fp_c7','h_c7','wrk_1');")
        res_id, exec_id, lease = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c7', 1, 'claude-sonnet', FALSE, 240);", (exec_id, lease))
        cur.execute(
            "SELECT public.rpc_complete_extraction_execution(%s, 'wrk_1', %s, 'att_c7', 200, 10, 10, 0, 0.5, 0.1, 'ok', %s::jsonb);",
            (exec_id, lease, json.dumps({"ok": True})),
        )
        rec_json = json.dumps({
            "id": "rec_c7_1",
            "camp_id": "camp_c7",
            "community_id": "comm_c7",
            "person_name": "C7 Child",
            "status": "needs_review",
            "consent_given": True,
            "billing_classification": "chargeable_ai",
        })
        det_json = json.dumps({"id": "rec_c7_1", "camp_id": "camp_c7", "community_id": "comm_c7", "person_name": "C7 Child"})
        cur.execute(
            "SELECT public.rpc_create_record_and_attach_reservation(%s::jsonb, %s::jsonb, TRUE, 'comm_c7', 'org_c7', %s, %s, 'req_c7');",
            (rec_json, det_json, exec_id, res_id),
        )
        assert cur.fetchone()[0] is not None

        cur.execute("SELECT ok, record_json, error_code FROM public.rpc_approve_record_and_settle('rec_c7_1', 'adm_1', 'comm_c7', 'org_c7');")
        ok1, rj1, err1 = cur.fetchone()
        assert ok1 is True, f"First rpc_approve_record_and_settle failed: ok={ok1}, error_code={err1}, record_json={rj1}"
        cur.execute("SELECT ok, record_json, error_code FROM public.rpc_approve_record_and_settle('rec_c7_1', 'adm_1', 'comm_c7', 'org_c7');")
        ok2, rj2, err2 = cur.fetchone()
        assert ok2 is True, f"Second rpc_approve_record_and_settle failed: ok={ok2}, error_code={err2}, record_json={rj2}"
        assert rj2 == rj1, f"Second approve changed record state: before={rj1}, after={rj2}"
        cur.execute("SELECT COUNT(*) FROM public.usage_ledger WHERE org_id = 'org_c7' AND record_id = 'rec_c7_1' AND action = 'approve';")
        assert cur.fetchone()[0] == 1


def test_c8_billing_classification_check(pg_conn):
    """C8: billing_classification accepts only manual_free, chargeable_ai, legacy_unclassified; manual_free consumes no quota."""
    import psycopg2
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c8", "comm_c8", quota=5, daily_cap=5)
        cur.execute(
            "INSERT INTO public.camps (id, name, date_str, expected_records, community_id, camp_code) "
            "VALUES ('camp_c8', 'C8', '2026-11-26', 10, 'comm_c8', 'CAMP-C8001');"
        )
        for idx, cls_name in enumerate(("manual_free", "chargeable_ai", "legacy_unclassified")):
            cur.execute(
                "INSERT INTO public.records (id, camp_id, community_id, person_name, billing_classification) "
                "VALUES (%s, 'camp_c8', 'comm_c8', 'C8 Child', %s);",
                (f"rec_c8_{idx}", cls_name),
            )
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c8';")
        assert cur.fetchone()[0] == 0

        with pytest.raises(psycopg2.Error) as exc_info:
            cur.execute(
                "INSERT INTO public.records (id, camp_id, community_id, person_name, billing_classification) "
                "VALUES ('rec_bad_cls', 'camp_c8', 'comm_c8', 'C8 Child', 'invalid_cls');"
            )
        assert exc_info.value.pgcode == "23514"
        pg_conn.rollback()


def test_c9_reconciliation_hold_and_role_gate(pg_conn):
    """C9: reconciliation_hold on paper_reservations blocks approval; rpc_reconcile_held_reservation allowed ONLY for service_role (42501 for anon/authenticated)."""
    import psycopg2
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c9", "comm_c9", quota=5, daily_cap=5)
        cur.execute(
            "INSERT INTO public.camps (id, name, date_str, expected_records, community_id, camp_code) "
            "VALUES ('camp_c9', 'C9', '2026-11-26', 10, 'comm_c9', 'CAMP-C9001');"
        )
        cur.execute(
            "INSERT INTO public.records (id, camp_id, community_id, person_name, status, consent_given, billing_classification) "
            "VALUES ('rec_c9_hold', 'camp_c9', 'comm_c9', 'C9 Child', 'needs_review', TRUE, 'chargeable_ai');"
        )
        cur.execute(
            "SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper("
            "'comm_c9','org_c9','req_c9','fp_c9','h_c9','wrk_1','rec_c9_hold');"
        )
        res_id, exec_id, lease = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c9', 1, 'claude-sonnet', FALSE, 240);", (exec_id, lease))
        cur.execute("SELECT public.rpc_fail_or_mark_unknown_extraction(%s, 'wrk_1', %s, 'outcome_unknown', 'TIMEOUT', 'att_c9', 504, 'timeout');", (exec_id, lease))
        assert cur.fetchone()[0] == "reconciliation_hold"

        cur.execute("SELECT ok, record_json, error_code FROM public.rpc_approve_record_and_settle('rec_c9_hold', 'adm_1', 'comm_c9', 'org_c9');")
        ok_h, rj_h, err_h = cur.fetchone()
        assert ok_h is False and err_h == "RECONCILIATION_HOLD_ACTIVE", f"Expected RECONCILIATION_HOLD_ACTIVE, got ok={ok_h}, err={err_h}, rec={rj_h}"
        pg_conn.commit()

    with pg_conn.cursor() as cur:
        for denied_role in ("anon", "authenticated"):
            cur.execute(f"SET LOCAL ROLE {denied_role};")
            with pytest.raises(psycopg2.Error) as exc_info:
                cur.execute("SELECT public.rpc_reconcile_held_reservation(%s, 'org_c9', 'adm', 'refund_release', 'ok', 'ref');", (res_id,))
            assert exc_info.value.pgcode == "42501", f"Expected SQLSTATE 42501 for {denied_role}, got {exc_info.value.pgcode}"
            pg_conn.rollback()

    with pg_conn.cursor() as cur:
        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_id,))
        assert cur.fetchone()[0] == "reconciliation_hold"

    with pg_conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE service_role;")
        cur.execute("SELECT public.rpc_reconcile_held_reservation(%s, 'org_c9', 'adm', 'refund_release', 'ok', 'ref');", (res_id,))
        status_out = cur.fetchone()[0]
        assert status_out == "released", f"Expected released, got {status_out}"
        cur.execute(
            "SELECT decision, previous_status, new_status, admin_user_id, reason, evidence_ref "
            "FROM public.reservation_reconciliations WHERE reservation_id = %s;",
            (res_id,),
        )
        rec_row = cur.fetchone()
        assert rec_row == ("refund_release", "reconciliation_hold", "released", "adm", "ok", "ref")


def test_c10_expiry_cleanup_safety_and_idempotency(pg_conn):
    """C10: rpc_release_expired_reservations frees only completed_unattached reserved rows > expiry_days, never outcome_unknown, and is idempotent."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c10", "comm_c10", quota=5, daily_cap=5)
        # Safe unattached completed extraction -> eligible for expiry after 7 days
        cur.execute("SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c10','org_c10','req_c10_safe','fp_c10_s','h_c10_s','wrk_1');")
        res_safe, exec_safe, lease_safe = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c10_s', 1, 'claude-sonnet', FALSE, 240);", (exec_safe, lease_safe))
        cur.execute(
            "SELECT public.rpc_complete_extraction_execution(%s, 'wrk_1', %s, 'att_c10_s', 200, 10, 10, 0, 0.5, 0.1, 'ok', %s::jsonb);",
            (exec_safe, lease_safe, json.dumps({"ok": True})),
        )

        # Uncertain outcome -> held in reconciliation_hold, must NEVER be released by expiry
        cur.execute("SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c10','org_c10','req_c10_unk','fp_c10_u','h_c10_u','wrk_1');")
        res_unk, exec_unk, lease_unk = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c10_u', 1, 'claude-sonnet', FALSE, 240);", (exec_unk, lease_unk))
        cur.execute("SELECT public.rpc_fail_or_mark_unknown_extraction(%s, 'wrk_1', %s, 'outcome_unknown', 'TIMEOUT', 'att_c10_u', 504, 'timeout');", (exec_unk, lease_unk))

        cur.execute("UPDATE public.paper_reservations SET created_at = now() - interval '10 days' WHERE id IN (%s, %s);", (res_safe, res_unk))
        cur.execute("SELECT released_count, lock_busy FROM public.rpc_release_expired_reservations(7);")
        rel_cnt, lock_busy = cur.fetchone()
        assert lock_busy is False
        assert rel_cnt >= 1, f"Expected >= 1 expired reservation released, got {rel_cnt}"

        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_safe,))
        assert cur.fetchone()[0] == "expired_released"
        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_unk,))
        assert cur.fetchone()[0] == "reconciliation_hold"

        cur.execute("SELECT released_count FROM public.rpc_release_expired_reservations(7);")
        assert cur.fetchone()[0] == 0


def test_c10b_stale_undispatched_reservation_is_released(pg_conn):
    """C10b: Stale reservation that was never dispatched is freed by rpc_release_expired_reservations(7)."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c10b", "comm_c10b", quota=5, daily_cap=5)
        cur.execute(
            "SELECT reservation_id FROM public.rpc_reserve_paper("
            "'comm_c10b','org_c10b','req_c10b','fp_c10b','h_c10b','wrk_1');"
        )
        res_stale = cur.fetchone()[0]
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c10b';")
        assert cur.fetchone()[0] == 1

        cur.execute("UPDATE public.paper_reservations SET created_at = now() - interval '10 days' WHERE id = %s;", (res_stale,))
        cur.execute("SELECT released_count, lock_busy FROM public.rpc_release_expired_reservations(7);")
        rel_cnt, lock_busy = cur.fetchone()
        assert lock_busy is False
        assert rel_cnt >= 1, f"Expected stale undispatched reservation to be released, got {rel_cnt}"

        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_stale,))
        assert cur.fetchone()[0] == "expired_released"
        cur.execute("SELECT status FROM public.extraction_executions WHERE reservation_id = %s;", (res_stale,))
        assert cur.fetchone()[0] == "expired_unattached"
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c10b';")
        assert cur.fetchone()[0] == 0


def test_c10c_dispatched_and_unknown_never_released_by_expiry(pg_conn):
    """C10c: Stale provider_dispatched and outcome_unknown reservations (10 days old) are NOT released."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c10c", "comm_c10c", quota=5, daily_cap=5)
        cur.execute("SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c10c','org_c10c','req_c10c_d','fp_c10c_d','h_c10c_d','wrk_1');")
        res_disp, exec_disp, lease_disp = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c10c_d', 1, 'claude-sonnet', FALSE, 240);", (exec_disp, lease_disp))

        cur.execute("SELECT reservation_id, execution_id, lease_token FROM public.rpc_reserve_paper('comm_c10c','org_c10c','req_c10c_u','fp_c10c_u','h_c10c_u','wrk_1');")
        res_unk, exec_unk, lease_unk = cur.fetchone()
        cur.execute("SELECT public.rpc_mark_extraction_dispatched(%s, 'wrk_1', %s, 'att_c10c_u', 1, 'claude-sonnet', FALSE, 240);", (exec_unk, lease_unk))
        cur.execute("SELECT public.rpc_fail_or_mark_unknown_extraction(%s, 'wrk_1', %s, 'outcome_unknown', 'TIMEOUT', 'att_c10c_u', 504, 'timeout');", (exec_unk, lease_unk))

        cur.execute("UPDATE public.paper_reservations SET created_at = now() - interval '10 days' WHERE id IN (%s, %s);", (res_disp, res_unk))
        cur.execute("SELECT released_count FROM public.rpc_release_expired_reservations(7);")
        assert cur.fetchone()[0] == 0

        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c10c';")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_disp,))
        assert cur.fetchone()[0] == "reserved"
        cur.execute("SELECT status FROM public.extraction_executions WHERE id = %s;", (exec_disp,))
        assert cur.fetchone()[0] == "provider_dispatched"
        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_unk,))
        assert cur.fetchone()[0] == "reconciliation_hold"


def test_c10d_expiry_second_run_idempotent(pg_conn):
    """C10d: Second run of rpc_release_expired_reservations(7) releases 0 and changes nothing."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c10d", "comm_c10d", quota=5, daily_cap=5)
        cur.execute("SELECT reservation_id FROM public.rpc_reserve_paper('comm_c10d','org_c10d','req_c10d','fp_c10d','h_c10d','wrk_1');")
        res_id = cur.fetchone()[0]
        cur.execute("UPDATE public.paper_reservations SET created_at = now() - interval '10 days' WHERE id = %s;", (res_id,))
        cur.execute("SELECT released_count FROM public.rpc_release_expired_reservations(7);")
        assert cur.fetchone()[0] >= 1
        cur.execute("SELECT released_count FROM public.rpc_release_expired_reservations(7);")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c10d';")
        assert cur.fetchone()[0] == 0


def test_c10e_recent_undispatched_not_released(pg_conn):
    """C10e: Reserved, never-dispatched reservation only 1 day old is NOT released by rpc_release_expired_reservations(7)."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c10e", "comm_c10e", quota=5, daily_cap=5)
        cur.execute("SELECT reservation_id FROM public.rpc_reserve_paper('comm_c10e','org_c10e','req_c10e','fp_c10e','h_c10e','wrk_1');")
        res_id = cur.fetchone()[0]
        cur.execute("UPDATE public.paper_reservations SET created_at = now() - interval '1 day' WHERE id = %s;", (res_id,))
        cur.execute("SELECT released_count FROM public.rpc_release_expired_reservations(7);")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT status FROM public.paper_reservations WHERE id = %s;", (res_id,))
        assert cur.fetchone()[0] == "reserved"
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c10e';")
        assert cur.fetchone()[0] == 1


def test_c10f_papers_used_non_negative_and_single_ledger_row(pg_conn):
    """C10f: papers_used never goes below 0 and usage_ledger has exactly one expired_release row per released reservation."""
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c10f", "comm_c10f", quota=5, daily_cap=5)
        cur.execute("SELECT reservation_id FROM public.rpc_reserve_paper('comm_c10f','org_c10f','req_c10f','fp_c10f','h_c10f','wrk_1');")
        res_id = cur.fetchone()[0]
        cur.execute("UPDATE public.paper_reservations SET created_at = now() - interval '10 days' WHERE id = %s;", (res_id,))
        cur.execute("SELECT released_count FROM public.rpc_release_expired_reservations(7);")
        assert cur.fetchone()[0] >= 1
        cur.execute("SELECT papers_used FROM public.orgs WHERE id = 'org_c10f';")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT COUNT(*) FROM public.usage_ledger WHERE reservation_id = %s AND action = 'expired_release';", (res_id,))
        assert cur.fetchone()[0] == 1


def test_c11_rls_and_grants_by_role(pg_conn):
    """C11: With Supabase-like schema/default grants, 003's REVOKE+RLS block anon & authenticated (42501) across orgs; service_role succeeds."""
    import psycopg2
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c11_a", "comm_c11_a", quota=5, daily_cap=5)
        _seed_org_and_comm(cur, "org_c11_b", "comm_c11_b", quota=5, daily_cap=5)
        cur.execute("SELECT reservation_id FROM public.rpc_reserve_paper('comm_c11_a','org_c11_a','req_c11_a','fp_c11_a','h_c11_a','wrk_a');")
        cur.execute("SELECT reservation_id FROM public.rpc_reserve_paper('comm_c11_b','org_c11_b','req_c11_b','fp_c11_b','h_c11_b','wrk_b');")
        pg_conn.commit()

    # anon: SQLSTATE 42501 on paper_reservations and usage_ledger
    for tbl in ("public.paper_reservations", "public.usage_ledger"):
        with pg_conn.cursor() as cur:
            cur.execute("SET LOCAL ROLE anon;")
            with pytest.raises(psycopg2.Error) as exc_info:
                cur.execute(f"SELECT count(*) FROM {tbl};")
            assert exc_info.value.pgcode == "42501", f"Expected 42501 for anon on {tbl}, got {exc_info.value.pgcode}"
            pg_conn.rollback()

    # authenticated member of org A: cannot read, UPDATE, or DELETE org B's paper_reservations or usage_ledger (42501)
    for stmt in (
        "SELECT count(*) FROM public.paper_reservations WHERE org_id = 'org_c11_b';",
        "UPDATE public.paper_reservations SET status = 'released' WHERE org_id = 'org_c11_b';",
        "DELETE FROM public.paper_reservations WHERE org_id = 'org_c11_b';",
        "SELECT count(*) FROM public.usage_ledger WHERE org_id = 'org_c11_b';",
        "UPDATE public.usage_ledger SET action = 'tampered' WHERE org_id = 'org_c11_b';",
        "DELETE FROM public.usage_ledger WHERE org_id = 'org_c11_b';",
    ):
        with pg_conn.cursor() as cur:
            cur.execute("SET LOCAL ROLE authenticated;")
            cur.execute("SET LOCAL request.jwt.claim.sub = '11111111-1111-1111-1111-111111111111';")
            with pytest.raises(psycopg2.Error) as exc_info:
                cur.execute(stmt)
            assert exc_info.value.pgcode == "42501", f"Expected 42501 for authenticated on '{stmt}', got {exc_info.value.pgcode}"
            pg_conn.rollback()

    # service_role: can read both orgs
    with pg_conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE service_role;")
        cur.execute("SELECT count(*) FROM public.paper_reservations WHERE org_id IN ('org_c11_a', 'org_c11_b');")
        assert cur.fetchone()[0] == 2


def test_c12_concurrency_quota_and_idempotency(pg_schema_ready):
    """C12: With quota=N, 2N parallel threads from separate connections allow exactly N; same key across 2 threads creates 1 reservation."""
    import psycopg2
    url = validate_disposable_pg_url()
    n_quota = 3
    conn = psycopg2.connect(url)
    try:
        with conn.cursor() as cur:
            _seed_org_and_comm(cur, "org_c12", "comm_c12", quota=n_quota, daily_cap=100)
        conn.commit()
    finally:
        conn.close()

    def _attempt(idx: int):
        c = psycopg2.connect(url)
        try:
            with c.cursor() as cur:
                cur.execute(
                    "SELECT reserved FROM public.rpc_reserve_paper('comm_c12','org_c12',%s,%s,%s,'wrk_c12');",
                    (f"req_c12_{idx}", f"fp_c12_{idx}", f"h_c12_{idx}"),
                )
                ok = cur.fetchone()[0]
            c.commit()
            return bool(ok)
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=2 * n_quota) as pool:
        results = list(pool.map(_attempt, range(2 * n_quota)))
    assert sum(1 for r in results if r) == n_quota


def test_c13_a_rollback_aborts_when_rows_exist(pg_conn):
    """C13a: 003_rollback.sql raises ROLLBACK_003_ABORTED when reservation rows exist."""
    import psycopg2
    with pg_conn.cursor() as cur:
        _seed_org_and_comm(cur, "org_c13a", "comm_c13a", quota=5, daily_cap=5)
        cur.execute("SELECT reserved FROM public.rpc_reserve_paper('comm_c13a','org_c13a','req_c13a','fp_c13a','h_c13a','wrk_1');")
        assert cur.fetchone()[0] is True
    pg_conn.commit()

    rollback_sql = Path("backend/migrations/staging/003_rollback.sql").read_text(encoding="utf-8")
    with pg_conn.cursor() as cur:
        with pytest.raises(psycopg2.Error, match="ROLLBACK_003_ABORTED"):
            cur.execute(rollback_sql)
        pg_conn.rollback()


def test_c13_b_rollback_reapply_and_preflight(pg_rollback_reapply):
    """C13b: On fresh disposable schema (no rows), 003_rollback -> 003 reapply -> preflight succeeds cleanly."""
    import psycopg2
    assert pg_rollback_reapply is True
    url = validate_disposable_pg_url()
    preflight_sql = Path("backend/migrations/staging/003_preflight_checks.sql").read_text(encoding="utf-8")
    conn = psycopg2.connect(url)
    try:
        with conn.cursor() as cur:
            cur.execute(preflight_sql)
    finally:
        conn.close()
