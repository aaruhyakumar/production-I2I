"""Wrap-up 4 Phase A tests: access-control fixes A1-A4."""

import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


@pytest.fixture
def phase_a_env(tmp_path, monkeypatch):
    db = str(tmp_path / "w4_phase_a.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "wrapup4-phase-a-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.create_camp("Camp A", 20, "2026-11-26", camp_id="camp_a", community_id="comm_a", db_path=db)
    database.create_camp("Camp B", 20, "2026-11-26", camp_id="camp_b", community_id="comm_b", db_path=db)

    database.get_or_create_doctor(
        email="adm_a@a.org", full_name="Admin A", auth_id="adm_a",
        community_id="comm_a", community_role="community_admin", db_path=db,
    )
    doc_wa = database.get_or_create_doctor(
        email="wrk_a@a.org", full_name="Worker A", auth_id="wrk_a",
        community_id="comm_a", community_role="worker", db_path=db,
    )
    database.get_or_create_doctor(
        email="adm_b@b.org", full_name="Admin B", auth_id="adm_b",
        community_id="comm_b", community_role="community_admin", db_path=db,
    )
    database.get_or_create_doctor(
        email="wrk_b@b.org", full_name="Worker B", auth_id="wrk_b",
        community_id="comm_b", community_role="worker", db_path=db,
    )

    database.insert_record(
        {"id": "rec_a_wa", "camp_id": "camp_a", "community_id": "comm_a", "person_name": "PA1", "scanned_by": "wrk_a", "status": "needs_review"},
        db_path=db,
    )
    database.insert_record(
        {"id": "rec_a_adm", "camp_id": "camp_a", "community_id": "comm_a", "person_name": "PA2", "scanned_by": "adm_a", "status": "needs_review"},
        db_path=db,
    )
    database.insert_record(
        {"id": "rec_b_wb", "camp_id": "camp_b", "community_id": "comm_b", "person_name": "PB1", "scanned_by": "wrk_b", "status": "needs_review"},
        db_path=db,
    )

    tokens = {
        "adm_a": create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm_a@a.org"),
        "wrk_a": create_access_token(user_id="wrk_a", role="worker", org_id="comm_a", email="wrk_a@a.org"),
        "adm_b": create_access_token(user_id="adm_b", role="community_admin", org_id="comm_b", email="adm_b@b.org"),
        "wrk_b": create_access_token(user_id="wrk_b", role="worker", org_id="comm_b", email="wrk_b@b.org"),
    }
    return app, app.test_client(), db, tokens, doc_wa


@pytest.mark.parametrize("prefix", ["members", "memberships"])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a1_membership_approve_reject_access_control(phase_a_env, prefix, action):
    """A1 (DEFECT-RM-02): approve/reject requires community_admin first, same community, no self-review, 404 unknown."""
    _, client, _, tokens, doc_wa = phase_a_env
    target_id = doc_wa["id"]

    # Worker denied first (COMMUNITY_ADMIN_REQUIRED)
    r_wrk = client.post(f"/api/community/{prefix}/{target_id}/{action}", headers={"Authorization": f"Bearer {tokens['wrk_a']}"})
    assert r_wrk.status_code == 403
    assert r_wrk.get_json().get("code") == "COMMUNITY_ADMIN_REQUIRED"

    # Admin of another community denied
    r_cross = client.post(f"/api/community/{prefix}/{target_id}/{action}", headers={"Authorization": f"Bearer {tokens['adm_b']}"})
    assert r_cross.status_code == 403

    # Self-approval/rejection denied
    r_self = client.post(f"/api/community/{prefix}/adm_a/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
    assert r_self.status_code == 403
    assert r_self.get_json().get("code") == "SELF_REVIEW_PROHIBITED"

    # Unknown id -> 404
    r_unk = client.post(f"/api/community/{prefix}/nonexistent_mem/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
    assert r_unk.status_code == 404

    # Admin same community allowed
    r_ok = client.post(f"/api/community/{prefix}/{target_id}/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
    assert r_ok.status_code == 200


@pytest.mark.parametrize("action", ["lock", "unlock"])
def test_a3_record_lock_unlock_access_control(phase_a_env, action):
    """A3 (DEFECT-RM-03): /api/records/<id>/lock and /unlock enforce community isolation and worker ownership."""
    _, client, _, tokens, _ = phase_a_env

    # Same community admin allowed
    r_adm = client.post(f"/api/records/rec_a_adm/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
    assert r_adm.status_code == 200

    # Cross-community denied for both roles
    assert client.post(f"/api/records/rec_b_wb/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"}).status_code == 403
    assert client.post(f"/api/records/rec_b_wb/{action}", headers={"Authorization": f"Bearer {tokens['wrk_a']}"}).status_code == 403

    # Worker own record allowed; another user's record in same community denied
    assert client.post(f"/api/records/rec_a_wa/{action}", headers={"Authorization": f"Bearer {tokens['wrk_a']}"}).status_code == 200
    assert client.post(f"/api/records/rec_a_adm/{action}", headers={"Authorization": f"Bearer {tokens['wrk_a']}"}).status_code == 403


def test_a4_sync_supabase_requires_community_admin(phase_a_env):
    """A4 (DEFECT-RM-04): POST /api/sync/supabase requires community_admin."""
    _, client, _, tokens, _ = phase_a_env
    r_wrk = client.post("/api/sync/supabase", headers={"Authorization": f"Bearer {tokens['wrk_a']}"})
    assert r_wrk.status_code == 403
    assert r_wrk.get_json().get("code") == "COMMUNITY_ADMIN_REQUIRED"

    r_adm = client.post("/api/sync/supabase", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
    assert r_adm.status_code in (200, 400)
