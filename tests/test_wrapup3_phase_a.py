"""Phase A tests for Wrap-up 3 (A1, A2, A3, A4)."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token
from backend.services.paediatric_screening import classify_paediatric, evaluate_paediatric_record
from backend.services.supabase_service import SupabaseService


@pytest.fixture
def phase_a_app(tmp_path, monkeypatch):
    db_file = str(tmp_path / "wrapup3_a.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("JWT_SECRET", "wrapup3-phase-a-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db_file)
    app = create_app(db_path=db_file)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    return app, app.test_client(), db_file


def test_a1_supabase_authenticated_role_resolution(phase_a_app, monkeypatch):
    """A1: JWT with role='authenticated' and no SQLite doctors row resolves role from active Supabase membership."""
    app, client, db_file = phase_a_app
    database.create_camp("Camp A1", 20, "2026-11-26", camp_id="camp_a1", community_id="comm_a1", db_path=db_file)

    app.config["SUPABASE_ENABLED"] = True
    monkeypatch.setattr(SupabaseService, "is_available", lambda self: True)

    # 1. Active Supabase membership (community_admin) with no SQLite row -> allowed (200)
    with patch.object(
        SupabaseService,
        "get_user_community_memberships",
        return_value=[{"community_id": "comm_a1", "status": "active", "role": "community_admin"}],
    ):
        tok = create_access_token(user_id="sb_user_no_sqlite", role="authenticated", email="sb_admin@a1.org")
        res = client.get("/api/records", headers={"Authorization": f"Bearer {tok}"})
        assert res.status_code == 200

    # 2. Pending / rejected / inactive -> 403
    for status in ("pending", "rejected", "inactive"):
        with patch.object(
            SupabaseService,
            "get_user_community_memberships",
            return_value=[{"community_id": "comm_a1", "status": status, "role": "community_admin"}],
        ):
            tok = create_access_token(user_id=f"sb_{status}", role="authenticated", email=f"{status}@a1.org")
            res = client.get("/api/records", headers={"Authorization": f"Bearer {tok}"})
            assert res.status_code == 403

    # 3. Lookup exception -> g.user_role stays None (403)
    def _boom(*a, **kw):
        raise RuntimeError("supabase error")

    with patch.object(SupabaseService, "get_user_community_memberships", side_effect=_boom):
        tok = create_access_token(user_id="sb_boom", role="authenticated", email="boom@a1.org")
        res = client.get("/api/records", headers={"Authorization": f"Bearer {tok}"})
        assert res.status_code == 403

    # 4. SQLite-only user unchanged -> 200
    app.config["SUPABASE_ENABLED"] = False
    database.get_or_create_doctor(
        email="sqlite_only@a1.org",
        full_name="SQLite Only",
        auth_id="sqlite_only_uid",
        community_id="comm_a1",
        community_role="worker",
        db_path=db_file,
    )
    tok_sq = create_access_token(user_id="sqlite_only_uid", role="authenticated", email="sqlite_only@a1.org")
    assert client.get("/api/records", headers={"Authorization": f"Bearer {tok_sq}"}).status_code == 200


def test_a2_community_members_requires_community_admin(phase_a_app):
    """A2: GET /api/community/members requires community_admin first (403 for worker, 403 for other community)."""
    _, client, db_file = phase_a_app
    database.get_or_create_doctor(email="adm@a2.org", full_name="Adm", auth_id="adm_a2", community_id="comm_a2", community_role="community_admin", db_path=db_file)
    database.get_or_create_doctor(email="wrk@a2.org", full_name="Wrk", auth_id="wrk_a2", community_id="comm_a2", community_role="worker", db_path=db_file)

    tok_adm = create_access_token(user_id="adm_a2", role="community_admin", org_id="comm_a2", email="adm@a2.org")
    tok_wrk = create_access_token(user_id="wrk_a2", role="worker", org_id="comm_a2", email="wrk@a2.org")

    # Worker -> 403 (even without community_id)
    r_wrk = client.get("/api/community/members", headers={"Authorization": f"Bearer {tok_wrk}"})
    assert r_wrk.status_code == 403
    assert r_wrk.get_json().get("code") == "COMMUNITY_ADMIN_REQUIRED"

    # Admin own community -> 200
    r_adm = client.get("/api/community/members?community_id=comm_a2", headers={"Authorization": f"Bearer {tok_adm}"})
    assert r_adm.status_code == 200

    # Admin other community -> 403
    r_other = client.get("/api/community/members?community_id=comm_other_99", headers={"Authorization": f"Bearer {tok_adm}"})
    assert r_other.status_code == 403


def test_a3_demo_mode_forbidden_in_staging_and_production(tmp_path, monkeypatch):
    """A3: create_app refuses to start when APP_ENV is staging/production and DEMO_MODE=1."""
    db_file = str(tmp_path / "a3_guard.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("JWT_SECRET", "wrapup3-a3-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy_key")
    monkeypatch.setenv("DEMO_MODE", "1")

    for env_name in ("production", "staging"):
        monkeypatch.setenv("APP_ENV", env_name)
        if env_name == "staging":
            monkeypatch.setenv("SUPABASE_JWT_SECRET", "wrapup3-a3-staging-jwt-secret-at-least-32-bytes")
        with pytest.raises(RuntimeError, match="DEMO_MODE=1 is forbidden"):
            create_app(db_path=db_file)


def test_a4_missing_age_screening_status_and_ui_banner():
    """A4: screening_status & screening_reasons are purely additive and UI includes missing-age banner."""
    res_inc = evaluate_paediatric_record({"person_name": ["A", 0.99], "dob": ["08/07/2013", 0.99], "spinal_caliper_atr": ["5", 0.95]})
    assert res_inc["screening_status"] == "incomplete"
    assert "age_unknown" in res_inc["screening_reasons"]
    # Existing fields and ATR alert unchanged
    assert res_inc["is_paediatric"] is False
    assert res_inc["atr_classification"]["alert_triggered"] is True
    assert res_inc["paediatric_bmi_classification"]["category"] == "Unknown"

    res_cmp = classify_paediatric({"age": ["10", 0.99], "gender": ["F", 0.99], "height": ["140", 0.99], "weight": ["35", 0.99]})
    assert res_cmp["screening_status"] == "complete"
    assert res_cmp["screening_reasons"] == []
    assert res_cmp["is_paediatric"] is True

    html = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "Age unknown - paediatric BMI and BP centile screening was NOT performed. Enter Age or Exam Date." in html
