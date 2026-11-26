"""Integration test suite for Flask to Staging PostgreSQL (Supabase).

Tests all required operations against staging database:
1. Connectivity & health assertion (fail-fast, no silent fallback).
2. Login / authentication compatibility.
3. Fetch communities and camps.
4. Create and retrieve test screening record.
5. Duplicate screening rejection (uq_screening_event_student_camp).
6. Paediatric record retrieval.
7. Adult record retrieval.
8. Update and delete behaviour.
9. Clean up test data.
10. Verify production isolation (SQLite unchanged).
"""

import os
import sys
import pytest
from datetime import datetime, timezone

# Ensure project root is on sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend import database
from backend.services.postgres_service import postgres_service, DuplicateScreeningError
from backend.services.auth_service import create_access_token

TEST_PREFIX = "test_intg_"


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
    """Create Flask test client in staging mode."""
    from backend.app import create_app
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client

@pytest.fixture(scope="module", autouse=True)
def setup_and_teardown():
    """Clean up test data before and after testing."""
    os.environ["APP_ENV"] = "staging"
    os.environ["DATABASE_BACKEND"] = "postgresql"
    os.environ["DEMO_MODE"] = "1"
    postgres_service.cleanup_test_data(TEST_PREFIX)
    yield
    postgres_service.cleanup_test_data(TEST_PREFIX)
    os.environ["DATABASE_BACKEND"] = "sqlite"
    os.environ["APP_ENV"] = "development"

def test_01_connectivity_and_fail_fast():
    """Test 1: PostgreSQL mode assertion and fail-fast invariant."""
    assert database.is_postgres_mode() is True
    # Connectivity check against live staging Supabase
    postgres_service.assert_healthy()

    # Verify fail-fast: if invalid key, must raise RuntimeError, NOT fall back silently
    old_key = postgres_service.supabase_key
    old_env_key = os.environ.get("SUPABASE_KEY")
    old_env_role = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    try:
        postgres_service.supabase_key = "invalid_key_must_fail"
        os.environ["SUPABASE_KEY"] = "invalid_key_must_fail"
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "invalid_key_must_fail"
        with pytest.raises(RuntimeError) as exc_info:
            postgres_service.assert_healthy()
        assert "Silent fallback to SQLite is prohibited" in str(exc_info.value)
    finally:
        postgres_service.supabase_key = old_key
        if old_env_key:
            os.environ["SUPABASE_KEY"] = old_env_key
        if old_env_role:
            os.environ["SUPABASE_SERVICE_ROLE_KEY"] = old_env_role

def test_02_auth_compatibility(app_client):
    """Test 2: Login and token authentication compatibility."""
    # Test demo login endpoint
    os.environ["DEMO_MODE"] = "1"
    res = app_client.post("/api/auth/demo")
    assert res.status_code == 200
    data = res.get_json()
    assert data.get("success") is True
    assert "token" in data
    assert data["doctor"]["role"] == "doctor"

    # Create test community first to satisfy foreign key constraint
    comm_id = f"{TEST_PREFIX}comm_01"
    comm = database.create_community(
        name="Staging Outreach Foundation",
        creator_name="Dr. Test Staging",
        creator_email=f"{TEST_PREFIX}dr.test@clinic.org",
        code=f"{TEST_PREFIX}COMM_CODE_TEST",
        community_id=comm_id
    )
    assert comm["id"] == comm_id

    # Test doctor creation in staging PostgreSQL
    doc_id = f"{TEST_PREFIX}doc_01"
    doc = postgres_service.create_doctor({
        "id": doc_id,
        "email": f"{TEST_PREFIX}dr.test@clinic.org",
        "full_name": "Dr. Test Staging",
        "specialization": "Pediatrician",
        "community_id": comm_id,
        "community_role": "worker"
    })
    assert doc["id"] == doc_id
    assert doc["full_name"] == "Dr. Test Staging"
    assert doc["community_id"] == comm_id

    # Retrieve created doctor
    fetched_doc = database.get_doctor_profile(doc_id)
    assert fetched_doc is not None
    assert fetched_doc["id"] == doc_id
    assert fetched_doc["community_id"] == comm_id

def test_03_communities_and_camps(app_client):
    """Test 3: Fetch communities and camps."""
    comm_id = f"{TEST_PREFIX}comm_01"

    # Verify retrieval by ID and by code
    c_by_id = database.get_community_by_id(comm_id)
    assert c_by_id is not None
    assert c_by_id["name"] == "Staging Outreach Foundation"

    c_by_code = database.get_community_by_code(f"{TEST_PREFIX}COMM_CODE_TEST")
    assert c_by_code is not None
    assert c_by_code["id"] == comm_id

    # Create camp session
    camp_id = f"{TEST_PREFIX}camp_01"
    camp = database.create_camp(
        name="Staging Camp Alpha",
        expected_records=50,
        date_str="2026-11-25",
        location="Staging Testing Hall",
        camp_id=camp_id,
        community_id=comm_id,
        target_group="paediatric"
    )
    assert camp is not None
    assert camp["id"] == camp_id

    # Fetch camp via API endpoint
    token = create_access_token(
        user_id=f"{TEST_PREFIX}doc_01",
        role="worker",
        org_id=comm_id,
        email=f"{TEST_PREFIX}dr.test@clinic.org",
        name="Dr. Test Staging"
    )
    headers = {"Authorization": f"Bearer {token}"}
    res = app_client.get(f"/api/camps/{camp_id}", headers=headers)
    assert res.status_code == 200
    camp_resp = res.get_json()
    assert camp_resp["id"] == camp_id
    assert camp_resp["name"] == "Staging Camp Alpha"

def test_04_create_and_retrieve_screening_record():
    """Test 4: Create student, screening event, and clinical record."""
    comm_id = f"{TEST_PREFIX}comm_01"
    camp_id = f"{TEST_PREFIX}camp_01"
    student_id = f"{TEST_PREFIX}stu_01"

    # 1. Create Student
    student = database.create_student({
        "id": student_id,
        "community_id": comm_id,
        "school_name": "St. Xavier Model School",
        "admission_id": "ADM-1001",
        "full_name": "Arun Kumar",
        "dob": "2015-05-10",
        "gender": "Male"
    })
    assert student["id"] == student_id
    assert student["full_name"] == "Arun Kumar"

    # 2. Create Screening Event
    event_id = f"{TEST_PREFIX}se_01"
    event = database.create_screening_event({
        "id": event_id,
        "camp_id": camp_id,
        "student_id": student_id,
        "community_id": comm_id,
        "class_and_section": "5th-B",
        "status": "completed"
    })
    assert event["id"] == event_id
    assert event["student_id"] == student_id

    # 3. Create Paediatric Record
    rec_id = f"{TEST_PREFIX}rec_paed_01"
    rec = database.insert_record({
        "id": rec_id,
        "camp_id": camp_id,
        "community_id": comm_id,
        "student_id": student_id,
        "screening_event_id": event_id,
        "person_name": "Arun Kumar",
        "age": "11",
        "gender": "Male",
        "height": "138",
        "weight": "32.5",
        "bmi": "17.1",
        "bmi_centile": 50.0,
        "bmi_classification": "Normal",
        "blood_pressure": "106/70",
        "is_paediatric": True,
        "target_group": "paediatric",
        "paediatric_alerts": ["Dental check recommended"],
        "status": "needs_review"
    })
    assert rec["id"] == rec_id

    # 4. Retrieve record
    retrieved = database.get_record_by_id(rec_id)
    assert retrieved is not None
    assert retrieved["id"] == rec_id
    assert retrieved["person_name"] == "Arun Kumar"
    assert retrieved["target_group"] == "paediatric"

def test_05_duplicate_screening_rejection():
    """Test 5: Duplicate screening of the same student in the same camp is blocked."""
    camp_id = f"{TEST_PREFIX}camp_01"
    student_id = f"{TEST_PREFIX}stu_01"
    comm_id = f"{TEST_PREFIX}comm_01"

    # Attempt to create duplicate screening event in SAME camp
    dup_event_id = f"{TEST_PREFIX}se_dup"
    with pytest.raises(DuplicateScreeningError) as exc_info:
        database.create_screening_event({
            "id": dup_event_id,
            "camp_id": camp_id,
            "student_id": student_id,
            "community_id": comm_id,
            "class_and_section": "5th-B",
            "status": "completed"
        })
    assert "already been screened in camp" in str(exc_info.value)

    # Verify student CAN be screened in a DIFFERENT camp
    diff_camp_id = f"{TEST_PREFIX}camp_02"
    database.create_camp(
        name="Staging Camp Beta",
        expected_records=50,
        date_str="2026-11-26",
        camp_id=diff_camp_id,
        community_id=comm_id,
        target_group="paediatric"
    )

    diff_event_id = f"{TEST_PREFIX}se_diff_camp"
    diff_event = database.create_screening_event({
        "id": diff_event_id,
        "camp_id": diff_camp_id,
        "student_id": student_id,
        "community_id": comm_id,
        "class_and_section": "5th-B",
        "status": "completed"
    })
    assert diff_event["id"] == diff_event_id
    assert diff_event["camp_id"] == diff_camp_id

def test_06_paediatric_record_retrieval(app_client):
    """Test 6: Paediatric record retrieval and specialized fields."""
    rec_id = f"{TEST_PREFIX}rec_paed_01"
    comm_id = f"{TEST_PREFIX}comm_01"

    # Test via database function
    paed_rec = database.get_paediatric_record_by_id(rec_id)
    assert paed_rec is not None
    assert paed_rec["id"] == rec_id
    assert float(paed_rec["bmi"]) == 17.1
    assert paed_rec["bmi_classification"] == "Normal"

    # Test via Flask API route
    token = create_access_token(
        user_id=f"{TEST_PREFIX}doc_01",
        role="worker",
        org_id=comm_id,
        email=f"{TEST_PREFIX}dr.test@clinic.org",
        name="Dr. Test Staging"
    )
    headers = {"Authorization": f"Bearer {token}"}
    res = app_client.get(f"/api/paediatric-records/{rec_id}", headers=headers)
    assert res.status_code == 200
    api_rec = res.get_json()
    assert api_rec["id"] == rec_id
    assert api_rec["person_name"] == "Arun Kumar"

def test_07_adult_record_retrieval(app_client):
    """Test 7: Adult record creation, routing, and retrieval."""
    camp_id = f"{TEST_PREFIX}camp_02"
    comm_id = f"{TEST_PREFIX}comm_01"
    rec_id = f"{TEST_PREFIX}rec_adult_01"

    # Insert adult record
    adult_rec = database.insert_record({
        "id": rec_id,
        "camp_id": camp_id,
        "community_id": comm_id,
        "person_name": "Ramanathan S",
        "age": "52",
        "gender": "Male",
        "height": "172",
        "weight": "74.0",
        "blood_pressure": "138/88",
        "pulse": "76",
        "rbs": "142",
        "is_paediatric": False,
        "target_group": "adult",
        "status": "needs_review"
    })
    assert adult_rec["id"] == rec_id

    # Retrieve directly from adult_records
    fetched_adult = database.get_adult_record_by_id(rec_id)
    assert fetched_adult is not None
    assert fetched_adult["id"] == rec_id
    assert fetched_adult["person_name"] == "Ramanathan S"
    assert float(fetched_adult["rbs"]) == 142.0

    # Test via Flask API route
    token = create_access_token(
        user_id=f"{TEST_PREFIX}doc_01",
        role="worker",
        org_id=comm_id,
        email=f"{TEST_PREFIX}dr.test@clinic.org",
        name="Dr. Test Staging"
    )
    headers = {"Authorization": f"Bearer {token}"}
    res = app_client.get(f"/api/adult-records/{rec_id}", headers=headers)
    assert res.status_code == 200
    api_rec = res.get_json()
    assert api_rec["id"] == rec_id
    assert api_rec["blood_pressure"] == "138/88"

def test_08_update_and_delete_behaviour(app_client):
    """Test 8: Inline update and permanent erasure."""
    rec_id = f"{TEST_PREFIX}rec_adult_01"
    comm_id = f"{TEST_PREFIX}comm_01"

    # Update vitals and reviewer notes
    updated = database.update_record(rec_id, {
        "blood_pressure": "120/80",
        "reviewer_notes": "BP normalized on re-measurement"
    })
    assert updated is not None
    assert updated["blood_pressure"] == "120/80"
    assert updated["reviewer_notes"] == "BP normalized on re-measurement"

    # Delete record
    success = database.delete_record(rec_id)
    assert success is True

    # Confirm deletion from both segregated table and records table
    assert database.get_record_by_id(rec_id) is None
    assert database.get_adult_record_by_id(rec_id) is None

def test_09_cleanup_verification():
    """Test 9: Verification that test data cleanup removes all test artefacts."""
    postgres_service.cleanup_test_data(TEST_PREFIX)

    # Confirm nothing matching TEST_PREFIX remains
    camps = postgres_service.list_camps()
    test_camps = [c for c in camps if c["id"].startswith(TEST_PREFIX)]
    assert len(test_camps) == 0

    recs = postgres_service.list_records()
    test_recs = [r for r in recs if r["id"].startswith(TEST_PREFIX)]
    assert len(test_recs) == 0

def test_10_production_isolation_verification():
    """Test 10: Verify production default remains SQLite when DATABASE_BACKEND is not postgresql."""
    # Temporarily reset DATABASE_BACKEND
    old_backend = os.environ.get("DATABASE_BACKEND")
    try:
        os.environ["DATABASE_BACKEND"] = "sqlite"
        assert database.is_postgres_mode() is False

        # SQLite operations remain local
        local_comm = database.get_community_by_id("comm_nonexistent")
        assert local_comm is None
    finally:
        if old_backend:
            os.environ["DATABASE_BACKEND"] = old_backend
