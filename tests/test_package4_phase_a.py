"""Package 4 Phase A tests: A1 (worker replay ownership), A2 (community_id resolution), A3 (DEFECT-INV-01)."""

import uuid
import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


def _setup_app(tmp_path, monkeypatch, app_env):
    db = str(tmp_path / f"p4_a_{app_env}.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "package4-phase-a-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-dummy")
    monkeypatch.setenv("APP_ENV", "testing" if app_env == "production" else app_env)
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    monkeypatch.setenv("APP_ENV", app_env)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    return app, app.test_client(), db


def test_a1_idempotent_replay_ownership_rules(tmp_path, monkeypatch):
    """A1: Admin replays same-community record (200); owning worker replays (200); other worker gets 409."""
    _, client, db = _setup_app(tmp_path, monkeypatch, "development")
    database.create_camp("Camp A", 20, "2026-11-26", camp_id="camp_a", community_id="comm_a", db_path=db)
    database.get_or_create_doctor(email="adm@a.org", full_name="Admin", auth_id="adm_a", community_id="comm_a", community_role="community_admin", db_path=db)
    database.get_or_create_doctor(email="w1@a.org", full_name="W1", auth_id="wrk_1", community_id="comm_a", community_role="worker", db_path=db)
    database.get_or_create_doctor(email="w2@a.org", full_name="W2", auth_id="wrk_2", community_id="comm_a", community_role="worker", db_path=db)

    tok_adm = create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm@a.org")
    tok_w1 = create_access_token(user_id="wrk_1", role="worker", org_id="comm_a", email="w1@a.org")
    tok_w2 = create_access_token(user_id="wrk_2", role="worker", org_id="comm_a", email="w2@a.org")

    rec_id = str(uuid.uuid4())
    r_create = client.post(
        "/api/records",
        json={"id": rec_id, "camp_id": "camp_a", "person_name": "SECRET_W1_CHILD", "age": 8},
        headers={"Authorization": f"Bearer {tok_w1}"},
    )
    assert r_create.status_code == 201

    # Owning worker replays -> 200
    r_w1 = client.post(
        "/api/records",
        json={"id": rec_id, "camp_id": "camp_a", "person_name": "SECRET_W1_CHILD", "age": 8},
        headers={"Authorization": f"Bearer {tok_w1}"},
    )
    assert r_w1.status_code == 200
    assert r_w1.get_json().get("idempotent_replay") is True

    # Other worker in same community -> 409 generic (no PHI)
    r_w2 = client.post(
        "/api/records",
        json={"id": rec_id, "camp_id": "camp_a", "person_name": "Other", "age": 8},
        headers={"Authorization": f"Bearer {tok_w2}"},
    )
    assert r_w2.status_code == 409
    assert "SECRET_W1_CHILD" not in r_w2.get_data(as_text=True)

    # Community admin in same community -> 200 replay
    r_adm = client.post(
        "/api/records",
        json={"id": rec_id, "camp_id": "camp_a", "person_name": "Other", "age": 8},
        headers={"Authorization": f"Bearer {tok_adm}"},
    )
    assert r_adm.status_code == 200
    assert r_adm.get_json().get("idempotent_replay") is True


@pytest.mark.parametrize("app_env", ["development", "production"])
def test_a2_implicit_community_one_several_zero(tmp_path, monkeypatch, app_env):
    """A2: Omitted community_id uses single real community, returns 400 COMMUNITY_REQUIRED if >1, 403 if 0."""
    _, client, db = _setup_app(tmp_path, monkeypatch, app_env)

    # 0 communities -> 403 MISSING_TENANT_IDENTITY
    tok_zero = create_access_token(user_id="u_zero", role="community_admin", org_id="", email="zero@t.org")
    for ep, body in (("/api/records", {"person_name": "P0"}), ("/api/students", {"full_name": "S0", "school_name": "Test School"})):
        r0 = client.post(ep, json=body, headers={"Authorization": f"Bearer {tok_zero}"})
        assert r0.status_code == 403
        assert r0.get_json().get("code") == "MISSING_TENANT_IDENTITY"

    # 1 real community (even in development where dev extra comms exist) -> uses comm_one deterministically
    database.get_or_create_doctor(email="one@t.org", full_name="One", auth_id="u_one", community_id="comm_one", community_role="community_admin", db_path=db)
    tok_one = create_access_token(user_id="u_one", role="community_admin", org_id="comm_one", email="one@t.org")
    r_rec1 = client.post("/api/records", json={"person_name": "P1"}, headers={"Authorization": f"Bearer {tok_one}"})
    r_stu1 = client.post("/api/students", json={"full_name": "S1", "school_name": "Test School"}, headers={"Authorization": f"Bearer {tok_one}"})
    assert r_rec1.status_code == 201 and r_rec1.get_json()["community_id"] == "comm_one"
    assert r_stu1.status_code == 201 and r_stu1.get_json()["community_id"] == "comm_one"

    # >1 real communities -> 400 COMMUNITY_REQUIRED
    database.get_or_create_doctor(email="multi@t.org", full_name="M", auth_id="u_multi", community_id="comm_m1", community_role="community_admin", db_path=db)
    with database.get_db_connection(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO communities (id, name, code, creator_name, creator_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("comm_m2", "Comm M2", "M2CODE", "M", "multi@t.org", "2026-11-26"),
        )
        conn.commit()
    tok_multi = create_access_token(user_id="u_multi", role="community_admin", org_id="comm_m1", email="multi@t.org")
    for ep, body in (("/api/records", {"person_name": "PM"}), ("/api/students", {"full_name": "SM", "school_name": "Test School"})):
        rm = client.post(ep, json=body, headers={"Authorization": f"Bearer {tok_multi}"})
        assert rm.status_code == 400
        assert rm.get_json().get("code") == "COMMUNITY_REQUIRED"


def test_a3_invite_privileged_role_blocked_before_supabase(tmp_path, monkeypatch):
    """A3 (DEFECT-INV-01): Privileged roles return 403 PRIVILEGED_ROLE_PROHIBITED before any Supabase call."""
    app, client, db = _setup_app(tmp_path, monkeypatch, "development")
    app.config["SUPABASE_ENABLED"] = True
    database.get_or_create_doctor(email="adm@a3.org", full_name="A3", auth_id="adm_a3", community_id="comm_a3", community_role="community_admin", db_path=db)
    tok = create_access_token(user_id="adm_a3", role="community_admin", org_id="comm_a3", email="adm@a3.org")

    for bad_role in ("community_admin", "super_admin", "admin"):
        res = client.post("/api/community/invites", json={"community_id": "comm_a3", "role": bad_role}, headers={"Authorization": f"Bearer {tok}"})
        assert res.status_code == 403
        assert res.get_json().get("code") == "PRIVILEGED_ROLE_PROHIBITED"
