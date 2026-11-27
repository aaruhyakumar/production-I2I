"""Disposable PostgreSQL test harness (Phase B1, B4, B5).

Safety rules:
- Never prints TEST_PG_URL.
- Refuses and skips unless TEST_PG_URL is set, host is localhost/127.0.0.1/::1,
  and database name starts with 'i2i_disposable'.
"""

import os
from pathlib import Path
from urllib.parse import urlparse
import pytest

ROOT = Path(__file__).resolve().parent.parent
STUB_SQL = ROOT / "tests" / "pg_supabase_stub.sql"
MIGRATIONS_DIR = ROOT / "backend" / "migrations" / "staging"


def validate_disposable_pg_url() -> str:
    """Validate TEST_PG_URL safely or skip the test."""
    url = os.environ.get("TEST_PG_URL", "").strip()
    if not url:
        pytest.skip("TEST_PG_URL is not set; skipping disposable PostgreSQL tests.")
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if host not in ("localhost", "127.0.0.1", "::1"):
        pytest.skip("TEST_PG_URL host is not localhost/127.0.0.1/::1; refusing connection.")
    db_name = (parsed.path or "").lstrip("/").strip()
    if not db_name.startswith("i2i_disposable"):
        pytest.skip("TEST_PG_URL database name must start with 'i2i_disposable'; refusing connection.")
    return url


def _connect():
    url = validate_disposable_pg_url()
    try:
        import psycopg2
        return psycopg2.connect(url)
    except ImportError:
        try:
            import psycopg
            return psycopg.connect(url)
        except ImportError:
            pytest.skip("Neither psycopg2 nor psycopg is installed.")


@pytest.fixture(scope="session")
def pg_schema_ready():
    """Drop/recreate public schema and apply stub + 001 + 002 + 003_preflight + 003."""
    conn = _connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
            cur.execute("DROP SCHEMA IF EXISTS auth CASCADE;")
            for sql_file in (
                STUB_SQL,
                MIGRATIONS_DIR / "001_initial_schema.sql",
                MIGRATIONS_DIR / "002_final_architecture_reconciliation.sql",
                MIGRATIONS_DIR / "003_preflight_checks.sql",
                MIGRATIONS_DIR / "003_quota_usage_ledger_integrity.sql",
                MIGRATIONS_DIR / "proposed_004_release_stale_undispatched.sql",
            ):
                cur.execute(sql_file.read_text(encoding="utf-8"))
        yield True
    finally:
        conn.close()


@pytest.fixture
def pg_conn(pg_schema_ready):
    """Transaction-isolated PostgreSQL connection per test (rolled back on teardown)."""
    conn = _connect()
    conn.autocommit = False
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def pg_rollback_reapply(pg_schema_ready):
    """Rebuild disposable schema fresh (no 003 rows), then test 003_rollback.sql -> 003 reapply."""
    conn = _connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
            cur.execute("DROP SCHEMA IF EXISTS auth CASCADE;")
            for sql_file in (
                STUB_SQL,
                MIGRATIONS_DIR / "001_initial_schema.sql",
                MIGRATIONS_DIR / "002_final_architecture_reconciliation.sql",
                MIGRATIONS_DIR / "003_quota_usage_ledger_integrity.sql",
                MIGRATIONS_DIR / "proposed_004_release_stale_undispatched.sql",
            ):
                cur.execute(sql_file.read_text(encoding="utf-8"))
            cur.execute((MIGRATIONS_DIR / "003_rollback.sql").read_text(encoding="utf-8"))
            cur.execute((MIGRATIONS_DIR / "003_quota_usage_ledger_integrity.sql").read_text(encoding="utf-8"))
            cur.execute((MIGRATIONS_DIR / "proposed_004_release_stale_undispatched.sql").read_text(encoding="utf-8"))
        return True
    finally:
        conn.close()
