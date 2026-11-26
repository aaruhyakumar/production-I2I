"""Package 4b Phase 3 tests: held-reservation lifecycle (3.1-3.4) in SQLite and mocked PG modes."""

from pathlib import Path
from unittest.mock import patch
import pytest

from backend import app as app_module
from backend import database
from backend.services import ai_service
from backend.services.auth_service import create_access_token
from backend.services.claude_service import ClaudeService


def _jpeg_bytes() -> bytes:
    return b"\xFF\xD8\xFF\xE0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xFF\xD9"


def _setup_app(tmp_path, monkeypatch):
    db = str(tmp_path / "p4b_p3.db")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    database.init_db(db)
    app = app_module.create_app(db_path=db, database_backend="sqlite")
    app.config["TESTING"] = True
    return app, app.test_client(), db


def test_31_retry_blocked_after_uncertain_sqlite_and_pg(tmp_path, monkeypatch):
    """3.1: After UNCERTAIN extraction, retrying same record_id returns 409 EXTRACTION_PENDING_RECONCILIATION in SQLite and PG modes."""
    db = str(tmp_path / "retry_p3.db")
    database.init_db(db)
    database.get_or_create_org(org_id="comm_1", db_path=db)

    from backend.services.template_engine import default_template_engine
    monkeypatch.setattr(
        default_template_engine,
        "resolve_page_pair",
        lambda **kw: {"resolved": True, "family": "paediatric", "template_ids": ["tpl_paediatric_history_v9_3", "tpl_paediatric_examination_v9_7"]},
    )

    with patch.object(ClaudeService, "is_configured", return_value=True), \
         patch.object(ClaudeService, "extract_from_images", side_effect=TimeoutError("timeout")):
        r1 = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            record_id="rec_hold_1",
            camp_id=None,
            org_id="comm_1",
            db_path=db,
            request_id="req_h1",
        )
    assert r1["http_status"] == 502
    assert r1["code"] == "EXTRACTION_OUTCOME_UNCERTAIN"
    # 3.4: Safe user message
    assert "do not rescan blindly" in r1["error"].lower()
    assert "administrator" in r1["error"].lower()
    assert "Traceback" not in r1["error"]

    # Retry same record_id in SQLite mode -> blocked 409 without calling provider
    with patch.object(ClaudeService, "extract_from_images") as mock_prov:
        r2 = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            record_id="rec_hold_1",
            camp_id=None,
            org_id="comm_1",
            db_path=db,
            request_id="req_h2",
        )
    assert r2["http_status"] == 409
    assert r2["code"] == "EXTRACTION_PENDING_RECONCILIATION"
    mock_prov.assert_not_called()

    # PG mode retry blocked 409 when has_held_reservation_for_record is True
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    monkeypatch.setattr(pg_mod.postgres_service, "resolve_billing_org", lambda cid: "org_pg_1")
    monkeypatch.setattr(pg_mod.postgres_service, "has_held_reservation_for_record", lambda rid, org_id=None: rid == "rec_hold_pg")
    with patch.object(ClaudeService, "extract_from_images") as mock_prov_pg:
        r3 = ai_service.extract(
            student_form_bytes=_jpeg_bytes(),
            health_assessment_bytes=_jpeg_bytes(),
            record_id="rec_hold_pg",
            camp_id=None,
            org_id="comm_1",
            db_path=db,
            request_id="req_h3",
        )
    assert r3["http_status"] == 409
    assert r3["code"] == "EXTRACTION_PENDING_RECONCILIATION"
    mock_prov_pg.assert_not_called()


def test_32_held_reservations_admin_listing_and_cross_org(tmp_path, monkeypatch):
    """3.2: GET /api/admin/held-reservations is admin-only, org-scoped, and returns no PHI."""
    _, client, db = _setup_app(tmp_path, monkeypatch)
    database.get_or_create_doctor(email="adm@c1.org", full_name="Adm", auth_id="u_adm", community_id="comm_1", community_role="community_admin", db_path=db)
    database.get_or_create_doctor(email="wrk@c1.org", full_name="Wrk", auth_id="u_wrk", community_id="comm_1", community_role="worker", db_path=db)
    database.log_usage_ledger(org_id="comm_1", record_id="rec_c1", action="uncertain_hold", db_path=db)
    database.log_usage_ledger(org_id="comm_other", record_id="rec_c2", action="uncertain_hold", db_path=db)

    tok_adm = create_access_token(user_id="u_adm", role="community_admin", org_id="comm_1", email="adm@c1.org")
    tok_wrk = create_access_token(user_id="u_wrk", role="worker", org_id="comm_1", email="wrk@c1.org")

    assert client.get("/api/admin/held-reservations", headers={"Authorization": f"Bearer {tok_wrk}"}).status_code == 403
    assert client.get("/api/admin/held-reservations?community_id=comm_other", headers={"Authorization": f"Bearer {tok_adm}"}).status_code == 403

    r = client.get("/api/admin/held-reservations?community_id=comm_1", headers={"Authorization": f"Bearer {tok_adm}"})
    assert r.status_code == 200
    items = r.get_json()["held_reservations"]
    assert len(items) == 1
    assert items[0]["record_id"] == "rec_c1"
    assert items[0]["state"] == "outcome_unknown"
    assert "person_name" not in items[0]
    assert "student_name" not in items[0]


def test_33_sqlite_expiry_skips_held_and_reconcile_route_works(tmp_path, monkeypatch):
    """3.3: release_expired_reservations skips uncertain_hold; SQLite reconcile updates quota and ledger."""
    _, client, db = _setup_app(tmp_path, monkeypatch)
    database.get_or_create_org(org_id="comm_s1", db_path=db)
    database.get_or_create_doctor(email="adm@s1.org", full_name="Adm", auth_id="u_adm_s1", community_id="comm_s1", community_role="community_admin", db_path=db)
    tok_adm = create_access_token(user_id="u_adm_s1", role="community_admin", org_id="comm_s1", email="adm@s1.org")

    ok, _, _ = database.reserve_paper(org_id="comm_s1", record_id="rec_old_hold", db_path=db)
    assert ok is True
    database.log_usage_ledger(org_id="comm_s1", record_id="rec_old_hold", action="uncertain_hold", db_path=db)

    # Backdate reserve + uncertain_hold by 30 days
    with database.get_db_connection(db) as conn:
        conn.execute("UPDATE usage_ledger SET created_at = '2026-01-01T00:00:00+00:00' WHERE record_id = 'rec_old_hold';")
        conn.commit()

    released = database.release_expired_reservations(expiry_days=7, db_path=db)
    assert released == 0
    assert database.get_usage_summary(org_id="comm_s1", db_path=db)["papers_used"] == 1

    # Admin reconciles as confirmed-not-processed -> releases paper and records who/when
    rec_res = client.post(
        "/api/admin/reconcile-reservation",
        json={"reservation_id": "rec_old_hold", "community_id": "comm_s1", "decision": "confirmed-not-processed", "reason": "verified_not_billed"},
        headers={"Authorization": f"Bearer {tok_adm}"},
    )
    assert rec_res.status_code == 200
    assert rec_res.get_json()["status"] == "reconciled_released"
    assert database.get_usage_summary(org_id="comm_s1", db_path=db)["papers_used"] == 0
    assert database.has_held_reservation("rec_old_hold", org_id="comm_s1", db_path=db) is False


def test_34_frontend_safe_message_and_reconcile_ui_present():
    """3.4: Frontend has safe uncertain message (no PHI/traceback) and held-reservations UI."""
    app_js = Path("frontend/js/app.js").read_text(encoding="utf-8")
    index_html = Path("frontend/index.html").read_text(encoding="utf-8")
    assert "EXTRACTION_OUTCOME_UNCERTAIN" in app_js
    assert "do not rescan blindly" in app_js.lower()
    assert "admin-held-reservations-card" in index_html
    assert "reconcileHeldReservation" in app_js
