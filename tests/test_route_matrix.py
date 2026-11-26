"""Phase B — Automated Route Matrix Test (items 96, 107, 110, 111).

Tests every non-public /api/ route from app.url_map with:
  - no token -> 401
  - invalid token -> 401
  - worker of community A
  - admin of community A
  - admin of community B
Defects (routes that fail to deny as expected) are marked xfail(strict=True) with defect IDs.
"""

import os
import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token

PUBLIC_PATHS = {
    "/api/health",
    "/api/status",
    "/api/config/quality",
    "/api/config/realtime",
    "/api/index",
    "/api/community/verify",
    "/api/community/verify-invite",
    "/api/auth/login",
    "/api/auth/signup",
    "/api/auth/refresh",
    "/api/auth/logout",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/send-otp",
    "/api/auth/demo",
}

# Expected (no_tok, bad_tok, wrkA_allowed_set, admA_allowed_set, admB_allowed_set)
# Resources in path params (<camp_id>, <record_id>) belong to community B ("comm_b").
EXPECTED_NON_PUBLIC_ROUTES = {
    ("POST", "/api/admin/ai-pause"): (401, 401, {403}, {200}, {200}),
    ("GET", "/api/admin/billing"): (401, 401, {403}, {200}, {200}),
    ("POST", "/api/admin/cleanup-expired-reservations"): (401, 401, {403}, {200}, {200}),
    ("GET", "/api/admin/held-reservations"): (401, 401, {403}, {200}, {200}),
    ("POST", "/api/admin/reconcile-reservation"): (401, 401, {403}, {400, 200}, {400, 200}),
    ("GET", "/api/adult-records/<record_id>"): (401, 401, {403, 404}, {403, 404}, {200}),
    ("POST", "/api/ai/pause"): (401, 401, {403}, {200}, {200}),
    ("GET", "/api/ai/status"): (401, 401, {200}, {200}, {200}),
    ("GET", "/api/analytics"): (401, 401, {200}, {200}, {200}),
    ("GET", "/api/camps"): (401, 401, {200}, {200}, {200}),
    ("POST", "/api/camps"): (401, 401, {403}, {400, 201}, {400, 201}),
    ("GET", "/api/camps/<camp_id>"): (401, 401, {403, 404}, {403, 404}, {200}),
    ("PUT", "/api/camps/<camp_id>"): (401, 401, {403}, {403}, {200, 400}),
    ("DELETE", "/api/camps/<camp_id>"): (401, 401, {403}, {403}, {200, 409}),
    ("GET", "/api/camps/<camp_id>/adult-records"): (401, 401, {403}, {403}, {200}),
    ("GET", "/api/camps/<camp_id>/analytics"): (401, 401, {403}, {403}, {200}),
    ("POST", "/api/camps/<camp_id>/archive"): (401, 401, {403}, {403}, {200}),
    ("GET", "/api/camps/<camp_id>/export"): (401, 401, {403}, {403}, {200, 500}),
    ("GET", "/api/camps/<camp_id>/export/excel"): (401, 401, {403}, {403}, {200, 500}),
    ("GET", "/api/camps/<camp_id>/live-events"): (401, 401, {403}, {403}, {200}),
    ("GET", "/api/camps/<camp_id>/paediatric-records"): (401, 401, {403}, {403}, {200}),
    ("POST", "/api/camps/join"): (401, 401, {400}, {400}, {400}),
    ("POST", "/api/cases/pair"): (401, 401, {200, 400}, {200, 400}, {200, 400}),
    ("POST", "/api/clear-data"): (401, 401, {403}, {403}, {403}),
    ("GET", "/api/communities"): (401, 401, {200}, {200}, {200}),
    ("POST", "/api/community/create"): (401, 401, {403}, {403}, {403}),
    ("GET", "/api/community/members"): (401, 401, {403}, {200, 400}, {200, 400}),
    ("POST", "/api/community/members/<membership_id>/approve"): (401, 401, {403}, {200, 400, 404}, {200, 400, 404}),
    ("POST", "/api/community/members/<membership_id>/reject"): (401, 401, {403}, {200, 400, 404}, {200, 400, 404}),
    ("POST", "/api/community/memberships/<membership_id>/approve"): (401, 401, {403}, {200, 400, 404}, {200, 400, 404}),
    ("POST", "/api/community/memberships/<membership_id>/reject"): (401, 401, {403}, {200, 400, 404}, {200, 400, 404}),
    ("GET", "/api/export"): (401, 401, {403}, {200, 500}, {200, 500}),
    ("GET", "/api/export/adult/excel"): (401, 401, {403}, {200, 500}, {200, 500}),
    ("GET", "/api/export/paediatric/excel"): (401, 401, {403}, {200, 500}, {200, 500}),
    ("GET", "/api/records"): (401, 401, {200}, {200}, {200}),
    ("POST", "/api/records"): (401, 401, {400, 201}, {400, 201}, {403, 400, 201}),
    ("GET", "/api/records/<record_id>"): (401, 401, {403, 404}, {403, 404}, {200}),
    ("PUT", "/api/records/<record_id>"): (401, 401, {403}, {403}, {200, 400}),
    ("DELETE", "/api/records/<record_id>"): (401, 401, {403}, {403}, {200}),
    ("POST", "/api/records/<record_id>/lock"): (401, 401, {403, 404}, {403, 404}, {200}),
    ("POST", "/api/records/<record_id>/unlock"): (401, 401, {403, 404}, {403, 404}, {200}),
    ("POST", "/api/reset-demo"): (401, 401, {403}, {403}, {403}),
    ("POST", "/api/sync/supabase"): (401, 401, {403}, {200, 400}, {200, 400}),
    ("GET", "/api/usage"): (401, 401, {403}, {200}, {200}),
    ("GET", "/api/usage/ledger"): (401, 401, {403}, {200}, {200}),
}

ADMIN_PURPOSE_ROUTES = {
    ("POST", "/api/admin/ai-pause"),
    ("GET", "/api/admin/billing"),
    ("POST", "/api/admin/cleanup-expired-reservations"),
    ("GET", "/api/admin/held-reservations"),
    ("POST", "/api/admin/reconcile-reservation"),
    ("POST", "/api/ai/pause"),
    ("POST", "/api/camps"),
    ("PUT", "/api/camps/<camp_id>"),
    ("DELETE", "/api/camps/<camp_id>"),
    ("POST", "/api/camps/<camp_id>/archive"),
    ("GET", "/api/camps/<camp_id>/export"),
    ("GET", "/api/camps/<camp_id>/export/excel"),
    ("POST", "/api/clear-data"),
    ("POST", "/api/community/create"),
    ("GET", "/api/community/members"),
    ("POST", "/api/community/members/<membership_id>/approve"),
    ("POST", "/api/community/members/<membership_id>/reject"),
    ("POST", "/api/community/memberships/<membership_id>/approve"),
    ("POST", "/api/community/memberships/<membership_id>/reject"),
    ("GET", "/api/export"),
    ("GET", "/api/export/adult/excel"),
    ("GET", "/api/export/paediatric/excel"),
    ("POST", "/api/reset-demo"),
    ("POST", "/api/sync/supabase"),
    ("GET", "/api/usage"),
    ("GET", "/api/usage/ledger"),
}

DEFECT_XFAILS = {}


@pytest.fixture(scope="function")
def matrix_env(tmp_path, monkeypatch):
    db = str(tmp_path / "matrix.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "route-matrix-jwt-secret-key-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.create_camp("Camp A", 10, "2026-11-26", camp_id="camp_a", community_id="comm_a", db_path=db)
    database.create_camp("Camp B", 10, "2026-11-26", camp_id="camp_b", community_id="comm_b", db_path=db)
    database.insert_record({"id": "rec_a", "camp_id": "camp_a", "community_id": "comm_a", "person_name": "PA", "status": "needs_review"}, db_path=db)
    database.insert_record({"id": "rec_b", "camp_id": "camp_b", "community_id": "comm_b", "person_name": "PB", "status": "needs_review"}, db_path=db)
    database.get_or_create_doctor(email="wa@a.org", full_name="WA", auth_id="wa", community_id="comm_a", community_role="worker", db_path=db)
    database.get_or_create_doctor(email="aa@a.org", full_name="AA", auth_id="aa", community_id="comm_a", community_role="community_admin", db_path=db)
    database.get_or_create_doctor(email="ab@b.org", full_name="AB", auth_id="ab", community_id="comm_b", community_role="community_admin", db_path=db)

    tokens = {
        "wrkA": create_access_token(user_id="wa", role="worker", org_id="comm_a", email="wa@a.org"),
        "admA": create_access_token(user_id="aa", role="community_admin", org_id="comm_a", email="aa@a.org"),
        "admB": create_access_token(user_id="ab", role="community_admin", org_id="comm_b", email="ab@b.org"),
    }
    return app, app.test_client(), tokens


def _materialize_url(rule_str):
    return (
        rule_str.replace("<camp_id>", "camp_b")
        .replace("<record_id>", "rec_b")
        .replace("<file_id>", "file_b")
        .replace("<student_id>", "stud_b")
        .replace("<invite_id>", "inv_b")
        .replace("<membership_id>", "mem_b")
        .replace("<invoice_id>", "inv_b")
        .replace("<form_id>", "form_b")
        .replace("<template_id>", "tpl_adult_history_v9_1")
    )


def test_every_non_public_route_requires_auth(matrix_env):
    """All non-public /api/ routes in app.url_map must return 401 without a token or with an invalid token."""
    app, client, _ = matrix_env
    for rule in app.url_map.iter_rules():
        rs = str(rule)
        if not rs.startswith("/api/") or rs in PUBLIC_PATHS:
            continue
        url = _materialize_url(rs)
        for m in sorted(x for x in rule.methods if x in ("GET", "POST", "PUT", "DELETE")):
            r0 = client.open(url, method=m)
            ri = client.open(url, method=m, headers={"Authorization": "Bearer invalid.jwt.token"})
            assert r0.status_code == 401, f"{m} {rs} no-token returned {r0.status_code}"
            assert ri.status_code == 401, f"{m} {rs} bad-token returned {ri.status_code}"


@pytest.mark.parametrize(
    "method,rule_str,expected",
    [
        pytest.param(
            m,
            rs,
            exp,
            marks=pytest.mark.xfail(strict=True, reason=DEFECT_XFAILS[(m, rs)]) if (m, rs) in DEFECT_XFAILS else (),
        )
        for (m, rs), exp in sorted(EXPECTED_NON_PUBLIC_ROUTES.items())
    ],
)
def test_route_matrix_role_and_tenant_enforcement(matrix_env, method, rule_str, expected):
    _, client, tokens = matrix_env
    exp_no, exp_bad, exp_wa, exp_aa, exp_ab = expected
    url = _materialize_url(rule_str)

    assert client.open(url, method=method).status_code == exp_no
    assert client.open(url, method=method, headers={"Authorization": "Bearer bad.tok"}).status_code == exp_bad
    wrk_status = client.open(url, method=method, headers={"Authorization": f"Bearer {tokens['wrkA']}"}).status_code
    assert wrk_status in exp_wa
    if (method, rule_str) in ADMIN_PURPOSE_ROUTES:
        assert not (200 <= wrk_status < 300), f"Admin-purpose route {method} {rule_str} returned {wrk_status} for worker"
    assert client.open(url, method=method, headers={"Authorization": f"Bearer {tokens['admA']}"}).status_code in exp_aa
    assert client.open(url, method=method, headers={"Authorization": f"Bearer {tokens['admB']}"}).status_code in exp_ab

