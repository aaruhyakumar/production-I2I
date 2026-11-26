"""Phase 1 security regression tests (1A, 1B, 1E)."""

import os
import pytest
from unittest.mock import patch

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token
from backend.services.supabase_service import SupabaseService


@pytest.fixture
def phase1_app(tmp_path, monkeypatch):
    db_file = str(tmp_path / "phase1.db")
    private_dir = str(tmp_path / "private_uploads")
    os.makedirs(private_dir, exist_ok=True)
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("PRIVATE_UPLOAD_DIR", private_dir)
    monkeypatch.setenv("JWT_SECRET", "phase1-test-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db_file)
    app = create_app(db_path=db_file)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    return app, app.test_client(), db_file, private_dir


def test_1a_post_records_cross_community_rejected_for_both_roles(phase1_app):
    app, client, db_file, _ = phase1_app
    database.create_camp("Alpha Camp", 50, "2026-11-26", camp_id="camp_alpha_1a", community_id="comm_alpha", db_path=db_file)
    database.create_camp("Beta Camp", 50, "2026-11-26", camp_id="camp_beta_1a", community_id="comm_beta", db_path=db_file)

    for role in ("community_admin", "worker"):
        uid = f"user_{role}"
        email = f"{role}@alpha.org"
        with database.get_db_connection(db_file) as conn:
            conn.execute(
                "INSERT INTO doctors (id, auth_id, email, full_name, community_id, community_role, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'comm_alpha', ?, 1, '2026-11-26', '2026-11-26');",
                (uid, uid, email, uid, role),
            )
            conn.commit()
        tok = create_access_token(user_id=uid, role=role, org_id="comm_alpha", email=email)
        hdr = {"Authorization": f"Bearer {tok}"}

        # Cross-community community_id in body -> 403
        r_cross = client.post("/api/records", json={"person_name": "P1", "community_id": "comm_beta"}, headers=hdr)
        assert r_cross.status_code == 403

        # Cross-community camp_id -> 403
        r_camp = client.post("/api/records", json={"person_name": "P2", "camp_id": "camp_beta_1a"}, headers=hdr)
        assert r_camp.status_code == 403

        # Authorized community -> 201
        r_ok = client.post("/api/records", json={"person_name": "P3", "camp_id": "camp_alpha_1a", "community_id": "comm_alpha"}, headers=hdr)
        assert r_ok.status_code == 201


def test_1b_signed_url_file_mismatch_returns_403(phase1_app):
    app, client, db_file, private_dir = phase1_app
    file_a = database.save_private_file("org_alpha", "rec_a", "scan_page1", "a.jpg", b"BYTES_A", "image/jpeg", db_path=db_file, private_dir=private_dir)
    file_b = database.save_private_file("org_alpha", "rec_b", "scan_page1", "b.jpg", b"BYTES_B", "image/jpeg", db_path=db_file, private_dir=private_dir)

    tok_a = database.generate_signed_file_token(file_a, org_id="org_alpha", expires_in_seconds=300)
    # Valid token for file_a works on file_a
    assert client.get(f"/api/files/{file_a}?token={tok_a}").status_code == 200
    # Valid token for file_a used on file_b -> 403
    assert client.get(f"/api/files/{file_b}?token={tok_a}").status_code == 403
    # No token & no Authorization header -> 401
    assert client.get(f"/api/files/{file_a}").status_code == 401


def test_1e_sqlite_and_supabase_membership_only_active_grants_access(phase1_app, monkeypatch):
    app, client, db_file, _ = phase1_app
    database.create_camp("Camp E", 20, "2026-11-26", camp_id="camp_e_1", community_id="comm_e", db_path=db_file)

    # SQLite path: inactive (pending/rejected) doctor must NOT get access; active doctor DOES
    with database.get_db_connection(db_file) as conn:
        conn.execute(
            "INSERT INTO doctors (id, auth_id, email, full_name, community_id, community_role, is_active, created_at, updated_at) "
            "VALUES ('doc_inactive', 'uid_inactive', 'inactive@e.org', 'Inactive', 'comm_e', 'worker', 0, '2026-11-26', '2026-11-26');"
        )
        conn.execute(
            "INSERT INTO doctors (id, auth_id, email, full_name, community_id, community_role, is_active, created_at, updated_at) "
            "VALUES ('doc_active', 'uid_active', 'active@e.org', 'Active', 'comm_e', 'worker', 1, '2026-11-26', '2026-11-26');"
        )
        conn.commit()

    tok_inact = create_access_token(user_id="uid_inactive", role="worker", email="inactive@e.org")
    assert client.get("/api/records", headers={"Authorization": f"Bearer {tok_inact}"}).status_code == 403

    tok_act = create_access_token(user_id="uid_active", role="worker", email="active@e.org")
    assert client.get("/api/records", headers={"Authorization": f"Bearer {tok_act}"}).status_code == 200

    # Supabase path: pending and rejected -> 403; active -> 200
    app.config["SUPABASE_ENABLED"] = True
    monkeypatch.setattr(SupabaseService, "is_available", lambda self: True)
    for status, expected in (("pending", 403), ("rejected", 403), ("active", 200)):
        with patch.object(
            SupabaseService,
            "get_user_community_memberships",
            return_value=[{"community_id": "comm_e", "status": status, "role": "worker"}],
        ):
            tok = create_access_token(user_id=f"sb_{status}", role="worker", email=f"{status}@e.org")
            res = client.get("/api/records", headers={"Authorization": f"Bearer {tok}"})
            assert res.status_code == expected


def test_a1_post_students_community_enforcement(phase1_app):
    """A1: POST /api/students rejects unauthorized community_id with 403 for both roles."""
    app, client, db_file, _ = phase1_app
    for role in ("community_admin", "worker"):
        uid = f"stud_{role}"
        email = f"stud_{role}@alpha.org"
        with database.get_db_connection(db_file) as conn:
            conn.execute(
                "INSERT INTO doctors (id, auth_id, email, full_name, community_id, community_role, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'comm_alpha', ?, 1, '2026-11-26', '2026-11-26');",
                (uid, uid, email, uid, role),
            )
            conn.commit()
        tok = create_access_token(user_id=uid, role=role, org_id="comm_alpha", email=email)
        hdr = {"Authorization": f"Bearer {tok}"}

        # Unauthorized community -> 403
        r_unauth = client.post("/api/students", json={"full_name": "S1", "school_name": "Sch1", "community_id": "comm_beta"}, headers=hdr)
        assert r_unauth.status_code == 403

        # Authorized community -> 201
        r_auth = client.post("/api/students", json={"full_name": f"S2_{role}", "school_name": "Sch1", "community_id": "comm_alpha"}, headers=hdr)
        assert r_auth.status_code == 201
        assert r_auth.get_json()["community_id"] == "comm_alpha"

        # Absent community_id -> defaults to caller's authorized community
        r_def = client.post("/api/students", json={"full_name": f"S3_{role}", "school_name": "Sch1"}, headers=hdr)
        assert r_def.status_code == 201
        assert r_def.get_json()["community_id"] == "comm_alpha"


def test_a2_offline_signup_fallback_dev_vs_prod(phase1_app, monkeypatch):
    """A2: Offline signup fallback works only in development/testing; production/staging returns 503."""
    app, client, _, _ = phase1_app
    monkeypatch.setattr(SupabaseService, "is_configured", lambda self: False)

    # Production -> 503, no user created
    monkeypatch.setenv("APP_ENV", "production")
    r_prod = client.post("/api/auth/signup", json={"email": "prod_off@example.com", "password": "Password123!", "full_name": "Prod Off"})
    assert r_prod.status_code == 503
    assert r_prod.get_json().get("code") == "AUTH_SERVICE_UNAVAILABLE"

    # Staging -> 503
    monkeypatch.setenv("APP_ENV", "staging")
    r_stg = client.post("/api/auth/signup", json={"email": "stg_off@example.com", "password": "Password123!", "full_name": "Stg Off"})
    assert r_stg.status_code == 503

    # Development -> 201
    monkeypatch.setenv("APP_ENV", "development")
    r_dev = client.post("/api/auth/signup", json={"email": "dev_off@example.com", "password": "Password123!", "full_name": "Dev Off"})
    assert r_dev.status_code == 201
    assert r_dev.get_json()["user"]["id"].startswith("usr_")
