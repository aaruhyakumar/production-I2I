"""
Ink2Insights test-suite hermetic guard (Package 2c).

Session-scoped, autouse fixture that:
  1. Replaces every real-credential env var with an obvious dummy value
     and prevents load_dotenv from re-injecting values from .env files.
  2. Blocks outbound network at the socket level: any connect to a non-
     loopback host raises a clear RuntimeError("network blocked in tests: <host>").
  3. Keeps localhost / 127.0.0.1 / ::1 / 0.0.0.0 reachable so Flask
     test clients and SQLite work normally.

Runs BEFORE any test module imports backend code (session scope + autouse).
"""

import os
import socket
import sys
import unittest.mock as _mock

import pytest

# ---------------------------------------------------------------------------
# 1.  Credential variable names to scrub
#     (variable NAMES only — no values stored here)
# ---------------------------------------------------------------------------
_CREDENTIAL_VARS = (
    # Supabase
    "SUPABASE_URL",
    "SUPABASE_KEY",
    "SUPABASE_ANON_KEY",
    "SUPABASE_PUBLISHABLE_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_JWT_SECRET",
    # AI providers
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "NVIDIA_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    # Payment
    "RAZORPAY_KEY_ID",
    "RAZORPAY_KEY_SECRET",
    "RAZORPAY_WEBHOOK_SECRET",
    # App secrets
    "JWT_SECRET",
    "SECRET_KEY",
    "SESSION_SECRET",
    "FLASK_SECRET_KEY",
    "APP_SECRET",
    # Database connection strings that may carry credentials
    "DATABASE_URL",
)

_DUMMY = "test-not-real-dummy-credential-000000"

# ---------------------------------------------------------------------------
# 2.  Loopback host names / addresses that remain reachable
# ---------------------------------------------------------------------------
_LOOPBACK = frozenset({
    "localhost",
    "127.0.0.1",
    "::1",
    "0.0.0.0",
    "",          # empty string – some internal socket uses
})


# ---------------------------------------------------------------------------
# Helper: replace real credential values without printing them
# ---------------------------------------------------------------------------
def _scrub_credentials(monkeypatch_or_environ):
    """
    Replace every _CREDENTIAL_VARS entry currently in os.environ with _DUMMY.
    Do not create variables that were unset (e.g. DATABASE_URL, RAZORPAY_WEBHOOK_SECRET),
    as production/test code branches on whether they are set.
    """
    for name in _CREDENTIAL_VARS:
        if name in os.environ:
            os.environ[name] = _DUMMY


# ---------------------------------------------------------------------------
# 3.  load_dotenv NO-OP patcher
#     Prevents backend/app.py and any test shim from re-injecting real values.
# ---------------------------------------------------------------------------
def _noop_load_dotenv(*args, **kwargs):
    """Replace load_dotenv with a no-op during the test session."""
    pass


# ---------------------------------------------------------------------------
# 4.  Network block – patched at the socket level
# ---------------------------------------------------------------------------
_original_connect = socket.socket.connect
_original_create_connection = socket.create_connection


def _blocked_connect(self, address):
    if isinstance(address, tuple):
        host = address[0]
    else:
        host = str(address)
    if host in _LOOPBACK:
        return _original_connect(self, address)
    raise RuntimeError(f"network blocked in tests: {host!r}")


def _blocked_create_connection(address, *args, **kwargs):
    host = address[0] if isinstance(address, tuple) else str(address)
    if host in _LOOPBACK:
        return _original_create_connection(address, *args, **kwargs)
    raise RuntimeError(f"network blocked in tests: {host!r}")


# ---------------------------------------------------------------------------
# 5.  Session-scoped autouse fixture
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session", autouse=True)
def _hermetic_session_guard(tmp_path_factory):
    """
    Runs once per pytest session before any test.

    Actions
    -------
    a) Scrub real credentials from the environment.
    b) Point DATABASE_PATH, UPLOAD_DIR, PRIVATE_UPLOAD_DIR at per-session temp dirs.
    c) Patch load_dotenv everywhere (dotenv module + backend.app reference).
    d) Block outbound socket connections to non-loopback hosts.
    e) Restore everything after the session.
    """
    # --- (a) Scrub credentials & set deterministic test defaults ---------
    _scrub_credentials(os.environ)
    os.environ.setdefault("APP_ENV", "testing")
    os.environ.setdefault("JWT_SECRET", _DUMMY)
    os.environ.setdefault("ANTHROPIC_API_KEY", _DUMMY)
    os.environ.setdefault("SUPABASE_URL", "https://test-not-real.supabase.co")

    # --- (b) Isolate DB & upload dirs to per-session temp paths ----------
    _sess_tmp = tmp_path_factory.mktemp("i2i_hermetic_session")
    _sess_db = str(_sess_tmp / "test_session.db")
    _sess_uploads = str(_sess_tmp / "uploads")
    _sess_private = str(_sess_tmp / "private_uploads")
    os.makedirs(_sess_uploads, exist_ok=True)
    os.makedirs(_sess_private, exist_ok=True)
    os.environ["DATABASE_PATH"] = _sess_db
    os.environ["UPLOAD_DIR"] = _sess_uploads
    os.environ["PRIVATE_UPLOAD_DIR"] = _sess_private

    # --- (b) Patch load_dotenv -------------------------------------------
    patches = []

    # Patch the canonical dotenv module if already imported
    try:
        import dotenv as _dotenv_mod
        p = _mock.patch.object(_dotenv_mod, "load_dotenv", _noop_load_dotenv)
        p.start()
        patches.append(p)
    except ImportError:
        pass

    # Also inject a no-op into sys.modules["dotenv"] so any future
    # `from dotenv import load_dotenv` in test shims gets the stub.
    _real_dotenv_module = sys.modules.get("dotenv")
    _stub_dotenv = type(sys)("dotenv")  # minimal module object
    _stub_dotenv.load_dotenv = _noop_load_dotenv
    sys.modules["dotenv"] = _stub_dotenv

    # Patch the reference inside backend.app if that module is loaded
    try:
        import backend.app as _backend_app
        if hasattr(_backend_app, "load_dotenv"):
            p2 = _mock.patch.object(_backend_app, "load_dotenv", _noop_load_dotenv)
            p2.start()
            patches.append(p2)
    except (ImportError, AttributeError):
        pass

    # --- (c) Block outbound network connections ---------------------------
    socket.socket.connect = _blocked_connect
    _cc_patch = _mock.patch("socket.create_connection", side_effect=_blocked_create_connection)
    _cc_patch.start()
    patches.append(_cc_patch)

    # --- yield (tests run) ------------------------------------------------
    yield

    # --- (d) Restore ------------------------------------------------------
    socket.socket.connect = _original_connect
    for p in reversed(patches):
        try:
            p.stop()
        except RuntimeError:
            pass  # already stopped
    if _real_dotenv_module is not None:
        sys.modules["dotenv"] = _real_dotenv_module
    else:
        sys.modules.pop("dotenv", None)


# ---------------------------------------------------------------------------
# 6.  Per-test credential refresh
#     ModuleShimScope.exit() restores os.environ from its saved snapshot
#     (which may contain real credentials if captured before this fixture ran).
#     This per-test autouse fixture re-scrubs after every restore.
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _rescrub_after_shim():
    """Re-scrub credentials after each test in case a shim restore re-injected them."""
    yield
    # Post-test: wipe any credential that crept back in via shim restore
    for name in _CREDENTIAL_VARS:
        if os.environ.get(name) not in (_DUMMY, None, ""):
            os.environ[name] = _DUMMY


# ---------------------------------------------------------------------------
# 7.  Auto-mark and skip network tests
#     Tests in TestSupabaseAuthIntegration (test_07 … test_11) and all
#     test_staging_* files need live credentials/network.  We auto-mark them
#     and skip unless RUN_STAGING_TESTS=1.
# ---------------------------------------------------------------------------

#  Node ID fragments that identify live-network tests WITHOUT editing those files.
_NETWORK_NODE_FRAGMENTS = (
    "test_stage1a_auth_verification.py::TestSupabaseAuthIntegration",
    "test_staging_postgres_integration.py",
    "test_staging_frontend_workflows.py",
    "test_staging_realtime.py",
)

_RUN_STAGING = os.environ.get("RUN_STAGING_TESTS", "0").strip() == "1"


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "network: marks tests that require live network / staging credentials "
        "(skipped unless RUN_STAGING_TESTS=1)",
    )
    if not _RUN_STAGING:
        _scrub_credentials(os.environ)
        os.environ.setdefault("APP_ENV", "testing")
        os.environ.setdefault("DATABASE_BACKEND", "sqlite")
        os.environ.setdefault("JWT_SECRET", _DUMMY)
        os.environ.setdefault("ANTHROPIC_API_KEY", _DUMMY)
        os.environ.setdefault("SUPABASE_URL", "https://test-not-real.supabase.co")
        _stub_dotenv = type(sys)("dotenv")
        _stub_dotenv.load_dotenv = _noop_load_dotenv
        sys.modules["dotenv"] = _stub_dotenv


def pytest_ignore_collect(collection_path, config):
    """Skip importing test_staging_*.py at collection unless RUN_STAGING_TESTS=1."""
    if not _RUN_STAGING and collection_path.name.startswith("test_staging_"):
        return True
    return False


def pytest_collection_modifyitems(config, items):
    """Auto-mark network tests; skip them unless RUN_STAGING_TESTS=1."""
    skip_network = pytest.mark.skip(
        reason="live network required (set RUN_STAGING_TESTS=1 to run)"
    )
    network_mark = pytest.mark.network
    for item in items:
        node = item.nodeid
        if any(frag in node for frag in _NETWORK_NODE_FRAGMENTS):
            item.add_marker(network_mark, append=False)
            if not _RUN_STAGING:
                item.add_marker(skip_network, append=False)
                if item.parent is not None:
                    item.parent.add_marker(skip_network, append=False)
                if getattr(item, "cls", None) is not None:
                    item.cls.__unittest_skip__ = True
                    item.cls.__unittest_skip_why__ = (
                        "live network required (set RUN_STAGING_TESTS=1 to run)"
                    )


# ---------------------------------------------------------------------------
# 8.  For test_07 specifically: also patch SupabaseService.is_available so
#     that if the skip is somehow bypassed the test does not make a real call.
#     (Belt-and-suspenders; the skip above is the primary guard.)
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _mock_supabase_availability(request):
    """
    For test_07 specifically: ensure SupabaseService.is_available() returns False
    when called in the default run, without affecting other tests that mock
    requests.get/post and expect is_available() to be True.
    """
    if "test_07_supabase_service_configured_and_available" not in request.node.nodeid:
        yield
        return
    try:
        from backend.services.supabase_service import SupabaseService
        with _mock.patch.object(
            SupabaseService,
            "is_available",
            return_value=False,
            autospec=False,
        ):
            yield
    except ImportError:
        yield
