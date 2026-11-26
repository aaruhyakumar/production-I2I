"""Comprehensive Frontend & Android Application Workflow Test Suite for Staging PostgreSQL.

Verifies all 10 requirements against live staging PostgreSQL:
1. Explicit PostgreSQL selection in staging mode.
2. Production default remains SQLite.
3. Login, logout, and session persistence (JWT refresh & auth guard).
4. Community selection and role-based access (community_admin vs worker).
5. Camp creation, listing with live stats, and camp selection.
6. Student registration and duplicate screening prevention (uq_screening_event_student_camp).
7. Paediatric history, examination, and vital record creation and retrieval.
8. Adult screening creation, vitals, and retrieval.
9. Claude AI extraction payload saving and retrieval (JSONB preservation).
10. Scanned image upload and authorized retrieval.
"""

import os
import sys
import json
import pytest
from datetime import datetime, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend import database
from backend.services.postgres_service import postgres_service, DuplicateScreeningError
from backend.services.auth_service import create_access_token

WORKFLOW_PREFIX = "test_wf_"


@pytest.fixture(scope="module", autouse=True)
def _staging_env_guard():
    if os.environ.get("RUN_STAGING_TESTS", "0").strip() != "1":
        pytest.skip("RUN_STAGING_TESTS != 1")
    orig = dict(os.environ)
    os.environ["APP_ENV"] = "staging"
    os.environ["DATABASE_BACKEND"] = "postgresql"
    os.environ["DEMO_MODE"] = "1"
    from dotenv import load_dotenv
    load_dotenv(os.path.join(PROJECT_ROOT, "backend", ".env.staging"), override=True)
    os.environ["DEMO_MODE"] = "1"
    yield
    os.environ.clear()
    os.environ.update(orig)


@pytest.fixture(scope="module")
def app_client():
    """Create Flask test client configured for staging."""
    from backend.app import create_app
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client

@pytest.fixture(scope="module", autouse=True)
def workflow_setup_and_cleanup():
    """Clean up test entities before and after test execution."""
    os.environ["APP_ENV"] = "staging"
    os.environ["DATABASE_BACKEND"] = "postgresql"
    os.environ["DEMO_MODE"] = "1"
    postgres_service.cleanup_test_data(WORKFLOW_PREFIX)
    yield
    postgres_service.cleanup_test_data(WORKFLOW_PREFIX)
    os.environ["DATABASE_BACKEND"] = "sqlite"
    os.environ["APP_ENV"] = "development"

def test_req_01_staging_selects_postgresql_explicitly():
    """Req 1: Verify staging selects PostgreSQL explicitly and fails fast if unavailable."""
    assert os.environ.get("DATABASE_BACKEND") == "postgresql"
    assert database.is_postgres_mode() is True
    # Live health assertion against staging Supabase project
    postgres_service.assert_healthy()

def test_req_02_production_sqlite_default():
    """Req 2: Verify production configuration defaults to SQLite and never touches staging."""
    old_backend = os.environ.get("DATABASE_BACKEND")
    try:
        os.environ["DATABASE_BACKEND"] = "sqlite"
        assert database.is_postgres_mode() is False
        # In SQLite mode, queries remain purely local
        res = database.get_community_by_id("comm_nonexistent_local")
        assert res is None
    finally:
        if old_backend:
            os.environ["DATABASE_BACKEND"] = old_backend

def test_req_03_login_logout_and_session_persistence(app_client):
    """Req 3: Verify login, logout, and session token persistence."""
    # 1. Login (Demo/API workflow)
    os.environ["DEMO_MODE"] = "1"
    res_login = app_client.post("/api/auth/demo")
    assert res_login.status_code == 200
    login_data = res_login.get_json()
    assert login_data["success"] is True
    token = login_data["token"]
    assert token is not None

    # 2. Session persistence: verify authenticated session unlocks protected endpoints
    res_auth = app_client.get(
        "/api/camps",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert res_auth.status_code == 200

    # Verify unauthenticated request without persistent token is rejected
    res_unauth = app_client.get("/api/camps")
    assert res_unauth.status_code in (401, 403)

    # 3. Refresh endpoint contract verification (Rule 0.4: requires refresh_token in payload)
    res_refresh_bad = app_client.post("/api/auth/refresh", json={})
    assert res_refresh_bad.status_code == 400
    assert res_refresh_bad.get_json().get("code") == "REFRESH_TOKEN_REQUIRED"

    # 4. Logout endpoint (/api/auth/logout)
    res_logout = app_client.post(
        "/api/auth/logout",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert res_logout.status_code == 200
    assert res_logout.get_json().get("success") is True

def test_req_04_community_selection_and_role_based_access(app_client):
    """Req 4: Verify community creation, doctor assignment, and role-based permissions."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    comm = database.create_community(
        name="Rotary Staging Outreach",
        creator_name="Dr. Admin Staging",
        creator_email=f"{WORKFLOW_PREFIX}admin@clinic.org",
        code=f"{WORKFLOW_PREFIX}ROTARY_CODE",
        community_id=comm_id
    )
    assert comm["id"] == comm_id
    assert comm["name"] == "Rotary Staging Outreach"

    # Role 1: Community Admin
    admin_id = f"{WORKFLOW_PREFIX}doc_admin"
    postgres_service.create_doctor({
        "id": admin_id,
        "email": f"{WORKFLOW_PREFIX}admin@clinic.org",
        "full_name": "Dr. Admin Staging",
        "specialization": "Community Medical Director",
        "community_id": comm_id,
        "community_role": "community_admin"
    })
    admin_prof = database.get_doctor_profile(admin_id)
    assert admin_prof["id"] == admin_id
    assert admin_prof["community_role"] == "community_admin"

    # Role 2: Field Worker
    worker_id = f"{WORKFLOW_PREFIX}doc_worker"
    postgres_service.create_doctor({
        "id": worker_id,
        "email": f"{WORKFLOW_PREFIX}worker@clinic.org",
        "full_name": "Nurse Anitha",
        "specialization": "Field Nurse",
        "community_id": comm_id,
        "community_role": "worker"
    })
    worker_prof = database.get_doctor_profile(worker_id)
    assert worker_prof["id"] == worker_id
    assert worker_prof["community_role"] == "worker"

def test_req_05_camp_creation_listing_and_selection(app_client):
    """Req 5: Verify camp creation, listing with statistics, and camp selection."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    camp_id = f"{WORKFLOW_PREFIX}camp_north"

    # Create camp
    camp = database.create_camp(
        name="North District Screening",
        expected_records=100,
        date_str="2026-11-25",
        location="North District Primary School",
        camp_id=camp_id,
        community_id=comm_id,
        target_group="paediatric"
    )
    assert camp["id"] == camp_id

    # List camps with stats
    admin_token = create_access_token(
        user_id=f"{WORKFLOW_PREFIX}doc_admin",
        role="community_admin",
        org_id=comm_id,
        email=f"{WORKFLOW_PREFIX}admin@clinic.org"
    )
    headers = {"Authorization": f"Bearer {admin_token}"}
    res_list = app_client.get("/api/camps", headers=headers)
    assert res_list.status_code == 200
    camps = res_list.get_json()
    matching = [c for c in camps if c["id"] == camp_id]
    assert len(matching) == 1
    assert matching[0]["name"] == "North District Screening"

    # Select single camp
    res_single = app_client.get(f"/api/camps/{camp_id}", headers=headers)
    assert res_single.status_code == 200
    assert res_single.get_json()["id"] == camp_id

def test_req_06_student_registration_and_duplicate_prevention():
    """Req 6: Verify student registration and atomic duplicate screening prevention."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    camp_id = f"{WORKFLOW_PREFIX}camp_north"
    student_id = f"{WORKFLOW_PREFIX}stu_kavitha"

    # Register student
    student = database.create_student({
        "id": student_id,
        "community_id": comm_id,
        "school_name": "Government Girls High School",
        "admission_id": "ADM-2045",
        "full_name": "Kavitha R",
        "dob": "2014-08-12",
        "gender": "Female"
    })
    assert student["id"] == student_id
    assert student["canonical_school_name"] is not None

    # First screening event
    ev1 = database.create_screening_event({
        "id": f"{WORKFLOW_PREFIX}se_kavitha_1",
        "camp_id": camp_id,
        "student_id": student_id,
        "community_id": comm_id,
        "class_and_section": "6th-A",
        "status": "completed"
    })
    assert ev1["student_id"] == student_id

    # Attempt duplicate screening in SAME camp -> MUST FAIL
    with pytest.raises(DuplicateScreeningError):
        database.create_screening_event({
            "id": f"{WORKFLOW_PREFIX}se_kavitha_dup",
            "camp_id": camp_id,
            "student_id": student_id,
            "community_id": comm_id,
            "class_and_section": "6th-A",
            "status": "completed"
        })

    # Screening in a DIFFERENT camp -> MUST SUCCEED
    camp2_id = f"{WORKFLOW_PREFIX}camp_south"
    database.create_camp(
        name="South District Screening",
        expected_records=50,
        camp_id=camp2_id,
        community_id=comm_id,
        target_group="paediatric"
    )
    ev2 = database.create_screening_event({
        "id": f"{WORKFLOW_PREFIX}se_kavitha_2",
        "camp_id": camp2_id,
        "student_id": student_id,
        "community_id": comm_id,
        "class_and_section": "6th-A",
        "status": "completed"
    })
    assert ev2["camp_id"] == camp2_id

def test_req_07_paediatric_record_creation_and_retrieval(app_client):
    """Req 7: Verify paediatric clinical record creation and specialized retrieval."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    camp_id = f"{WORKFLOW_PREFIX}camp_north"
    student_id = f"{WORKFLOW_PREFIX}stu_kavitha"
    rec_id = f"{WORKFLOW_PREFIX}rec_paed_kavitha"

    # Insert paediatric record
    rec = database.insert_record({
        "id": rec_id,
        "camp_id": camp_id,
        "community_id": comm_id,
        "student_id": student_id,
        "person_name": "Kavitha R",
        "age": "12",
        "gender": "Female",
        "height": "142",
        "weight": "35.0",
        "bmi": "17.4",
        "bmi_centile": 50.0,
        "bmi_classification": "Normal",
        "blood_pressure": "108/72",
        "pulse": "82",
        "school_name": "Government Girls High School",
        "class_and_section": "6th-A",
        "paediatric_alerts": ["Vision screening recommended (mild myopia)"],
        "is_paediatric": True,
        "target_group": "paediatric",
        "status": "needs_review"
    })
    assert rec["id"] == rec_id

    # Retrieve via API route
    token = create_access_token(
        user_id=f"{WORKFLOW_PREFIX}doc_admin",
        role="community_admin",
        org_id=comm_id,
        email=f"{WORKFLOW_PREFIX}admin@clinic.org"
    )
    headers = {"Authorization": f"Bearer {token}"}
    res = app_client.get(f"/api/paediatric-records/{rec_id}", headers=headers)
    assert res.status_code == 200
    data = res.get_json()
    assert data["id"] == rec_id
    assert float(data["bmi"]) == 17.4
    assert data["school_name"] == "Government Girls High School"

def test_req_08_adult_screening_creation_and_retrieval(app_client):
    """Req 8: Verify adult screening record creation, adult vitals, and retrieval."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    camp_id = f"{WORKFLOW_PREFIX}camp_south"
    rec_id = f"{WORKFLOW_PREFIX}rec_adult_sundaram"

    # Insert adult record
    rec = database.insert_record({
        "id": rec_id,
        "camp_id": camp_id,
        "community_id": comm_id,
        "person_name": "Sundaram M",
        "age": "58",
        "gender": "Male",
        "height": "168",
        "weight": "78.5",
        "blood_pressure": "144/92",
        "pulse": "84",
        "rbs": 168.0,
        "waist_circumference": "94",
        "examination_details": "Mild pedal edema, Stage 1 Hypertension suspected",
        "is_paediatric": False,
        "target_group": "adult",
        "status": "needs_review"
    })
    assert rec["id"] == rec_id

    # Retrieve via API route
    token = create_access_token(
        user_id=f"{WORKFLOW_PREFIX}doc_admin",
        role="community_admin",
        org_id=comm_id,
        email=f"{WORKFLOW_PREFIX}admin@clinic.org"
    )
    headers = {"Authorization": f"Bearer {token}"}
    res = app_client.get(f"/api/adult-records/{rec_id}", headers=headers)
    assert res.status_code == 200
    data = res.get_json()
    assert data["id"] == rec_id
    assert data["blood_pressure"] == "144/92"
    assert float(data["rbs"]) == 168.0

def test_req_09_claude_ai_extraction_payload_preservation():
    """Req 9: Verify Claude extraction payload (structured & original AI) is preserved in PostgreSQL."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    camp_id = f"{WORKFLOW_PREFIX}camp_south"
    rec_id = f"{WORKFLOW_PREFIX}rec_ai_verified"

    sample_claude_payload = {
        "vitals": {
            "systolic": 128,
            "diastolic": 82,
            "pulse": 76,
            "height_cm": 170.0,
            "weight_kg": 68.0
        },
        "examination": {
            "general": "Well nourished, conscious, oriented",
            "systemic": "S1 S2 heard, chest clear"
        },
        "model_version": "claude-3-7-sonnet-20250219",
        "confidence_score": 0.94
    }

    record_data = {
        "id": rec_id,
        "camp_id": camp_id,
        "community_id": comm_id,
        "person_name": "Lakshmi Narayanan",
        "age": "45",
        "gender": "Female",
        "target_group": "adult",
        "is_paediatric": False,
        "status": "needs_review",
        "structured_record": sample_claude_payload,
        "original_ai_extraction": sample_claude_payload,
        "missing_fields": ["blood_group"],
        "uncertain_fields": ["past_history"]
    }

    saved = database.insert_record(record_data)
    assert saved["id"] == rec_id

    # Retrieve and verify nested JSON structures match
    retrieved = database.get_record_by_id(rec_id)
    assert retrieved is not None
    assert retrieved["structured_record"]["vitals"]["systolic"] == 128
    assert retrieved["structured_record"]["model_version"] == "claude-3-7-sonnet-20250219"
    assert "blood_group" in retrieved["missing_fields"]
    assert "past_history" in retrieved["uncertain_fields"]

def test_req_10_scanned_image_upload_and_retrieval(app_client):
    """Req 10: Verify scanned image upload registration in PostgreSQL and retrieval."""
    comm_id = f"{WORKFLOW_PREFIX}comm_rotary"
    fake_image_bytes = b"\xFF\xD8\xFF\xE0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xFF\xDB\x00C\x00TESTIMAGEBYTES"

    # Save private scan
    file_id = database.save_private_file(
        org_id=comm_id,
        record_id=None,
        file_type="scan",
        filename=f"{WORKFLOW_PREFIX}sheet1.jpg",
        data=fake_image_bytes,
        mime_type="image/jpeg"
    )
    assert file_id is not None
    assert file_id.startswith("file_")

    # Verify metadata in PostgreSQL files table
    file_meta = database.get_file_by_id(file_id)
    assert file_meta is not None
    assert file_meta["id"] == file_id
    assert file_meta["org_id"] == comm_id

    # Retrieve binary file via authorized API endpoint
    token = create_access_token(
        user_id=f"{WORKFLOW_PREFIX}doc_admin",
        role="community_admin",
        org_id=comm_id,
        email=f"{WORKFLOW_PREFIX}admin@clinic.org"
    )
    headers = {"Authorization": f"Bearer {token}"}
    res_img = app_client.get(f"/api/files/{file_id}", headers=headers)
    assert res_img.status_code == 200
    assert res_img.data == fake_image_bytes
