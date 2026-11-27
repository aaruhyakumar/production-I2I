"""Wrap-up 5 Phase A tests: payment removal (A1), CORS (A3), and rate limiter (A4)."""

import logging
from pathlib import Path
import pytest

from backend import app as app_mod
from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def w5_a_env(tmp_path, monkeypatch):
    db = str(tmp_path / "w5_a.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "wrapup5-phase-a-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.get_or_create_doctor(
        email="adm@a.org", full_name="Admin", auth_id="adm_a",
        community_id="comm_a", community_role="community_admin", db_path=db,
    )
    database.get_or_create_doctor(
        email="wrk@a.org", full_name="Worker", auth_id="wrk_a",
        community_id="comm_a", community_role="worker", db_path=db,
    )
    tokens = {
        "adm": create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm@a.org"),
        "wrk": create_access_token(user_id="wrk_a", role="worker", org_id="comm_a", email="wrk@a.org"),
    }
    return app, app.test_client(), tokens


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/admin/purchase-credits"),
        ("POST", "/api/billing/order"),
        ("POST", "/api/billing/webhook"),
        ("GET", "/api/billing/invoices"),
        ("GET", "/api/billing/invoices/inv_123/download"),
    ],
)
def test_a1_removed_payment_routes_return_404(w5_a_env, method, path):
    """A1: Every removed payment route returns 404 (or 401 before routing if unauthenticated)."""
    _, client, tokens = w5_a_env
    r_no = client.open(path, method=method)
    assert r_no.status_code in (401, 404)
    assert client.open(path, method=method, headers={"Authorization": f"Bearer {tokens['wrk']}"}).status_code == 404
    assert client.open(path, method=method, headers={"Authorization": f"Bearer {tokens['adm']}"}).status_code == 404


def test_a1_no_razorpay_in_backend_or_frontend_code():
    """A1: Source-level check fails if 'razorpay' appears in backend/ or frontend/ application code (excluding untouched payments DDL)."""
    for folder in ("backend", "frontend"):
        for p in (ROOT / folder).rglob("*"):
            if not p.is_file() or p.suffix.lower() not in (".py", ".js", ".html", ".css"):
                continue
            if "__pycache__" in p.parts:
                continue
            for idx, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if "razorpay" in line.lower():
                    # Untouched SQLite DDL column razorpay_payment_id in payments table (per A1 constraint)
                    if p.name == "database.py" and "razorpay_payment_id" in line:
                        continue
                    raise AssertionError(f"Found 'razorpay' in {p}:{idx}: {line.strip()}")


def test_a3_cors_per_environment(tmp_path, monkeypatch):
    """A3: exp:// & wildcard ports only in development/testing; staging/production require CORS_ALLOWED_ORIGINS."""
    db = str(tmp_path / "cors.db")
    database.init_db(db)
    monkeypatch.setenv("JWT_SECRET", "wrapup5-cors-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "wrapup5-cors-supa-secret-key-at-least-32-bytes")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-dummy")
    monkeypatch.setenv("DEMO_MODE", "0")

    # Development allows exp:// and localhost wildcard
    monkeypatch.setenv("APP_ENV", "Development")
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    app_dev = create_app(db_path=db)
    r_dev = app_dev.test_client().options("/api/health", headers={"Origin": "http://localhost:9999", "Access-Control-Request-Method": "GET"})
    assert r_dev.headers.get("Access-Control-Allow-Origin") == "http://localhost:9999"

    # Production with empty CORS_ALLOWED_ORIGINS -> no cross-origin access
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    app_prod_empty = create_app(db_path=db)
    r_pe = app_prod_empty.test_client().options("/api/health", headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"})
    assert "Access-Control-Allow-Origin" not in r_pe.headers

    # Staging/production with explicit CORS_ALLOWED_ORIGINS -> allows listed only
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.ink2insights.org, https://admin.ink2insights.org")
    app_stg = create_app(db_path=db)
    c_stg = app_stg.test_client()
    assert c_stg.options("/api/health", headers={"Origin": "https://app.ink2insights.org", "Access-Control-Request-Method": "GET"}).headers.get("Access-Control-Allow-Origin") == "https://app.ink2insights.org"
    assert "Access-Control-Allow-Origin" not in c_stg.options("/api/health", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"}).headers


def test_a4_rate_limiter_missing_package_policy(tmp_path, monkeypatch, caplog):
    """A4: Missing flask_limiter refuses staging/production, warns in development/testing."""
    db = str(tmp_path / "lim.db")
    database.init_db(db)
    monkeypatch.setenv("JWT_SECRET", "wrapup5-lim-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "wrapup5-lim-supa-secret-key-at-least-32-bytes")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-dummy")
    monkeypatch.setenv("DEMO_MODE", "0")
    monkeypatch.setattr(app_mod, "LIMITER_AVAILABLE", False)
    from backend.services import postgres_service as pg_mod
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)

    for env in ("staging", "production"):
        monkeypatch.setenv("APP_ENV", env)
        monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
        with pytest.raises(RuntimeError, match="flask_limiter"):
            create_app(db_path=db)

    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    monkeypatch.setenv("APP_ENV", "development")
    with caplog.at_level(logging.WARNING):
        app_dev = create_app(db_path=db)
    assert app_dev is not None
    assert "DummyLimiter" in caplog.text
