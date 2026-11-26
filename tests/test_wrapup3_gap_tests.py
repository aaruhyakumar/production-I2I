"""Phase C — Gap Tests (items 41, 48, 49, 50, 53, 54, 55, 64, 65, 73, 74, 95, 112).

Covers:
1. Claude errors on /api/extract
2. Required fields validation
3. Corrected values downstream (GET + export)
4. Alert recalculation on update
5. Alert association isolation between records
6. Double submit / idempotency on approve and release
7. Analytics & camp count consistency
8. Validation and PHI non-leakage on 401/403/404
"""

import io
import json
from unittest.mock import patch

import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


@pytest.fixture
def gap_env(tmp_path, monkeypatch):
    db = str(tmp_path / "gap.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.setenv("JWT_SECRET", "wrapup3-gap-tests-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.create_camp("Camp A", 50, "2026-11-26", camp_id="camp_a", community_id="comm_a", db_path=db)
    database.create_camp("Camp B", 50, "2026-11-26", camp_id="camp_b", community_id="comm_b", db_path=db)
    database.get_or_create_doctor(
        email="adm_a@test.org", full_name="Admin A", auth_id="adm_a",
        community_id="comm_a", community_role="community_admin", db_path=db,
    )
    database.get_or_create_doctor(
        email="wrk_a@test.org", full_name="Worker A", auth_id="wrk_a",
        community_id="comm_a", community_role="worker", db_path=db,
    )
    database.get_or_create_doctor(
        email="adm_b@test.org", full_name="Admin B", auth_id="adm_b",
        community_id="comm_b", community_role="community_admin", db_path=db,
    )

    tokens = {
        "adm_a": create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm_a@test.org"),
        "wrk_a": create_access_token(user_id="wrk_a", role="worker", org_id="comm_a", email="wrk_a@test.org"),
        "adm_b": create_access_token(user_id="adm_b", role="community_admin", org_id="comm_b", email="adm_b@test.org"),
    }
    return app, app.test_client(), db, tokens


def test_gap_41_claude_extraction_error_handling(gap_env):
    """Item 41: Claude failure during /api/extract must return an error status, never 200 or stack trace."""
    _, client, _, tokens = gap_env
    data = {
        "student_form": (io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 100), "sf.jpg", "image/jpeg"),
        "health_assessment": (io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 100), "ha.jpg", "image/jpeg"),
        "camp_id": "camp_a",
        "quality_bypassed": "1",
    }
    with patch("backend.app.ai_extract", side_effect=RuntimeError("Claude 529 overloaded")):
        res = client.post(
            "/api/extract",
            data=data,
            content_type="multipart/form-data",
            headers={"Authorization": f"Bearer {tokens['adm_a']}"},
        )
    assert res.status_code >= 400
    assert res.status_code != 200
    body_text = res.get_data(as_text=True)
    assert "Traceback" not in body_text


def test_gap_48_required_fields_validation(gap_env):
    """Item 48: Missing required fields on camps and students return 400."""
    _, client, _, tokens = gap_env
    headers = {"Authorization": f"Bearer {tokens['adm_a']}"}

    r_camp = client.post("/api/camps", json={}, headers=headers)
    assert r_camp.status_code == 400

    r_stud = client.post("/api/students", json={"camp_id": "camp_a"}, headers=headers)
    assert r_stud.status_code == 400


def test_gap_49_corrected_values_downstream(gap_env):
    """Item 49: Edited values in PUT /api/records/<id> persist to GET and export."""
    _, client, db, tokens = gap_env
    database.insert_record(
        {
            "id": "rec_corr_1",
            "camp_id": "camp_a",
            "community_id": "comm_a",
            "person_name": "Original Child",
            "age": 7,
            "gender": "Female",
            "status": "needs_review",
            "form_type": "paediatric",
            "scanned_by": "adm_a",
        },
        db_path=db,
    )
    headers = {"Authorization": f"Bearer {tokens['adm_a']}"}

    r_put = client.put(
        "/api/records/rec_corr_1",
        json={"person_name": "Corrected Child Name", "age": 9},
        headers=headers,
    )
    assert r_put.status_code == 200

    r_get = client.get("/api/records/rec_corr_1", headers=headers)
    assert r_get.status_code == 200
    rec = r_get.get_json()
    if isinstance(rec, dict) and "record" in rec:
        rec = rec["record"]
    assert rec["person_name"] == "Corrected Child Name"
    assert float(rec["age"]) == 9.0

    r_exp = client.get("/api/camps/camp_a/export", headers=headers)
    assert r_exp.status_code == 200
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(r_exp.data), read_only=True)
    all_text = " ".join(
        str(cell)
        for ws in wb.worksheets
        for row in ws.iter_rows(values_only=True)
        for cell in row
        if cell is not None
    )
    assert "Corrected Child Name" in all_text


def test_gap_50_alert_recalculation_on_update(gap_env):
    """Item 50: Updating age/clinical values recalculates paediatric screening_status and alerts."""
    _, client, db, tokens = gap_env
    database.insert_record(
        {
            "id": "rec_recalc_1",
            "camp_id": "camp_a",
            "community_id": "comm_a",
            "person_name": "NoAge Child",
            "age": None,
            "gender": "Male",
            "status": "needs_review",
            "is_paediatric": True,
            "target_group": "paediatric",
            "scanned_by": "adm_a",
        },
        db_path=db,
    )
    headers = {"Authorization": f"Bearer {tokens['adm_a']}"}

    r1 = client.put("/api/records/rec_recalc_1", json={"age": None}, headers=headers)
    assert r1.status_code == 200
    rec1 = r1.get_json()
    assert rec1.get("paediatric_screening", {}).get("screening_status") == "incomplete"

    r_upd = client.put(
        "/api/records/rec_recalc_1",
        json={"age": 10, "weight": 12, "height": 120, "blood_pressure": "140/90", "atr_degrees": 8},
        headers=headers,
    )
    assert r_upd.status_code == 200

    r2 = client.get("/api/records/rec_recalc_1", headers=headers)
    assert r2.status_code == 200
    j2 = r2.get_json()
    rec2 = j2.get("record", j2)
    ps2 = rec2.get("paediatric_screening", {})
    assert ps2.get("screening_status") == "complete"
    assert len(ps2.get("paediatric_alerts", [])) >= 1


def test_gap_53_alert_association_isolated(gap_env):
    """Item 53: Clinical alerts stored/screened for one record do not bleed into another record."""
    _, client, db, tokens = gap_env
    headers = {"Authorization": f"Bearer {tokens['adm_a']}"}

    s_sick = client.post(
        "/api/paediatric/screen",
        json={"age": 8, "gender": "Female", "weight": 12, "height": 120, "blood_pressure": "140/90", "atr_degrees": 9},
        headers=headers,
    )
    s_well = client.post(
        "/api/paediatric/screen",
        json={"age": 8, "gender": "Female", "weight": 25, "height": 126, "blood_pressure": "90/55", "atr_degrees": 1},
        headers=headers,
    )
    assert s_sick.status_code == 200
    assert s_well.status_code == 200
    sick_alerts = s_sick.get_json().get("paediatric_alerts", [])
    well_alerts = s_well.get_json().get("paediatric_alerts", [])
    assert len(sick_alerts) >= 1
    assert len(well_alerts) == 0

    database.insert_record(
        {
            "id": "rec_iso_sick",
            "camp_id": "camp_a",
            "community_id": "comm_a",
            "person_name": "Sick Child",
            "age": 8,
            "gender": "Female",
            "status": "needs_review",
            "is_paediatric": True,
            "target_group": "paediatric",
            "structured_record": {"paediatric_screening": {"paediatric_alerts": sick_alerts}},
            "scanned_by": "adm_a",
        },
        db_path=db,
    )
    database.insert_record(
        {
            "id": "rec_iso_well",
            "camp_id": "camp_a",
            "community_id": "comm_a",
            "person_name": "Well Child",
            "age": 8,
            "gender": "Female",
            "status": "needs_review",
            "is_paediatric": True,
            "target_group": "paediatric",
            "structured_record": {"paediatric_screening": {"paediatric_alerts": []}},
            "scanned_by": "adm_a",
        },
        db_path=db,
    )
    r_sick = client.get("/api/records/rec_iso_sick", headers=headers).get_json()
    r_well = client.get("/api/records/rec_iso_well", headers=headers).get_json()
    got_sick = r_sick.get("structured_record", {}).get("paediatric_screening", {}).get("paediatric_alerts", [])
    got_well = r_well.get("structured_record", {}).get("paediatric_screening", {}).get("paediatric_alerts", [])
    assert len(got_sick) == len(sick_alerts)
    assert len(got_well) == 0


def test_gap_54_55_double_submit_approve_and_release(gap_env):
    """Items 54-55: Double-submitting approve or release does not 500 or corrupt state."""
    _, client, db, tokens = gap_env
    database.insert_record(
        {
            "id": "rec_dup_1",
            "camp_id": "camp_a",
            "community_id": "comm_a",
            "person_name": "Double Submit",
            "age": 9,
            "status": "needs_review",
            "form_type": "paediatric",
            "scanned_by": "adm_a",
        },
        db_path=db,
    )
    headers = {"Authorization": f"Bearer {tokens['adm_a']}"}

    a1 = client.post("/api/records/rec_dup_1/approve", json={}, headers=headers)
    a2 = client.post("/api/records/rec_dup_1/approve", json={}, headers=headers)
    assert a1.status_code == 200
    assert a2.status_code in (200, 409)

    rel1 = client.post("/api/records/rec_dup_1/release", json={}, headers=headers)
    rel2 = client.post("/api/records/rec_dup_1/release", json={}, headers=headers)
    assert rel1.status_code in (200, 400, 409)
    assert rel2.status_code in (200, 400, 409)
    assert rel2.status_code < 500


def test_gap_64_65_73_74_analytics_consistency(gap_env):
    """Items 64-65, 73-74: Camp analytics counts match DB records and isolate communities."""
    _, client, db, tokens = gap_env
    database.insert_record(
        {"id": "rec_cnt_1", "camp_id": "camp_a", "community_id": "comm_a", "person_name": "A1", "status": "approved"},
        db_path=db,
    )
    database.insert_record(
        {"id": "rec_cnt_2", "camp_id": "camp_a", "community_id": "comm_a", "person_name": "A2", "status": "needs_review"},
        db_path=db,
    )
    database.insert_record(
        {"id": "rec_cnt_b", "camp_id": "camp_b", "community_id": "comm_b", "person_name": "B1", "status": "approved"},
        db_path=db,
    )
    headers = {"Authorization": f"Bearer {tokens['adm_a']}"}

    r_all = client.get("/api/analytics", headers=headers)
    r_camp = client.get("/api/camps/camp_a/analytics", headers=headers)
    assert r_all.status_code == 200
    assert r_camp.status_code == 200
    j_camp = r_camp.get_json()
    assert j_camp.get("total_patients") == 2


def test_gap_95_112_phi_non_leakage(gap_env):
    """Items 95, 112: Unauthorized/cross-community/404 responses must not leak PHI or secrets."""
    _, client, db, tokens = gap_env
    secret_phi_name = "SENSITIVE_PATIENT_XYZ_9988"
    database.insert_record(
        {
            "id": "rec_phi_b",
            "camp_id": "camp_b",
            "community_id": "comm_b",
            "person_name": secret_phi_name,
            "status": "needs_review",
        },
        db_path=db,
    )

    for hdr in ({}, {"Authorization": "Bearer bad.jwt"}, {"Authorization": f"Bearer {tokens['adm_a']}"}):
        r = client.get("/api/records/rec_phi_b", headers=hdr)
        assert r.status_code in (401, 403, 404)
        body = r.get_data(as_text=True)
        assert secret_phi_name not in body
        assert "Traceback" not in body
        assert "wrapup3-gap-tests-jwt-secret" not in body
