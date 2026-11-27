"""Package 6 tests: PostgreSQL default, SQLite runtime block in staging/prod, and sync disabled in PG mode."""

from unittest.mock import patch
import pytest

from backend import app as app_module
from backend import database
from backend.services.auth_service import create_access_token


def test_pg_is_default_and_sqlite_blocked_in_staging_and_production(monkeypatch, tmp_path):
    """Package 6 (1): Default backend is postgresql; SQLite refuses to start in staging/production."""
    monkeypatch.delenv("DATABASE_BACKEND", raising=False)
    assert database.resolve_database_backend() == "postgresql"

    for env_name in ("staging", "production"):
        monkeypatch.setenv("APP_ENV", env_name)
        monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
        with pytest.raises(RuntimeError, match="DATABASE_BACKEND='sqlite' is forbidden"):
            app_module.create_app(db_path=str(tmp_path / "blocked.db"))


def test_pg_mode_disables_legacy_sqlite_to_supabase_sync(monkeypatch):
    """Package 6 (2): In PostgreSQL mode, no legacy SQLite-to-Supabase sync threads or calls run."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod

    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    app = app_module.create_app(database_backend="postgresql")
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = True
    client = app.test_client()

    tok_adm = create_access_token(user_id="u_adm_p6", role="community_admin", org_id="comm_p6", email="adm@p6.org")
    monkeypatch.setattr(pg_mod.postgres_service, "get_doctor_by_email_or_auth", lambda ident: {"id": ident, "community_id": "comm_p6", "community_role": "community_admin"})
    monkeypatch.setattr(pg_mod.postgres_service, "get_record_by_id", lambda rid: {"id": rid, "community_id": "comm_p6", "status": "needs_review"})
    monkeypatch.setattr(database, "update_record", lambda rid, payload, db_path=None: {"id": rid, **payload})
    monkeypatch.setattr(database, "lock_record", lambda rid, doc, db_path=None: {"success": True})
    monkeypatch.setattr(database, "unlock_record", lambda rid, doc, db_path=None: True)
    monkeypatch.setattr(database, "log_record_audit", lambda *a, **kw: "aud_1")

    with patch("backend.services.supabase_service.supabase_service.update_record") as mock_up, \
         patch("backend.services.supabase_service.supabase_service.lock_record") as mock_lk, \
         patch("backend.services.supabase_service.supabase_service.unlock_record") as mock_un, \
         patch("backend.services.supabase_service.supabase_service.sync_from_sqlite") as mock_sy:
        assert client.put("/api/records/rec_1", json={"person_name": "Test"}, headers={"Authorization": f"Bearer {tok_adm}"}).status_code == 200
        assert client.post("/api/records/rec_1/lock", json={}, headers={"Authorization": f"Bearer {tok_adm}"}).status_code == 200
        assert client.post("/api/records/rec_1/unlock", json={}, headers={"Authorization": f"Bearer {tok_adm}"}).status_code == 200
        r_sync = client.post("/api/sync/supabase", headers={"Authorization": f"Bearer {tok_adm}"})
        assert r_sync.status_code == 400
        assert r_sync.get_json()["code"] == "SYNC_DISABLED_IN_PG_MODE"

        mock_up.assert_not_called()
        mock_lk.assert_not_called()
        mock_un.assert_not_called()
        mock_sy.assert_not_called()
