"""Focused tests for F-01 Stage 1: Deterministic Database Backend Selection."""

import os
import pytest
from unittest.mock import patch

from backend import database
from backend.app import create_app


def test_postgresql_selected_even_with_db_filename(monkeypatch):
    """DATABASE_BACKEND=postgresql/postgres selects PostgreSQL even if DATABASE_PATH ends in .db."""
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    monkeypatch.setenv("DATABASE_PATH", "clinic_records_staging.db")

    assert database.resolve_database_backend() == "postgresql"
    assert database.is_postgres_mode() is True
    assert database.is_postgres_mode("clinic_records_staging.db") is True
    assert database.is_postgres_mode("/tmp/any_file.sqlite") is True

    monkeypatch.setenv("DATABASE_BACKEND", "postgres")
    assert database.resolve_database_backend() == "postgresql"
    assert database.is_postgres_mode("clinic_records_staging.db") is True


def test_explicit_sqlite_and_default_selection(monkeypatch):
    """Unset DATABASE_BACKEND defaults to postgresql; explicit sqlite selects SQLite deterministically."""
    monkeypatch.delenv("DATABASE_BACKEND", raising=False)
    assert database.resolve_database_backend() == "postgresql"
    assert database.is_postgres_mode() is True

    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    assert database.resolve_database_backend() == "sqlite"
    assert database.is_postgres_mode("clinic_records.db") is False


def test_invalid_database_backend_raises_predictably(monkeypatch):
    """Unsupported DATABASE_BACKEND values fail fast with ValueError."""
    monkeypatch.setenv("DATABASE_BACKEND", "mysql")
    with pytest.raises(ValueError, match="Invalid DATABASE_BACKEND"):
        database.resolve_database_backend()
    with pytest.raises(ValueError, match="Invalid DATABASE_BACKEND"):
        database.is_postgres_mode()


def test_postgresql_failure_does_not_fallback_to_sqlite(monkeypatch, tmp_path):
    """When PostgreSQL is configured and assert_healthy() fails, init_db/create_app must NOT fall back to SQLite."""
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "should_not_be_created.db"))

    with patch("backend.services.postgres_service.postgres_service.assert_healthy", side_effect=RuntimeError("PG unreachable")):
        with pytest.raises(RuntimeError, match="PG unreachable"):
            database.init_db(str(tmp_path / "should_not_be_created.db"))

        with pytest.raises(RuntimeError, match="PG unreachable"):
            create_app()

    assert not (tmp_path / "should_not_be_created.db").exists()


def test_test_fixtures_can_explicitly_select_isolated_sqlite(monkeypatch, tmp_path):
    """Test environments can explicitly select isolated SQLite even if DATABASE_BACKEND=postgresql in env."""
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    iso_db = str(tmp_path / "isolated_test.db")

    # Explicit backend argument overrides env without mutating it
    assert database.resolve_database_backend(backend="sqlite") == "sqlite"
    assert database.is_postgres_mode(backend="sqlite") is False

    # Explicit SQLite via create_app(..., database_backend='sqlite') creates isolated SQLite app
    with patch("backend.services.postgres_service.postgres_service.assert_healthy") as mock_healthy:
        app = create_app(db_path=iso_db, database_backend="sqlite")
        assert app is not None
        mock_healthy.assert_not_called()
    database.init_db(iso_db, backend="sqlite") if not database.is_postgres_mode(backend="sqlite") else None
    assert os.environ.get("DATABASE_BACKEND") == "postgresql"
