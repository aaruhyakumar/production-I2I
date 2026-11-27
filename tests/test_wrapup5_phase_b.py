"""Wrap-up 5 Phase B tests: PostgreSQL/Supabase-mode parity (B1, B2, B3)."""

from unittest.mock import MagicMock, patch
import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token
from backend.services.supabase_service import SupabaseService


@pytest.fixture
def w5_b_env(tmp_path, monkeypatch):
    db = str(tmp_path / "w5_b.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "wrapup5-phase-b-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.get_or_create_doctor(
        email="adm_a@b.org", full_name="Admin A", auth_id="adm_a",
        community_id="comm_a", community_role="community_admin", db_path=db,
    )
    database.get_or_create_doctor(
        email="wrk_a@b.org", full_name="Worker A", auth_id="wrk_a",
        community_id="comm_a", community_role="worker", db_path=db,
    )
    database.get_or_create_doctor(
        email="adm_b@b.org", full_name="Admin B", auth_id="adm_b",
        community_id="comm_b", community_role="community_admin", db_path=db,
    )
    tokens = {
        "adm_a": create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm_a@b.org"),
        "wrk_a": create_access_token(user_id="wrk_a", role="worker", org_id="comm_a", email="wrk_a@b.org"),
        "adm_b": create_access_token(user_id="adm_b", role="community_admin", org_id="comm_b", email="adm_b@b.org"),
    }
    return app, app.test_client(), db, tokens


@pytest.mark.parametrize("prefix", ["members", "memberships"])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_b1_supabase_mode_membership_review_parity(w5_b_env, monkeypatch, prefix, action):
    """B1: In Supabase mode, approve/reject enforces admin-first, self-approval ban, and cross-community isolation."""
    app, client, _, tokens = w5_b_env
    app.config["SUPABASE_ENABLED"] = True
    monkeypatch.setattr(SupabaseService, "is_available", lambda self: True)

    target_mem = {"id": "mem_target_1", "user_id": "target_user", "community_id": "comm_a", "status": "pending"}
    self_mem = {"id": "mem_self_1", "user_id": "adm_a", "community_id": "comm_a", "status": "pending"}

    def _memberships_for(uid, active_only=True):
        if uid == "adm_a":
            return [{"community_id": "comm_a", "role": "community_admin", "status": "active"}]
        if uid == "wrk_a":
            return [{"community_id": "comm_a", "role": "worker", "status": "active"}]
        if uid == "adm_b":
            return [{"community_id": "comm_b", "role": "community_admin", "status": "active"}]
        return []

    with patch.object(SupabaseService, "get_user_community_memberships", side_effect=_memberships_for), \
         patch.object(SupabaseService, "get_membership_by_id", side_effect=lambda mid: self_mem if mid == "mem_self_1" else target_mem), \
         patch.object(SupabaseService, "admin_review_membership", return_value={"success": True, "data": {"status": "active", "community_id": "comm_a"}}) as mock_rpc:

        # 1. Worker denied first
        r_wrk = client.post(f"/api/community/{prefix}/mem_target_1/{action}", headers={"Authorization": f"Bearer {tokens['wrk_a']}"})
        assert r_wrk.status_code == 403
        assert r_wrk.get_json().get("code") == "COMMUNITY_ADMIN_REQUIRED"

        # 2. Admin of another community denied
        r_cross = client.post(f"/api/community/{prefix}/mem_target_1/{action}", headers={"Authorization": f"Bearer {tokens['adm_b']}"})
        assert r_cross.status_code == 403
        assert r_cross.get_json().get("code") == "COMMUNITY_ACCESS_DENIED"

        # 3. Self-approval/rejection denied
        r_self = client.post(f"/api/community/{prefix}/mem_self_1/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
        assert r_self.status_code == 403
        assert r_self.get_json().get("code") == "SELF_REVIEW_PROHIBITED"

        # 4. Admin same community allowed
        r_ok = client.post(f"/api/community/{prefix}/mem_target_1/{action}", headers={"Authorization": f"Bearer {tokens['adm_a']}"})
        assert r_ok.status_code == 200
        assert mock_rpc.call_count == 1


def test_b2_put_record_postgresql_mode_recomputes_and_clears_age(w5_b_env, monkeypatch):
    """B2: In PostgreSQL mode, PUT /api/records/<id> passes recomputed paediatric_screening, paediatric_alerts, and explicit age=None."""
    _, client, _, tokens = w5_b_env
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")

    existing_rec = {
        "id": "rec_pg_1",
        "camp_id": "camp_pg_1",
        "community_id": "comm_a",
        "person_name": "PG Child",
        "age": 8,
        "gender": "Female",
        "height": "125",
        "weight": "25",
        "blood_pressure": "90/55",
        "is_paediatric": True,
        "target_group": "paediatric",
        "status": "needs_review",
        "scanned_by": "adm_a",
        "structured_record": {},
    }
    captured = {}

    def _fake_pg_update(record_id, update_data):
        captured["record_id"] = record_id
        captured["update_data"] = dict(update_data)
        out = dict(existing_rec)
        out.update(update_data)
        return out

    from backend.services import postgres_service as pg_mod
    monkeypatch.setattr(pg_mod.postgres_service, "get_record_by_id", lambda rid: existing_rec if rid == "rec_pg_1" else None)
    monkeypatch.setattr(pg_mod.postgres_service, "update_record", _fake_pg_update)
    monkeypatch.setattr(pg_mod.postgres_service, "log_record_audit", lambda **kw: None)

    res = client.put(
        "/api/records/rec_pg_1",
        json={"age": None, "atr_degrees": 7},
        headers={"Authorization": f"Bearer {tokens['adm_a']}"},
    )
    assert res.status_code == 200
    assert captured["record_id"] == "rec_pg_1"
    ud = captured["update_data"]
    assert "age" in ud and ud["age"] is None
    assert "paediatric_alerts" in ud and any("Scoliosis" in a for a in ud["paediatric_alerts"])
    assert ud["structured_record"]["paediatric_screening"]["screening_status"] == "incomplete"


def test_b3_camp_default_isolation(tmp_path, monkeypatch):
    """B3: Under production, a record created under camp_default by community A cannot be read or modified by community B."""
    db = str(tmp_path / "w5_b3.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "wrapup5-phase-b3-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-dummy")
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    monkeypatch.setenv("APP_ENV", "production")
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    client = app.test_client()

    database.get_or_create_doctor(email="adm_a@b3.org", full_name="A", auth_id="adm_a", community_id="comm_a", community_role="community_admin", db_path=db)
    database.get_or_create_doctor(email="adm_b@b3.org", full_name="B", auth_id="adm_b", community_id="comm_b", community_role="community_admin", db_path=db)
    tok_a = create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm_a@b3.org")
    tok_b = create_access_token(user_id="adm_b", role="community_admin", org_id="comm_b", email="adm_b@b3.org")

    r_create = client.post(
        "/api/records",
        json={"person_name": "Default Camp Patient", "age": 9},
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert r_create.status_code == 201
    rec_id = r_create.get_json()["id"]
    assert r_create.get_json()["camp_id"] == "camp_default"

    # Community B cannot read or modify Community A's camp_default record
    assert client.get(f"/api/records/{rec_id}", headers={"Authorization": f"Bearer {tok_b}"}).status_code == 403
    assert client.put(f"/api/records/{rec_id}", json={"person_name": "Hijacked"}, headers={"Authorization": f"Bearer {tok_b}"}).status_code == 403
