"""Wrap-up 4 Phase B tests: clinical and data integrity (B1, B3, B4, B5, B6)."""

import io
import logging
from unittest.mock import patch

import openpyxl
import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


@pytest.fixture
def phase_b_env(tmp_path, monkeypatch):
    db = str(tmp_path / "w4_phase_b.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "wrapup4-phase-b-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.create_camp("Camp B1", 50, "2026-11-26", camp_id="camp_b1", community_id="comm_b1", db_path=db)
    database.get_or_create_doctor(
        email="adm_b1@test.org", full_name="Admin B1", auth_id="adm_b1",
        community_id="comm_b1", community_role="community_admin", db_path=db,
    )
    tok = create_access_token(user_id="adm_b1", role="community_admin", org_id="comm_b1", email="adm_b1@test.org")
    return app, app.test_client(), db, {"Authorization": f"Bearer {tok}"}


def test_b1_paediatric_recalculation_bmi_atr_age_and_export(phase_b_env):
    """B1 (DEFECT-GAP-50): PUT /api/records/<id> recomputes BMI, ATR alerts, age screening_status, and export."""
    _, client, db, hdr = phase_b_env
    database.insert_record(
        {
            "id": "rec_b1",
            "camp_id": "camp_b1",
            "community_id": "comm_b1",
            "person_name": "Kiran Test",
            "age": 8,
            "gender": "Female",
            "height": "125",
            "weight": "25",
            "blood_pressure": "90/55",
            "is_paediatric": True,
            "target_group": "paediatric",
            "status": "needs_review",
            "scanned_by": "adm_b1",
        },
        db_path=db,
    )

    # 1. Edit weight -> BMI class changes (Severely Thin)
    r1 = client.put("/api/records/rec_b1", json={"weight": "12"}, headers=hdr)
    assert r1.status_code == 200
    ps1 = r1.get_json()["paediatric_screening"]
    assert ps1["bmi_classification"] == "Severely Thin"

    # 2. ATR 4 -> 5 creates advisory alert; 5 -> 4 removes it
    r2 = client.put("/api/records/rec_b1", json={"weight": "25", "atr_degrees": 4}, headers=hdr)
    assert r2.status_code == 200
    assert not any("Scoliosis" in a for a in r2.get_json()["paediatric_screening"]["paediatric_alerts"])

    r3 = client.put("/api/records/rec_b1", json={"atr_degrees": 5}, headers=hdr)
    assert r3.status_code == 200
    assert any("Scoliosis" in a for a in r3.get_json()["paediatric_screening"]["paediatric_alerts"])

    r4 = client.put("/api/records/rec_b1", json={"atr_degrees": 4}, headers=hdr)
    assert r4.status_code == 200
    assert not any("Scoliosis" in a for a in r4.get_json()["paediatric_screening"]["paediatric_alerts"])

    # 3. Removing age toggles screening_status -> incomplete; restoring age -> complete
    r5 = client.put("/api/records/rec_b1", json={"age": None}, headers=hdr)
    assert r5.status_code == 200
    assert r5.get_json()["paediatric_screening"]["screening_status"] == "incomplete"

    r6 = client.put("/api/records/rec_b1", json={"age": 8, "atr_degrees": 9}, headers=hdr)
    assert r6.status_code == 200
    assert r6.get_json()["paediatric_screening"]["screening_status"] == "complete"
    assert any("Scoliosis" in a for a in r6.get_json()["paediatric_screening"]["paediatric_alerts"])

    # Remove alert again and approve -> GET and Excel export must have no stale alert
    r7 = client.put("/api/records/rec_b1", json={"atr_degrees": 2}, headers=hdr)
    assert r7.status_code == 200
    assert not any("Scoliosis" in a for a in r7.get_json()["paediatric_screening"]["paediatric_alerts"])
    assert client.post("/api/records/rec_b1/approve", json={}, headers=hdr).status_code == 200

    r_get = client.get("/api/records/rec_b1", headers=hdr).get_json()
    assert not any("Scoliosis" in a for a in r_get.get("paediatric_screening", {}).get("paediatric_alerts", []))

    r_exp = client.get("/api/camps/camp_b1/export", headers=hdr)
    assert r_exp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_exp.data), read_only=True)
    export_text = " ".join(
        str(cell) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for cell in row if cell is not None
    )
    assert "Scoliosis Screen" not in export_text


def test_b3_unknown_camp_rejected_on_post_records(phase_b_env):
    """B3 (DEFECT-REC-01): POST /api/records with unknown camp_id returns 404 and creates nothing."""
    _, client, db, hdr = phase_b_env
    res = client.post(
        "/api/records",
        json={"camp_id": "nonexistent_camp_xyz", "person_name": "Ghost Patient"},
        headers=hdr,
    )
    assert res.status_code in (400, 404)
    assert database.get_camp_by_id("nonexistent_camp_xyz", db_path=db) is None


def test_b4_extract_error_safe_and_no_partial_record(phase_b_env, caplog):
    """B4 (DEFECT-GAP-41): /api/extract timeout/error/malformed returns safe JSON, logs no PHI, saves nothing."""
    _, client, db, hdr = phase_b_env
    before_count = len(database.list_records(camp_id="camp_b1", db_path=db))

    for effect in (
        TimeoutError("Claude read timeout"),
        RuntimeError("Claude 500 error for Patient SecretName"),
        "not-a-dict",
        {"success": False, "error": "incomplete"},
    ):
        data = {
            "student_form": (io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 100), "sf.jpg", "image/jpeg"),
            "health_assessment": (io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 100), "ha.jpg", "image/jpeg"),
            "camp_id": "camp_b1",
            "quality_bypassed": "1",
        }
        with caplog.at_level(logging.ERROR):
            with patch("backend.app.ai_extract", side_effect=effect if isinstance(effect, Exception) else None, return_value=None if isinstance(effect, Exception) else effect):
                res = client.post("/api/extract", data=data, content_type="multipart/form-data", headers=hdr)
        assert res.status_code >= 400
        body = res.get_data(as_text=True)
        assert "Traceback" not in body
        assert "SecretName" not in body

    assert "SecretName" not in caplog.text
    after_count = len(database.list_records(camp_id="camp_b1", db_path=db))
    assert after_count == before_count


def test_b5_duplicate_submit_no_duplicate_records(phase_b_env):
    """B5 (DEFECT-DUP-01 closed for idempotent UUID v4 id): same id twice -> 1 row (no-id still creates new row)."""
    import uuid
    _, client, db, hdr = phase_b_env
    draft_id = str(uuid.uuid4())
    payload = {"id": draft_id, "camp_id": "camp_b1", "person_name": "Duplicate Child", "age": 9, "gender": "Male"}
    r1 = client.post("/api/records", json=payload, headers=hdr)
    r2 = client.post("/api/records", json=payload, headers=hdr)
    assert r1.status_code == 201
    assert r2.status_code == 200
    assert r2.get_json().get("idempotent_replay") is True
    recs = [r for r in database.list_records(camp_id="camp_b1", db_path=db) if r.get("person_name") == "Duplicate Child"]
    assert len(recs) == 1


def test_b6_edit_approve_consistency_and_no_phi_on_error(phase_b_env, caplog):
    """B6: (a) Edit then approve matches GET and export; (b) 400/422 errors do not leak planted PHI."""
    _, client, db, hdr = phase_b_env
    database.insert_record(
        {
            "id": "rec_b6",
            "camp_id": "camp_b1",
            "community_id": "comm_b1",
            "person_name": "Initial Child",
            "age": 10,
            "gender": "Male",
            "is_paediatric": True,
            "target_group": "paediatric",
            "status": "needs_review",
            "scanned_by": "adm_b1",
        },
        db_path=db,
    )
    assert client.put("/api/records/rec_b6", json={"person_name": "Approved B6 Child"}, headers=hdr).status_code == 200
    assert client.post("/api/records/rec_b6/approve", json={}, headers=hdr).status_code == 200
    r_get = client.get("/api/records/rec_b6", headers=hdr).get_json()
    assert r_get["person_name"] == "Approved B6 Child"
    assert r_get["status"] == "approved"

    wb = openpyxl.load_workbook(io.BytesIO(client.get("/api/camps/camp_b1/export", headers=hdr).data), read_only=True)
    export_text = " ".join(
        str(cell) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for cell in row if cell is not None
    )
    assert "Approved B6 Child" in export_text

    # (b) Failing request with planted PHI must not echo PHI in response or logs
    phi_name = "PHI_SECRET_NAME_9911"
    phi_dob = "2014-05-19"
    phi_phone = "9876501234"
    with caplog.at_level(logging.INFO):
        r_bad = client.post(
            "/api/records",
            json={"camp_id": "missing_camp_b6", "person_name": phi_name, "dob": phi_dob, "phone": phi_phone},
            headers=hdr,
        )
    assert r_bad.status_code in (400, 404, 422)
    resp_text = r_bad.get_data(as_text=True)
    for secret_phi in (phi_name, phi_dob, phi_phone):
        assert secret_phi not in resp_text
        assert secret_phi not in caplog.text
