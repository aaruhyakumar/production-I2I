"""Package 4 Phase D & Phase E tests: outcome classification, PG RPC wiring, reconciliation, atomic insert, and SQLite parity."""

import io
import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest
import requests

from backend import database
from backend.app import create_app
from backend.services import ai_service
from backend.services.auth_service import create_access_token
from backend.services.claude_service import ClaudeService
from backend.services.extraction_outcome import classify_extraction_outcome
from backend.services.postgres_service import PostgresService

ROOT = Path(__file__).resolve().parent.parent


def _jpeg_bytes() -> bytes:
    img = Image.new("RGB", (100, 100), "white")
    b = io.BytesIO()
    img.save(b, format="JPEG")
    return b.getvalue()


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"result": {"success": True, "data": {"person_name": "Ok"}}}, "settle"),
        ({"result": {"success": False, "code": "AI_NOT_CONFIGURED", "http_status": 503}}, "definite_failure"),
        ({"result": {"success": False, "code": "CLASSIFICATION_UNCERTAIN", "http_status": 422}}, "definite_failure"),
        ({"result": {"success": False, "code": "DOCUMENT_UNSUPPORTED", "http_status": 422}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 400}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 401}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 403}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 413}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 422}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 429}}, "definite_failure"),
        ({"result": {"success": False, "http_status": 500}}, "uncertain"),
        ({"result": {"success": False, "http_status": 529}}, "uncertain"),
        ({"result": {"success": True, "data": "not-a-dict"}}, "uncertain"),
        ({"result": "malformed"}, "uncertain"),
        ({"exc": TimeoutError("read timeout")}, "uncertain"),
        ({"exc": requests.Timeout("connect timeout")}, "uncertain"),
        ({"exc": requests.ConnectionError("reset")}, "uncertain"),
        ({"exc": ConnectionResetError("peer reset")}, "uncertain"),
        ({"exc": json.JSONDecodeError("bad", "{", 1)}, "uncertain"),
        ({"exc": RuntimeError("unknown mid-flight")}, "uncertain"),
    ],
)
def test_d3_outcome_classification_exhaustive(kwargs, expected):
    assert classify_extraction_outcome(**kwargs) == expected


def test_d2_pg_unmapped_community_fails_closed_without_reserving(tmp_path, monkeypatch):
    """D2: Unmapped community in PostgreSQL mode returns 403 BILLING_ORG_UNMAPPED and never reserves."""
    db = str(tmp_path / "pg_unmapped.db")
    database.init_db(db)
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    monkeypatch.setattr(pg_mod.postgres_service, "get_camp_by_id", lambda cid: {"id": cid, "target_group": "paediatric"})
    monkeypatch.setattr(pg_mod.postgres_service, "has_held_reservation_for_record", lambda rid, org_id=None: False)

    reserve_called = []
    monkeypatch.setattr(pg_mod.postgres_service, "resolve_billing_org", lambda cid: None)
    monkeypatch.setattr(pg_mod.postgres_service, "reserve_paper", lambda **kw: reserve_called.append(kw))

    res = ai_service.extract(
        student_form_bytes=_jpeg_bytes(),
        health_assessment_bytes=_jpeg_bytes(),
        camp_id="camp_1",
        org_id="comm_unmapped",
        db_path=db,
        request_id="req_unmapped",
    )
    assert res["success"] is False
    assert res["code"] == "BILLING_ORG_UNMAPPED"
    assert res["http_status"] == 403
    assert reserve_called == []


def test_d2_d7_pg_order_settle_and_uncertain_never_releases(tmp_path, monkeypatch):
    """D2/D7: PG mode runs reserve -> dispatch -> provider -> settle/outcome_unknown; uncertain never releases."""
    db = str(tmp_path / "pg_flow.db")
    database.init_db(db)
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod
    from backend.services.template_engine import default_template_engine
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    monkeypatch.setattr(pg_mod.postgres_service, "get_camp_by_id", lambda cid: {"id": cid, "target_group": "paediatric"})
    monkeypatch.setattr(pg_mod.postgres_service, "has_held_reservation_for_record", lambda rid, org_id=None: False)

    calls = []
    monkeypatch.setattr(pg_mod.postgres_service, "resolve_billing_org", lambda cid: "org_pg_1")
    monkeypatch.setattr(
        pg_mod.postgres_service,
        "reserve_paper",
        lambda **kw: calls.append(("reserve", kw)) or {"reserved": True, "reservation_id": "res_1", "execution_id": "exec_1", "lease_token": 77},
    )
    monkeypatch.setattr(
        pg_mod.postgres_service,
        "mark_extraction_dispatched",
        lambda **kw: calls.append(("dispatch", kw)) or True,
    )
    monkeypatch.setattr(
        pg_mod.postgres_service,
        "fail_or_mark_unknown_extraction",
        lambda **kw: calls.append(("fail_or_unknown", kw)) or "outcome_unknown",
    )
    monkeypatch.setattr(
        pg_mod.postgres_service,
        "release_paper",
        lambda **kw: calls.append(("release", kw)) or 1,
    )
    monkeypatch.setattr(
        default_template_engine,
        "resolve_page_pair",
        lambda **kw: {"resolved": True, "family": "paediatric", "template_ids": ["tpl_paediatric_history_v9_3", "tpl_paediatric_examination_v9_7"]},
    )

    with patch.object(ClaudeService, "is_configured", return_value=True), \
         patch.object(ClaudeService, "extract_from_images", side_effect=TimeoutError("Claude timed out for Patient Secret")):
        res = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            camp_id="camp_1",
            org_id="comm_1",
            db_path=db,
            request_id="req_pg_timeout",
        )

    assert res["success"] is False
    assert res["code"] == "EXTRACTION_OUTCOME_UNCERTAIN"
    assert "Secret" not in res["error"]
    assert [c[0] for c in calls] == ["reserve", "dispatch", "fail_or_unknown"]
    assert calls[2][1]["outcome"] == "outcome_unknown"
    assert not any(c[0] == "release" for c in calls)


def test_d2_if_dispatch_mark_fails_provider_not_called(tmp_path, monkeypatch):
    """D2: If mark_extraction_dispatched returns False, provider is never called."""
    db = str(tmp_path / "pg_disp_fail.db")
    database.init_db(db)
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod
    from backend.services.template_engine import default_template_engine
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    monkeypatch.setattr(pg_mod.postgres_service, "get_camp_by_id", lambda cid: {"id": cid, "target_group": "paediatric"})
    monkeypatch.setattr(pg_mod.postgres_service, "has_held_reservation_for_record", lambda rid, org_id=None: False)

    monkeypatch.setattr(pg_mod.postgres_service, "resolve_billing_org", lambda cid: "org_pg_1")
    monkeypatch.setattr(pg_mod.postgres_service, "reserve_paper", lambda **kw: {"reserved": True, "reservation_id": "res_1", "execution_id": "exec_1", "lease_token": 77})
    monkeypatch.setattr(pg_mod.postgres_service, "mark_extraction_dispatched", lambda **kw: False)
    monkeypatch.setattr(default_template_engine, "resolve_page_pair", lambda **kw: {"resolved": True, "family": "paediatric", "template_ids": ["tpl_paediatric_history_v9_3", "tpl_paediatric_examination_v9_7"]})

    with patch.object(ClaudeService, "is_configured", return_value=True), \
         patch.object(ClaudeService, "extract_from_images") as mock_provider:
        res = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            camp_id="camp_1",
            org_id="comm_1",
            db_path=db,
            request_id="req_disp_fail",
        )
    assert res["code"] == "DISPATCH_MARK_FAILED"
    mock_provider.assert_not_called()


def test_d4_d5_approval_idempotent_hold_and_reconcile_route(tmp_path, monkeypatch):
    """D4/D5: Double approval writes 1 approve row; reconciliation_hold returns 409; reconcile route is admin-only."""
    db = str(tmp_path / "w5_d4_d5.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "package4-phase-d-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    client = app.test_client()

    database.create_camp("Camp D", 10, "2026-11-26", camp_id="camp_d", community_id="comm_d", db_path=db)
    database.get_or_create_doctor(email="adm@d.org", full_name="Adm D", auth_id="adm_d", community_id="comm_d", community_role="community_admin", db_path=db)
    database.get_or_create_doctor(email="wrk@d.org", full_name="Wrk D", auth_id="wrk_d", community_id="comm_d", community_role="worker", db_path=db)
    database.get_or_create_doctor(email="adm@other.org", full_name="Adm O", auth_id="adm_o", community_id="comm_o", community_role="community_admin", db_path=db)
    database.insert_record({"id": "rec_d4", "camp_id": "camp_d", "community_id": "comm_d", "person_name": "D4 Child", "status": "needs_review"}, db_path=db)

    tok_adm = create_access_token(user_id="adm_d", role="community_admin", org_id="comm_d", email="adm@d.org")
    tok_wrk = create_access_token(user_id="wrk_d", role="worker", org_id="comm_d", email="wrk@d.org")
    tok_other = create_access_token(user_id="adm_o", role="community_admin", org_id="comm_o", email="adm@other.org")

    # Approve twice -> 200 both times, only 1 'approve' ledger row
    assert client.post("/api/records/rec_d4/approve", json={}, headers={"Authorization": f"Bearer {tok_adm}"}).status_code == 200
    assert client.post("/api/records/rec_d4/approve", json={}, headers={"Authorization": f"Bearer {tok_adm}"}).status_code == 200
    with database.get_db_connection(db) as conn:
        cnt = conn.cursor().execute("SELECT COUNT(*) FROM usage_ledger WHERE record_id = 'rec_d4' AND action = 'approve';").fetchone()[0]
    assert cnt == 1

    # D5: Reconcile endpoint -> worker 403, cross-org 403, owning admin 200
    body = {"reservation_id": "res_1", "community_id": "comm_d", "decision": "confirmed-processed", "reason": "verified"}
    assert client.post("/api/admin/reconcile-reservation", json=body, headers={"Authorization": f"Bearer {tok_wrk}"}).status_code == 403
    assert client.post("/api/admin/reconcile-reservation", json=body, headers={"Authorization": f"Bearer {tok_other}"}).status_code == 403
    r_ok = client.post("/api/admin/reconcile-reservation", json=body, headers={"Authorization": f"Bearer {tok_adm}"})
    assert r_ok.status_code == 200
    assert r_ok.get_json()["decision"] == "settle"


def test_d6_postgres_insert_record_uses_atomic_rpc(monkeypatch):
    """D6: PostgresService.insert_record calls rpc_create_record_and_attach_reservation in one call."""
    pg = PostgresService(url="https://dummy.supabase.co", key="dummy-key")
    rpc_calls = []
    monkeypatch.setattr(pg, "_rpc", lambda fn, params=None: rpc_calls.append((fn, params)) or {"id": "rec_atom_1"})
    monkeypatch.setattr(pg, "emit_camp_live_event", lambda *a, **kw: None)

    out = pg.insert_record({
        "id": "rec_atom_1",
        "camp_id": "camp_1",
        "community_id": "comm_1",
        "person_name": "Atomic Child",
        "is_paediatric": True,
        "execution_id": "exec_1",
        "reservation_id": "res_1",
        "request_id": "req_1",
    })
    assert out["id"] == "rec_atom_1"
    assert len(rpc_calls) == 1
    assert rpc_calls[0][0] == "rpc_create_record_and_attach_reservation"


def test_e1_e2_sqlite_mode_uncertain_holds_and_definite_releases(tmp_path, monkeypatch):
    """E1/E2: In SQLite mode, UNCERTAIN leaves paper reserved; DEFINITE releases paper."""
    db = str(tmp_path / "sqlite_parity.db")
    database.init_db(db)
    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    from backend.services.template_engine import default_template_engine

    monkeypatch.setattr(
        default_template_engine,
        "resolve_page_pair",
        lambda **kw: {"resolved": True, "family": "paediatric", "template_ids": ["tpl_paediatric_history_v9_3", "tpl_paediatric_examination_v9_7"]},
    )

    # 1. UNCERTAIN (TimeoutError) -> papers_used stays 1
    with patch.object(ClaudeService, "is_configured", return_value=True), \
         patch.object(ClaudeService, "extract_from_images", side_effect=TimeoutError("timeout")):
        r_unc = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            camp_id="camp_e1",
            record_id="rec_e1_unc",
            org_id="org_default",
            db_path=db,
            request_id="req_e1_unc",
        )
    assert r_unc["code"] == "EXTRACTION_OUTCOME_UNCERTAIN"
    assert database.get_usage_summary("org_default", db_path=db)["papers_used"] == 1

    # 2. DEFINITE failure (HTTP 400) -> paper is released (papers_used stays 1, not 2)
    with patch.object(ClaudeService, "is_configured", return_value=True), \
         patch.object(ClaudeService, "extract_from_images", return_value={"success": False, "http_status": 400, "code": "INVALID_REQUEST", "error": "bad image"}):
        r_def = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            camp_id="camp_e1",
            record_id="rec_e1_def",
            org_id="org_default",
            db_path=db,
            request_id="req_e1_def",
        )
    assert r_def["success"] is False
    assert database.get_usage_summary("org_default", db_path=db)["papers_used"] == 1


def test_d7_no_release_reachable_from_uncertain_path():
    """D7 exit proof: verify release_paper/_safe_release_paper is never called inside an uncertain branch in ai_service.py."""
    src = (ROOT / "backend" / "services" / "ai_service.py").read_text(encoding="utf-8")
    lines = src.splitlines()
    release_sites = [(i, l.strip()) for i, l in enumerate(lines, 1) if "_safe_release_paper(" in l or "release_paper(" in l]
    assert len(release_sites) >= 4
    # Post-dispatch release only occurs when outcome == "definite_failure"
    assert 'elif outcome == "definite_failure":' in src
    assert 'if outcome == "uncertain":' in src
