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


def test_postgres_get_record_hydrates_stringified_json_fields():
    """Ensure records returned from PostgreSQL parse stringified structured_record/arrays into objects."""
    import json
    from unittest.mock import MagicMock
    from backend.services.postgres_service import PostgresService

    svc = PostgresService(url="https://example.supabase.co", key="test_key")
    mock_empty = MagicMock()
    mock_empty.status_code = 200
    mock_empty.json.return_value = []

    sr_payload = {
        "personal_information": {"full_name": {"value": "ADITI JAIN"}, "age": {"value": "4"}},
        "medical_history": {"known_allergies": {"value": "No"}},
        "family_history": {"family_adults_count": {"value": "4"}},
    }
    mock_rec = MagicMock()
    mock_rec.status_code = 200
    mock_rec.json.return_value = [{
        "id": "rec_str_1",
        "person_name": "ADITI JAIN",
        "structured_record": json.dumps(sr_payload),
        "original_ai_extraction": json.dumps(json.dumps(sr_payload)),
        "missing_fields": json.dumps(["blood_pressure"]),
        "uncertain_fields": json.dumps(["admission_id"]),
    }]

    svc._session.get = MagicMock(side_effect=[mock_empty, mock_empty, mock_rec])
    rec = svc.get_record_by_id("rec_str_1")
    assert isinstance(rec["structured_record"], dict)
    assert rec["structured_record"]["medical_history"]["known_allergies"]["value"] == "No"
    assert isinstance(rec["original_ai_extraction"], dict)
    assert rec["missing_fields"] == ["blood_pressure"]
    assert rec["uncertain_fields"] == ["admission_id"]


def test_postgres_sanitize_and_update_record_coerces_units_dates_and_fk():
    """Ensure update_record coerces unit strings/blanks/DD-MM-YYYY dates and strips non-UUID FK values."""
    from unittest.mock import MagicMock
    from backend.services.postgres_service import PostgresService, sanitize_for_table

    clean = sanitize_for_table("paediatric_records", {
        "person_name": "ADITI JAIN",
        "age": "",
        "height": "109 cm",
        "weight": "15.9 kg",
        "bmi": "13.4",
        "pulse": "",
        "spinal_caliper_atr": "10°",
        "dob": "05/06/2021",
        "reviewed_by": "Ink2Insights",
        "approved_by": "11111111-1111-1111-1111-111111111111",
    })
    assert clean["age"] is None
    assert clean["height"] == 109.0
    assert clean["weight"] == 15.9
    assert clean["bmi"] == 13.4
    assert clean["pulse"] is None
    assert clean["spinal_caliper_atr"] == 10.0
    assert clean["dob"] == "2021-06-05"
    assert clean["reviewed_by"] == "Ink2Insights"
    assert clean["approved_by"] == "11111111-1111-1111-1111-111111111111"

    svc = PostgresService(url="https://example.supabase.co", key="test_key")
    svc.get_record_by_id = MagicMock(return_value={"id": "rec_u1", "is_paediatric": True, "camp_id": "c1", "community_id": "comm1"})
    svc.emit_camp_live_event = MagicMock()
    fk_409 = MagicMock(status_code=409, text='{"message":"violates foreign key constraint records_reviewed_by_fkey"}')
    ok_204 = MagicMock(status_code=204, text="")
    svc._session.patch = MagicMock(side_effect=[ok_204, fk_409, ok_204])

    updated = svc.update_record("rec_u1", {
        "person_name": "ADITI JAIN",
        "height": "109 cm",
        "weight": "15.9 kg",
        "reviewed_by": "22222222-2222-2222-2222-222222222222",
    })
    assert updated is not None
    assert svc._session.patch.call_count == 3


def test_review_endpoint_unlocks_via_postgres_without_sqlite(monkeypatch, tmp_path):
    """Ensure PUT /api/records/<id>/review succeeds in Postgres mode without hitting uninitialized SQLite tables."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod

    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    empty_sqlite = str(tmp_path / "empty_pg_mode.db")
    app = app_module.create_app(db_path=empty_sqlite, database_backend="postgresql")
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = True
    client = app.test_client()

    tok_adm = create_access_token(user_id="u_adm_rev", role="community_admin", org_id="comm_rev", email="adm@rev.org")
    monkeypatch.setattr(pg_mod.postgres_service, "get_doctor_by_email_or_auth", lambda ident: {"id": ident, "community_id": "comm_rev", "community_role": "community_admin"})
    monkeypatch.setattr(pg_mod.postgres_service, "get_record_by_id", lambda rid: {"id": rid, "person_name": "KAVI", "community_id": "comm_rev", "status": "needs_review"})
    monkeypatch.setattr(pg_mod.postgres_service, "update_reviewed_record", lambda rid, upd, rev: {"id": rid, "person_name": "KAVI", "status": "reviewed", "version": 2})

    unlock_calls = []
    monkeypatch.setattr(pg_mod.postgres_service, "unlock_record", lambda rid, doc=None: unlock_calls.append((rid, doc)) or True)

    res = client.put("/api/records/rec_rev_1/review", json={"person_name": "KAVI", "uncertain_fields": []}, headers={"Authorization": f"Bearer {tok_adm}"})
    assert res.status_code == 200
    assert res.get_json()["status"] == "reviewed"
    assert len(unlock_calls) == 1


def test_export_ticket_and_analytics_pdf_export_work_under_backend_package(monkeypatch):
    """Ensure /api/export/ticket and /api/analytics/export?format=pdf&ticket=... import auth_service cleanly."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod

    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    app = app_module.create_app(database_backend="postgresql")
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = True
    client = app.test_client()

    tok_adm = create_access_token(user_id="u_adm_exp", role="community_admin", org_id="comm_exp", email="adm@exp.org")
    monkeypatch.setattr(pg_mod.postgres_service, "get_doctor_by_email_or_auth", lambda ident: {"id": ident, "community_id": "comm_exp", "community_role": "community_admin"})
    monkeypatch.setattr(pg_mod.postgres_service, "get_camp_analytics", lambda camp_id=None, community_ids=None: {"total_patients": 2, "reviewed": 2, "needs_review": 0, "failed": 0})
    monkeypatch.setattr(app.supabase_service, "get_user_communities", lambda uid: [{"community_id": "comm_exp", "role": "community_admin", "status": "active"}])

    r_ticket = client.post("/api/export/ticket", headers={"Authorization": f"Bearer {tok_adm}"})
    assert r_ticket.status_code == 200
    ticket = r_ticket.get_json()["ticket"]

    r_pdf = client.get(f"/api/analytics/export?format=pdf&ticket={ticket}")
    assert r_pdf.status_code == 200
    assert r_pdf.content_type == "application/pdf"
    assert r_pdf.data.startswith(b"%PDF-")


def test_admin_billing_returns_ai_cost_and_token_breakdown(monkeypatch):
    """Ensure /api/admin/billing returns per-scan INR, totals, why_this_cost, and where_tokens_go."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    from backend.services import postgres_service as pg_mod
    from backend.services.unified_pipeline import build_ai_cost_summary

    summary = build_ai_cost_summary(
        total_records=3,
        usage_events=[
            {
                "record_id": "rec_1",
                "person_name": "Aarav",
                "tokens_in": 12000,
                "tokens_out": 2600,
                "cost_rs": 7.28,
                "calls": [{"success": True, "tokens_in": 12000, "tokens_out": 2600}],
            },
            {
                "record_id": "rec_1",
                "person_name": "Aarav",
                "tokens_in": 12000,
                "tokens_out": 2600,
                "cost_rs": 7.28,
                "calls": [
                    {"success": True, "tokens_in": 6000, "tokens_out": 1300},
                    {"success": True, "tokens_in": 6000, "tokens_out": 1300},
                ],
            },
        ],
        usd_inr=97.0,
    )
    assert summary["totals"]["metered_scans"] == 2
    assert summary["totals"]["unmetered_scans"] == 1
    assert summary["per_scan"]["is_measured"] is True
    assert summary["per_scan"]["cost_inr"] > 0
    where_map = {w["key"]: w for w in summary["where_tokens_go"]}
    assert where_map["retake_rescan"]["calls"] == 1
    assert where_map["json_retries"]["calls"] == 1
    assert where_map["non_ai_ops"]["cost_inr"] == 0.0

    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)
    app = app_module.create_app(database_backend="postgresql")
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = True
    client = app.test_client()

    tok_adm = create_access_token(user_id="u_adm_bill", role="community_admin", org_id="comm_bill", email="adm@bill.org")
    monkeypatch.setattr(pg_mod.postgres_service, "get_doctor_by_email_or_auth", lambda ident: {"id": ident, "community_id": "comm_bill", "community_role": "community_admin"})
    monkeypatch.setattr(app.supabase_service, "get_user_communities", lambda uid: [{"community_id": "comm_bill", "role": "community_admin", "status": "active"}])
    monkeypatch.setattr(pg_mod.postgres_service, "get_admin_ai_billing_summary", lambda comms: summary)

    r_bill = client.get("/api/admin/billing", headers={"Authorization": f"Bearer {tok_adm}"})
    assert r_bill.status_code == 200
    body = r_bill.get_json()
    assert body["per_scan"]["cost_inr"] == summary["per_scan"]["cost_inr"]
    assert len(body["where_tokens_go"]) == 5


def test_supabase_circuit_breaker_resists_transient_glitches_and_self_heals(monkeypatch):
    """Single/double transient errors do not lock out Supabase; 3 failures open breaker and try_recover heals it."""
    import time
    import requests as req_mod
    from unittest.mock import MagicMock
    from backend.services.supabase_service import SupabaseService
    from backend.services.postgres_service import PostgresService

    svc = SupabaseService(url="https://example.supabase.co", key="service_role_key")
    assert svc.is_available() is True

    # Verify idempotent GET/HEAD/OPTIONS retry adapter is mounted cleanly without retrying POSTs
    for s_obj in (svc._session, PostgresService(url="https://example.supabase.co", key="k")._session):
        adapter = s_obj.get_adapter("https://example.supabase.co/rest/v1/")
        assert adapter.max_retries.total == 2
        assert "GET" in adapter.max_retries.allowed_methods
        assert "POST" not in adapter.max_retries.allowed_methods

    # 4xx client errors never increment failures or open circuit breaker
    resp_400 = MagicMock(status_code=400)
    err_400 = req_mod.HTTPError("400 Bad Request", response=resp_400)
    svc._record_failure(err_400)
    assert svc._failure_count == 0
    assert svc.is_available() is True

    # 1st and 2nd transient errors must NOT lock out Supabase
    svc._record_failure(req_mod.ConnectionError("Max retries exceeded (RemoteDisconnected)"))
    assert svc._failure_count == 1
    assert svc.is_available() is True

    svc._record_failure(req_mod.ReadTimeout("Read timed out"))
    assert svc._failure_count == 2
    assert svc.is_available() is True

    # A successful call resets consecutive failure counter
    svc._record_success()
    assert svc._failure_count == 0

    # 3 consecutive failures open the circuit breaker cleanly
    for _ in range(3):
        svc._record_failure(req_mod.ConnectionError("Max retries exceeded (ConnectionError)"), cooldown=10.0)
    assert svc.is_available() is False
    assert svc._circuit_open_until > time.time()

    # Fast-forward past probe debounce interval and verify try_recover() heals on 200
    svc._last_probe_at = time.monotonic() - 5.0
    svc._session.get = MagicMock(return_value=MagicMock(status_code=503))
    assert svc.try_recover() is False
    assert svc.is_available() is False

    svc._last_probe_at = time.monotonic() - 5.0
    svc._session.get = MagicMock(return_value=MagicMock(status_code=200))
    assert svc.try_recover() is True
    assert svc.is_available() is True
    assert svc._failure_count == 0


def test_app_probes_recovery_before_503_supabase_unavailable(monkeypatch):
    """In non-test PG mode, enforce_auth_guard / /api/health / /api/status invoke try_recover before failing 503."""
    from unittest.mock import MagicMock
    from backend.services import postgres_service as pg_mod

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_BACKEND", "postgresql")
    monkeypatch.setattr(pg_mod.postgres_service, "assert_healthy", lambda: None)

    app = app_module.create_app(database_backend="postgresql")
    # Simulate non-test runtime temporarily so is_supabase_enabled() and try_recover_supabase() run
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    app.config["TESTING"] = False

    fake_sb = MagicMock()
    fake_sb.is_configured.return_value = True
    fake_sb.url = "https://example.supabase.co"
    state = {"up": False}
    fake_sb.is_available.side_effect = lambda: state["up"]

    def _recover():
        state["up"] = True
        return True

    fake_sb.try_recover.side_effect = _recover
    fake_sb.check_tables_exist.return_value = {"camps": True, "records": True}
    app.config["supabase_service"] = fake_sb

    client = app.test_client()
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.get_json()["database"] == "ok"
    fake_sb.try_recover.assert_called()

    # Reset down state and check enforce_auth_guard heals before 503 SUPABASE_UNAVAILABLE
    state["up"] = False
    r_camps = client.get("/api/camps")
    # Reaches auth guard -> 401 MISSING_TOKEN instead of 503 SUPABASE_UNAVAILABLE!
    assert r_camps.status_code == 401
    assert state["up"] is True


def test_pg_scan_hash_cache_and_chronological_retake_ordering():
    """PostgresService caches/retrieves 24h image hashes and build_ai_cost_summary marks newer repeat as Retake."""
    import json
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    from backend.services.postgres_service import PostgresService
    from backend.services.unified_pipeline import build_ai_cost_summary

    pg = PostgresService(url="https://example.supabase.co", key="test_key")
    org_uuid = "c86603d7-1916-4ee8-bcb8-28c73252fbd3"
    stored_payload = {}

    def _fake_post(url, headers=None, json=None, timeout=None):
        stored_payload.update(json or {})
        m = MagicMock(status_code=201)
        return m

    pg._session.post = MagicMock(side_effect=_fake_post)
    pg.save_scan_hash(
        image_hash="pair_hash_abc123",
        record_id="rec_pg_hash_1",
        org_id=org_uuid,
        result_data={
            "success": True,
            "data": {"person_name": "Lathika", "fields": {"person_name": ["Lathika", 0.98]}},
            "calls": [{"success": True, "tokens_in": 12000}],
        },
        page1_hash="p1_h",
        page2_hash="p2_h",
    )
    assert stored_payload["file_type"] == "scan_hash_cache"
    snap = json.loads(stored_payload["storage_path"])
    assert snap["page1_hash"] == "p1_h"
    assert snap["calls"] == []

    now_iso = datetime.now(timezone.utc).isoformat()
    pg._session.get = MagicMock(return_value=MagicMock(
        status_code=200,
        json=lambda: [{
            "id": stored_payload["id"],
            "record_id": "rec_pg_hash_1",
            "storage_path": stored_payload["storage_path"],
            "created_at": now_iso,
        }],
    ))
    hit = pg.get_recent_scan_by_hash("pair_hash_abc123", org_id=org_uuid)
    assert hit is not None
    assert hit["duplicate_suppressed"] is True
    assert hit["usage"]["cost_rs"] == 0.0
    retake_prior = pg.get_recent_record_scan_for_retake("rec_pg_hash_1", org_id=org_uuid)
    assert retake_prior is not None and retake_prior["page2_hash"] == "p2_h"

    # Chronological retake detection: newest scan (12:17:39) is Retake, older scan (12:17:22) is primary
    events_desc = [
        {"record_id": "rec_1", "person_name": "LATHIKA", "created_at": "2026-12-02T12:17:39Z", "tokens_in": 6000, "tokens_out": 800, "cost_rs": 3.0},
        {"record_id": "rec_1", "person_name": "LATHIKA", "created_at": "2026-12-02T12:17:22Z", "tokens_in": 11500, "tokens_out": 1600, "cost_rs": 5.6},
    ]
    summary = build_ai_cost_summary(total_records=1, usage_events=events_desc, usd_inr=97.0)
    assert summary["recent_scans"][0]["created_at"] == "2026-12-02T12:17:39Z"
    assert summary["recent_scans"][0]["is_retake"] is True
    assert summary["recent_scans"][1]["created_at"] == "2026-12-02T12:17:22Z"
    assert summary["recent_scans"][1]["is_retake"] is False


def test_pg_kill_switch_version_conflict_and_camp_code_fields():
    """Verify PostgresService ai_paused kill switch, list_camps_with_stats camp_code, narrow billing query, and version conflict."""
    from unittest.mock import MagicMock
    import pytest
    from backend.services.postgres_service import PostgresService

    pg = PostgresService(url="https://example.supabase.co", key="test_key")

    # 1. Kill switch persistence + check
    pg._session.post = MagicMock(return_value=MagicMock(status_code=201, json=lambda: [{"key": "ai_paused", "value": "true"}]))
    assert pg.set_ai_pause(paused=True) is True
    pg._session.get = MagicMock(return_value=MagicMock(status_code=200, json=lambda: [{"key": "ai_paused", "value": "true"}]))
    assert pg.get_ai_pause() is True

    # 2. list_camps_with_stats preserves camp_code and is_archived
    pg.list_camps = MagicMock(return_value=[{
        "id": "camp_1", "name": "School A", "date_str": "Today", "expected_records": 50,
        "camp_code": "CAMP-XYZ123", "is_archived": True, "community_id": "comm_1",
    }])
    pg._pg_pool = None
    pg._session.get = MagicMock(return_value=MagicMock(status_code=200, json=lambda: []))
    camps_stats = pg.list_camps_with_stats("comm_1")
    assert camps_stats[0]["camp_code"] == "CAMP-XYZ123"
    assert camps_stats[0]["is_archived"] is True

    # 3. update_record enforces expected_version conflict
    pg.get_record_by_id = MagicMock(return_value={"id": "rec_v", "is_paediatric": True, "version": 3, "camp_id": "camp_1", "community_id": "comm_1"})
    with pytest.raises(ValueError, match="VERSION_CONFLICT"):
        pg.update_record("rec_v", {"person_name": "Updated", "expected_version": 2})

    # 4. Billing summary uses narrow select=id,person_name instead of select=*
    observed_urls = []

    def _narrow_get(url, headers=None, timeout=None):
        observed_urls.append(url)
        if "select=id,person_name" in url:
            return MagicMock(status_code=200, headers={"Content-Range": "0-0/1"}, json=lambda: [{"id": "rec_1", "person_name": "Asha"}])
        return MagicMock(status_code=200, headers={}, json=lambda: [])

    pg._session.get = MagicMock(side_effect=_narrow_get)
    billing = pg.get_admin_ai_billing_summary(["comm_1"])
    assert billing["quota_used"] == 1
    assert any("select=id,person_name" in u for u in observed_urls)
