"""Focused tests for Stage 3.1A Migration 003 SQL contract and SQLite quota preservation."""

import os
import re
import threading
import pytest

from backend import database


MIGRATION_003_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "backend",
    "migrations",
    "staging",
    "003_quota_usage_ledger_integrity.sql",
)


def _read_003() -> str:
    with open(MIGRATION_003_PATH, "r", encoding="utf-8") as f:
        return f.read()


def test_migration_003_syntax_and_security_invariants():
    sql = _read_003()
    assert sql.count("$$") % 2 == 0
    assert "BEGIN;" in sql and "COMMIT;" in sql
    assert "pg_catalog.coalesce" not in sql.lower()
    assert "pg_catalog.greatest" not in sql.lower()
    assert "GRANT ALL ON TABLE" not in sql
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE" in sql
    assert "SET search_path = ''" in sql
    assert "REVOKE ALL ON FUNCTION" in sql
    assert "TO service_role;" in sql


def test_migration_003_contains_all_required_states_indexes_and_rpcs():
    sql = _read_003()
    for state in (
        "reserved_pending_dispatch",
        "provider_dispatched",
        "completed_unattached",
        "attached",
        "cancelled_unattached",
        "expired_unattached",
        "failed_definite",
        "outcome_unknown",
        "reconciled_released",
        "reconciled_billed",
    ):
        assert f"'{state}'" in sql

    for idx in (
        "uq_paper_res_org_request",
        "uq_paper_res_active_record",
        "uq_extract_org_request",
        "uq_extract_active_fingerprint",
        "uq_attempt_exec_no",
        "uq_usage_ledger_reserve_res",
        "uq_usage_ledger_settlement_res",
        "uq_usage_ledger_attempt",
    ):
        assert idx in sql

    for fn in (
        "rpc_reserve_paper",
        "rpc_mark_extraction_dispatched",
        "rpc_complete_extraction_execution",
        "rpc_fail_or_mark_unknown_extraction",
        "rpc_create_record_and_attach_reservation",
        "rpc_release_expired_reservations",
        "rpc_cancel_unattached_extraction",
        "rpc_release_paper",
        "rpc_approve_record_and_settle",
        "rpc_reconcile_held_reservation",
        "rpc_scrub_expired_extraction_results",
    ):
        assert f"CREATE OR REPLACE FUNCTION public.{fn}" in sql


def test_migration_003_integrity_rules_enforced_in_sql():
    sql = _read_003()
    # Daily cap fail-closed & no prior-day release subtraction
    assert "INVALID_QUOTA_CONFIG" in sql
    assert "p_daily_cap_override" not in sql
    # Claude-only & no fallback on dispatch
    assert "FALLBACK_DISALLOWED" in sql
    assert "UNAPPROVED_MODEL" in sql
    assert "p_model) NOT LIKE 'claude-%'" in sql
    # Reconciliation hold blocks approval
    assert "RECONCILIATION_HOLD_ACTIVE" in sql
    # Outcome unknown requires dispatched evidence
    assert "OUTCOME_UNKNOWN_REQUIRES_DISPATCHED_STATE" in sql
    # Release returns 0 (keeps reservation held) when reconciliation_hold, dispatched, or outcome_unknown
    assert "IF v_res.status = 'reconciliation_hold' THEN" in sql
    assert "IF FOUND AND v_exec.status IN ('provider_dispatched', 'outcome_unknown', 'reconciled_billed') THEN" in sql
    assert "RETURN 0;" in sql


def test_sqlite_reservation_lifecycle_daily_cap_approval_and_concurrency(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    monkeypatch.setenv("DAILY_SCAN_CAP_PER_ORG", "3")
    db_path = str(tmp_path / "quota_test.db")
    database.init_db(db_path)

    database.get_or_create_org(org_id="org_A", name="Org A", papers_included=2, db_path=db_path)
    database.get_or_create_org(org_id="org_B", name="Org B", papers_included=2, db_path=db_path)

    # Concurrent reservation on org_A (papers_included=2 -> grace=0 -> max 2)
    results = []
    barrier = threading.Barrier(3)

    def _worker(idx):
        barrier.wait()
        ok, code, _ = database.reserve_paper(org_id="org_A", record_id=f"rec_{idx}", db_path=db_path)
        results.append((ok, code))

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(1 for ok, _ in results if ok) == 2
    assert sum(1 for ok, code in results if not ok and code == "limit_reached") == 1

    # Tenant isolation: org_B still has full quota
    ok_b, code_b, left_b = database.reserve_paper(org_id="org_B", record_id="rec_b1", db_path=db_path)
    assert ok_b is True and code_b == "reserved" and left_b == 1

    # Release on org_A frees 1 paper
    left_a = database.release_paper(org_id="org_A", record_id="rec_0", reason="test_release", db_path=db_path)
    assert left_a == 1

    # Re-reserve on org_A succeeds
    ok_re, code_re, _ = database.reserve_paper(org_id="org_A", record_id="rec_retry", db_path=db_path)
    assert ok_re is True and code_re == "reserved"
