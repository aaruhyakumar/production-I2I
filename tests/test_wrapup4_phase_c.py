"""Wrap-up 4 Phase C2 tests: APP_ENV startup validation."""

import pytest

from backend import database
from backend.app import create_app


@pytest.mark.parametrize("env_val", ["development", "DEVELOPMENT", "testing", "Testing", "staging", "STAGING", "production", "Production"])
def test_c2_valid_app_env_starts_outside_pytest_marker(tmp_path, monkeypatch, env_val):
    """C2: create_app accepts development, testing, staging, production (case-insensitive)."""
    db = str(tmp_path / f"env_{env_val.lower()}.db")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("APP_ENV", env_val)
    monkeypatch.setenv("DEMO_MODE", "0")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.setenv("JWT_SECRET", "wrapup4-c2-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-dummy-key")
    if env_val.lower() == "staging":
        monkeypatch.setenv("SUPABASE_JWT_SECRET", "wrapup4-c2-supa-jwt-secret-at-least-32-bytes")
        monkeypatch.setenv("SUPABASE_URL", "https://dummy.supabase.co")
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "dummy-service-role-key")
    if env_val.lower() in ("staging", "production"):
        monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
        from backend.services import postgres_service as pg_mod
        monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    database.init_db(db)
    app = create_app(db_path=db)
    assert app is not None


@pytest.mark.parametrize("bad_env", [None, "", "Prod", "live", "dev"])
def test_c2_invalid_or_unset_app_env_refused(tmp_path, monkeypatch, bad_env):
    """C2: create_app refuses to start when APP_ENV is unset or unrecognised outside pytest."""
    db = str(tmp_path / "env_bad.db")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    if bad_env is None:
        monkeypatch.delenv("APP_ENV", raising=False)
    else:
        monkeypatch.setenv("APP_ENV", bad_env)
    monkeypatch.setenv("DATABASE_PATH", db)
    with pytest.raises(RuntimeError, match="APP_ENV"):
        create_app(db_path=db)
