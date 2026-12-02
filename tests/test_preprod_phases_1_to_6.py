"""Integration tests for Pre-Production Phases 1-6 fixes."""

import json
import time
from unittest.mock import MagicMock, patch

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token
from backend.services.supabase_service import SupabaseService


def _setup_env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "preprod_test.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setenv("JWT_SECRET", "preprod_test_jwt_secret_at_least_32_bytes_long")
    database.init_db(db_file)
    app = create_app(db_path=db_file, database_backend="sqlite")
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False
    return app, app.test_client(), db_file


def test_auth_me_and_analytics_tenant_isolation_and_zero_fake_fallbacks(tmp_path, monkeypatch):
    _, client, db = _setup_env(tmp_path, monkeypatch)
    database.get_or_create_doctor("adm_a@t.org", "Admin A", auth_id="adm_a", community_id="comm_a", community_role="community_admin", db_path=db)
    database.get_or_create_doctor("wrk_a@t.org", "Worker A", auth_id="wrk_a", community_id="comm_a", community_role="worker", db_path=db)
    database.get_or_create_doctor("adm_b@t.org", "Admin B", auth_id="adm_b", community_id="comm_b", community_role="community_admin", db_path=db)
    database.create_camp("Camp A", 20, "2026-11-28", camp_id="camp_a", community_id="comm_a", db_path=db)
    database.create_camp("Camp B", 20, "2026-11-28", camp_id="camp_b", community_id="comm_b", db_path=db)

    tok_adm_a = create_access_token("adm_a", role="community_admin", org_id="comm_a", email="adm_a@t.org")
    tok_wrk_a = create_access_token("wrk_a", role="worker", org_id="comm_a", email="wrk_a@t.org")
    tok_adm_b = create_access_token("adm_b", role="community_admin", org_id="comm_b", email="adm_b@t.org")

    # 1. /api/auth/me returns authoritative role & community
    r_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok_wrk_a}"})
    assert r_me.status_code == 200
    assert r_me.get_json()["role"] == "worker"
    assert "comm_a" in r_me.get_json()["communities"]

    # 2. Empty camp analytics must return 0% (no fake 62/24/14 fallbacks)
    r_empty = client.get("/api/camps/camp_a/analytics", headers={"Authorization": f"Bearer {tok_adm_a}"})
    assert r_empty.status_code == 200
    d_empty = r_empty.get_json()
    assert d_empty["total_patients"] == 0
    assert d_empty["bp_normal_pct"] == 0.0
    assert d_empty["bmi_normal_pct"] == 0.0
    assert d_empty["dental_caries_pct"] == 0.0
    assert d_empty["vision_deficit_pct"] == 0.0

    # 3. Seed paediatric record in Camp A and another in Camp B
    database.insert_record({
        "id": "rec_a_1",
        "camp_id": "camp_a",
        "community_id": "comm_a",
        "scanned_by": "wrk_a",
        "person_name": "Child A",
        "age": "10",
        "gender": "Male",
        "height": "140",
        "weight": "34",
        "blood_pressure": "105/68",
        "spinal_caliper_atr": "6",
        "is_paediatric": 1,
        "target_group": "paediatric",
        "quality_bypassed": 1,
        "status": "needs_review",
        "structured_record": {
            "health_assessment": {"spinal_caliper_atr": "6"},
            "dental": {"normal": "Abnormal", "abnormality": "Caries"},
            "vision": {"distant_vision_right": "6/12", "distant_vision_left": "6/6"},
            "referral": {"specialist_referred_to": "Dental OPD"},
        },
    }, db_path=db)
    database.insert_record({
        "id": "rec_b_1",
        "camp_id": "camp_b",
        "community_id": "comm_b",
        "scanned_by": "adm_b",
        "person_name": "Child B",
        "age": "12",
        "gender": "Female",
        "status": "reviewed",
    }, db_path=db)

    # Global /api/analytics for Admin A must only count comm_a (1 patient, NOT 2)
    r_all_a = client.get("/api/analytics", headers={"Authorization": f"Bearer {tok_adm_a}"})
    assert r_all_a.status_code == 200
    da = r_all_a.get_json()
    assert da["total_patients"] == 1
    assert da["atr_flagged_count"] == 1
    assert da["dental_caries_pct"] == 100.0
    assert da["vision_deficit_pct"] == 100.0

    # 4. Admin notifications & worker activity monitoring
    r_notif = client.get("/api/community/notifications?community_id=comm_a", headers={"Authorization": f"Bearer {tok_adm_a}"})
    assert r_notif.status_code == 200
    dn = r_notif.get_json()
    assert dn["quality_alerts_count"] == 1
    assert dn["needs_review_count"] == 1

    r_act = client.get("/api/community/worker-activity?community_id=comm_a", headers={"Authorization": f"Bearer {tok_adm_a}"})
    assert r_act.status_code == 200
    workers = r_act.get_json()["workers"]
    wrk_row = next(w for w in workers if w["user_id"] == "wrk_a")
    assert wrk_row["total_scans"] == 1
    assert wrk_row["quality_bypassed_count"] == 1

    # Worker forbidden from admin monitoring/notifications
    assert client.get("/api/community/notifications?community_id=comm_a", headers={"Authorization": f"Bearer {tok_wrk_a}"}).status_code == 403
    assert client.get("/api/community/worker-activity?community_id=comm_a", headers={"Authorization": f"Bearer {tok_wrk_a}"}).status_code == 403
    # Cross-org admin blocked
    assert client.get("/api/community/worker-activity?community_id=comm_a", headers={"Authorization": f"Bearer {tok_adm_b}"}).status_code == 403


def test_bulk_supabase_sync_batches_requests(tmp_path):
    db_file = str(tmp_path / "bulk_sync.db")
    database.init_db(db_file)
    database.create_camp("Bulk Camp", 100, "2026-11-28", camp_id="camp_bulk", community_id="comm_bulk", db_path=db_file)
    for i in range(120):
        database.insert_record({
            "id": f"rec_bulk_{i}",
            "camp_id": "camp_bulk",
            "community_id": "comm_bulk",
            "person_name": f"Patient {i}",
            "status": "needs_review",
        }, db_path=db_file)

    svc = SupabaseService(url="https://example.supabase.co", key="service_role_key_placeholder")
    mock_resp = MagicMock(status_code=201)
    with patch.object(svc._session, "post", return_value=mock_resp) as mock_post:
        res = svc.sync_from_sqlite(db_file)
    assert res["camps"] == 1
    assert res["records"] == 120
    # 1 batch for 1 camp + 3 batches of 50 for 120 records = 4 HTTP calls (instead of 121!)
    assert mock_post.call_count == 4


def test_async_extraction_job_lifecycle(tmp_path, monkeypatch):
    _, client, db = _setup_env(tmp_path, monkeypatch)
    database.get_or_create_doctor("adm_ex@t.org", "Admin Ex", auth_id="adm_ex", community_id="comm_ex", community_role="community_admin", db_path=db)
    tok = create_access_token("adm_ex", role="community_admin", org_id="comm_ex", email="adm_ex@t.org")

    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (600, 800), color="white").save(buf, format="JPEG")
    img_bytes = buf.getvalue()

    fake_extract = {
        "success": True,
        "data": {"person_name": "Async Child", "age": "9"},
        "person_name": "Async Child",
        "timings": {"image_preprocessing_ms": 12.0, "claude_api_ms": 50.0, "normalization_ms": 5.0},
        "usage": {"tokens_in": 100, "tokens_out": 50},
    }

    with patch("backend.app.ai_extract", return_value=fake_extract):
        r_start = client.post(
            "/api/extract?async=1",
            headers={"Authorization": f"Bearer {tok}", "X-Quality-Bypassed": "1"},
            data={
                "page1": (io.BytesIO(img_bytes), "p1.jpg", "image/jpeg"),
                "page2": (io.BytesIO(img_bytes), "p2.jpg", "image/jpeg"),
                "camp_id": "camp_default",
            },
            content_type="multipart/form-data",
        )
        assert r_start.status_code == 202
        job_id = r_start.get_json()["job_id"]

        final_job = None
        for _ in range(30):
            r_poll = client.get(f"/api/extract/jobs/{job_id}", headers={"Authorization": f"Bearer {tok}"})
            assert r_poll.status_code == 200
            final_job = r_poll.get_json()
            if final_job["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)

        assert final_job["status"] == "completed"
        assert final_job["result"]["person_name"] == "Async Child"


def test_four_concurrent_async_extractions_run_in_parallel_with_deferred_preflight(tmp_path, monkeypatch):
    """Four simultaneous users running async bypass scans execute truly concurrently and populate urls + quality."""
    import io
    import threading
    from PIL import Image
    from backend import database
    from backend.app import create_app
    from backend.services.auth_service import create_access_token

    db = str(tmp_path / "concurrent4.db")
    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("JWT_SECRET", "concurrent_test_jwt_secret_key_32chars!!")
    monkeypatch.setenv("AI_CONCURRENCY_MAX_WORKERS", "4")
    database.init_db(db)

    app = create_app(db_path=db)
    app.config["TESTING"] = True
    database.get_or_create_doctor("adm_c@t.org", "Admin C", auth_id="adm_c", community_id="comm_c", community_role="community_admin", db_path=db)
    tok = create_access_token("adm_c", role="community_admin", org_id="comm_c", email="adm_c@t.org")

    buf = io.BytesIO()
    Image.new("RGB", (600, 800), color="white").save(buf, format="JPEG")
    img_bytes = buf.getvalue()

    barrier = threading.Barrier(4, timeout=5.0)
    active_lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def _parallel_ai_extract(**kwargs):
        with active_lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        try:
            barrier.wait()
            return {
                "success": True,
                "data": {"person_name": f"Child {kwargs.get('record_id', 'x')[-4:]}", "age": "10"},
                "timings": {"image_preprocessing_ms": 2.0, "claude_api_ms": 40.0, "normalization_ms": 2.0},
                "usage": {"tokens_in": 100, "tokens_out": 40},
            }
        finally:
            with active_lock:
                state["active"] -= 1

    with patch("backend.app.ai_extract", side_effect=_parallel_ai_extract):
        job_ids = []
        client = app.test_client()
        for idx in range(4):
            r_start = client.post(
                "/api/extract?async=1",
                headers={"Authorization": f"Bearer {tok}", "X-Quality-Bypassed": "1"},
                data={
                    "page1": (io.BytesIO(img_bytes), f"p1_{idx}.jpg", "image/jpeg"),
                    "page2": (io.BytesIO(img_bytes), f"p2_{idx}.jpg", "image/jpeg"),
                    "camp_id": "camp_default",
                    "record_id": f"rec_conc_{idx}",
                },
                content_type="multipart/form-data",
            )
            assert r_start.status_code == 202
            job_ids.append(r_start.get_json()["job_id"])

        completed = []
        for jid in job_ids:
            final_job = None
            for _ in range(60):
                r_poll = client.get(f"/api/extract/jobs/{jid}", headers={"Authorization": f"Bearer {tok}"})
                assert r_poll.status_code == 200
                final_job = r_poll.get_json()
                if final_job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
            assert final_job is not None
            assert final_job["status"] == "completed"
            assert final_job["result"]["page1_url"].startswith("/api/files/")
            assert final_job["result"]["page2_url"].startswith("/api/files/")
            assert "page1" in final_job["result"]["quality"]
            completed.append(final_job)

    assert len(completed) == 4
    assert state["peak"] == 4
