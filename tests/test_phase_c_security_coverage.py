"""Phase C — Two-role security coverage tests for enforced properties."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import jwt
import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import (
    JWT_ALGORITHM,
    create_access_token,
    get_jwt_secret,
    safe_decode_token,
)
from backend.services.supabase_service import SupabaseService


@pytest.fixture
def sec_env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "phase_c_sec.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("JWT_SECRET", "phase-c-security-coverage-jwt-secret-32b")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db_file)
    app = create_app(db_path=db_file)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    return app, app.test_client(), db_file


def test_c1_spoofed_metadata_cannot_grant_cross_tenant_access(sec_env):
    """Spoofed user_metadata / app_metadata org_id cannot grant access to org_B."""
    _, client, db_file = sec_env
    database.create_camp("Camp B", 10, "2026-11-26", camp_id="camp_b_c1", community_id="org_B", db_path=db_file)
    database.insert_record(
        {"id": "rec_b_c1", "camp_id": "camp_b_c1", "community_id": "org_B", "person_name": "Patient B", "status": "needs_review"},
        db_path=db_file,
    )
    database.get_or_create_doctor(
        email="a@org.com", full_name="Doc A", auth_id="uid_a_c1", community_id="org_A", community_role="community_admin", db_path=db_file
    )

    now = datetime.now(timezone.utc)
    forged = jwt.encode(
        {
            "iss": "supabase",
            "aud": "authenticated",
            "sub": "uid_a_c1",
            "email": "a@org.com",
            "app_metadata": {"role": "community_admin", "org_id": "org_B"},
            "user_metadata": {"role": "community_admin", "org_id": "org_B"},
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=12)).timestamp()),
        },
        get_jwt_secret(),
        algorithm=JWT_ALGORITHM,
    )
    res = client.get("/api/records/rec_b_c1", headers={"Authorization": f"Bearer {forged}", "X-Org-ID": "org_B"})
    assert res.status_code == 403


def test_c2_signup_ignores_caller_role_and_org(sec_env, monkeypatch):
    """Signup ignores caller-supplied org_id/community_id in two-role model."""
    _, client, _ = sec_env
    monkeypatch.setattr(SupabaseService, "is_configured", lambda self: False)
    res = client.post(
        "/api/auth/signup",
        json={
            "email": "new_worker@clinic.org",
            "password": "Password123!",
            "full_name": "New Worker",
            "role": "worker",
            "org_id": "org_hijack",
            "community_id": "org_hijack",
        },
    )
    assert res.status_code == 201
    data = res.get_json()
    assert data["user"]["role"] == "worker"
    assert "org_hijack" not in str(data)


def test_c3_email_login_lockout_after_repeated_failures(sec_env, monkeypatch):
    """Account lockout triggers after 5 consecutive failed email+password login attempts."""
    _, client, _ = sec_env
    monkeypatch.setattr(SupabaseService, "is_configured", lambda self: True)
    monkeypatch.setattr(
        SupabaseService,
        "auth_sign_in",
        lambda self, e, p: {"success": False, "error": "Invalid credentials", "code": "INVALID_CREDENTIALS"},
    )

    for _ in range(5):
        r = client.post("/api/auth/login", json={"email": "lockout_test@clinic.org", "password": "wrong"})
        assert r.status_code in (401, 403, 429)

    r_locked = client.post("/api/auth/login", json={"email": "lockout_test@clinic.org", "password": "wrong"})
    assert r_locked.status_code in (403, 429)
    assert "locked" in str(r_locked.get_json()).lower()


def test_c5_jwt_twelve_hour_expiry_and_refresh(sec_env, monkeypatch):
    """Access token has ~12h expiry and refresh succeeds with mocked Supabase."""
    _, client, db_file = sec_env
    tok = create_access_token(user_id="uid_ref_c5", role="worker", org_id="org_A", email="ref@org.com")
    payload, err = safe_decode_token(tok)
    assert err is None
    raw = payload.get("raw", payload)
    assert 11 * 3600 <= (raw["exp"] - raw["iat"]) <= 13 * 3600

    monkeypatch.setattr(SupabaseService, "is_configured", lambda self: True)
    monkeypatch.setattr(
        SupabaseService,
        "auth_refresh_token",
        lambda self, rt: {"success": True, "access_token": tok, "refresh_token": "new_rt", "expires_in": 43200},
    )
    r = client.post("/api/auth/refresh", json={"refresh_token": "old_rt"})
    assert r.status_code == 200
    assert r.get_json()["access_token"] == tok


def test_c6_migrations_001_rls_and_with_check():
    """Verify RLS is enabled and WITH CHECK policies exist in 001_initial_schema.sql."""
    sql_path = Path(__file__).resolve().parent.parent / "backend" / "migrations" / "staging" / "001_initial_schema.sql"
    sql = sql_path.read_text(encoding="utf-8")
    for table in ("communities", "doctors", "camps", "students", "records", "paediatric_records", "adult_records", "usage_ledger"):
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;" in sql
    assert "WITH CHECK" in sql
