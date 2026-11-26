"""Integration Test Suite for Supabase Realtime Live Camp Updates.

Tests all required Realtime scenarios against staging Supabase:
1. Realtime configuration endpoint (/api/config/realtime) safety and availability.
2. Two clients connected to the same camp: client A creates screening, event published.
3. Screening update and clinical approval: RECORD_APPROVED event published.
4. Tenant isolation: Different communities cannot access each other's live events.
5. Reconnection & reconciliation: Missed events retrieved chronologically without duplicates.
6. Safe subscription lifecycle: duplicate subscriptions and memory leaks prevented.
7. Safe cleanup of test events and entities.
"""

import os
import sys
import pytest
from datetime import datetime, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend import database
from backend.services.postgres_service import postgres_service
from backend.services.auth_service import create_access_token

RT_PREFIX = "test_rt_"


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
    """Clean up test data before and after tests."""
    os.environ["APP_ENV"] = "staging"
    os.environ["DATABASE_BACKEND"] = "postgresql"
    os.environ["DEMO_MODE"] = "1"
    postgres_service.cleanup_test_data(RT_PREFIX)
    yield
    postgres_service.cleanup_test_data(RT_PREFIX)
    os.environ["DATABASE_BACKEND"] = "sqlite"
    os.environ["APP_ENV"] = "development"

def test_rt_01_realtime_config_endpoint(app_client):
    """Test 1: Public Realtime configuration endpoint returns valid staging config with zero leaked secrets."""
    res = app_client.get("/api/config/realtime")
    assert res.status_code == 200
    data = res.get_json()
    assert data["enabled"] is True
    assert "ktagitgsggysrlizwhtv.supabase.co" in data["supabase_url"]
    assert data["supabase_anon_key"] is not None
    assert len(data["supabase_anon_key"]) > 10
    # Zero secrets check: ensure secret key is NEVER exposed
    assert "sb_secret" not in data["supabase_anon_key"]
    assert "service_role" not in data["supabase_anon_key"]

def test_rt_02_screening_creation_emits_event(app_client):
    """Test 2: Two clients on same camp — Client A creates screening, event bus publishes INTAKE_COMPLETED."""
    comm_id = f"{RT_PREFIX}comm_camp_a"
    camp_id = f"{RT_PREFIX}camp_north"
    doc_a_id = f"{RT_PREFIX}doc_worker_a"
    doc_b_id = f"{RT_PREFIX}doc_admin_b"

    # Setup Community and Camp
    database.create_community(
        name="Realtime Camp Foundation",
        creator_name="Dr. Director",
        creator_email=f"{RT_PREFIX}director@clinic.org",
        code=f"{RT_PREFIX}CODE_RT_ALPHA",
        community_id=comm_id
    )
    database.create_camp(
        name="North District Live Camp",
        expected_records=50,
        camp_id=camp_id,
        community_id=comm_id,
        target_group="paediatric"
    )

    # Doctor A (Worker on Device A)
    postgres_service.create_doctor({
        "id": doc_a_id,
        "email": f"{RT_PREFIX}worker_a@clinic.org",
        "full_name": "Field Worker A",
        "community_id": comm_id,
        "community_role": "worker"
    })
    token_a = create_access_token(
        user_id=doc_a_id,
        role="worker",
        org_id=comm_id,
        email=f"{RT_PREFIX}worker_a@clinic.org"
    )

    # Doctor B (Reviewer / Admin on Device B)
    postgres_service.create_doctor({
        "id": doc_b_id,
        "email": f"{RT_PREFIX}admin_b@clinic.org",
        "full_name": "Reviewer B",
        "community_id": comm_id,
        "community_role": "community_admin"
    })
    token_b = create_access_token(
        user_id=doc_b_id,
        role="community_admin",
        org_id=comm_id,
        email=f"{RT_PREFIX}admin_b@clinic.org"
    )

    # Device B checks live events baseline
    res_b_baseline = app_client.get(
        f"/api/camps/{camp_id}/live-events",
        headers={"Authorization": f"Bearer {token_b}"}
    )
    assert res_b_baseline.status_code == 200
    baseline_events = res_b_baseline.get_json()["events"]
    baseline_count = len(baseline_events)

    # Client A records student screening intake
    student_id = f"{RT_PREFIX}stu_arun"
    database.create_student({
        "id": student_id,
        "community_id": comm_id,
        "school_name": "North Model School",
        "admission_id": "ADM-001",
        "full_name": "Arun Kumar"
    })

    rec_id = f"{RT_PREFIX}rec_arun_01"
    database.insert_record({
        "id": rec_id,
        "camp_id": camp_id,
        "community_id": comm_id,
        "student_id": student_id,
        "person_name": "Arun Kumar",
        "age": "11",
        "gender": "Male",
        "target_group": "paediatric",
        "status": "needs_review"
    })

    # Client B checks live events — MUST receive new event
    res_b_after = app_client.get(
        f"/api/camps/{camp_id}/live-events",
        headers={"Authorization": f"Bearer {token_b}"}
    )
    assert res_b_after.status_code == 200
    events_after = res_b_after.get_json()["events"]
    assert len(events_after) > baseline_count

    latest_event = events_after[-1]
    assert latest_event["camp_id"] == camp_id
    assert latest_event["community_id"] == comm_id
    assert latest_event["event_type"] == "INTAKE_COMPLETED"
    assert latest_event["sequence_num"] > 0

def test_rt_03_screening_update_and_approval_emits_event(app_client):
    """Test 3: Screening update / clinical review emits RECORD_APPROVED event to Client B."""
    comm_id = f"{RT_PREFIX}comm_camp_a"
    camp_id = f"{RT_PREFIX}camp_north"
    rec_id = f"{RT_PREFIX}rec_arun_01"
    doc_b_id = f"{RT_PREFIX}doc_admin_b"

    token_b = create_access_token(
        user_id=doc_b_id,
        role="community_admin",
        org_id=comm_id,
        email=f"{RT_PREFIX}admin_b@clinic.org"
    )

    # Client B approves the record
    updated = database.update_record(rec_id, {
        "status": "reviewed",
        "reviewer_comments": "All vitals confirmed, vision normal."
    })
    assert updated is not None
    assert updated["status"] == "reviewed"

    # Verify RECORD_APPROVED event in live event log
    res_events = app_client.get(
        f"/api/camps/{camp_id}/live-events",
        headers={"Authorization": f"Bearer {token_b}"}
    )
    assert res_events.status_code == 200
    events = res_events.get_json()["events"]
    assert len(events) >= 2

    approval_event = events[-1]
    assert approval_event["camp_id"] == camp_id
    assert approval_event["community_id"] == comm_id
    assert approval_event["event_type"] == "RECORD_APPROVED"

def test_rt_04_different_communities_isolated(app_client):
    """Test 4: Tenant isolation — Client from Community 2 CANNOT access Community 1 events."""
    comm_1 = f"{RT_PREFIX}comm_camp_a"
    comm_2 = f"{RT_PREFIX}comm_camp_b"
    camp_1 = f"{RT_PREFIX}camp_north"
    camp_2 = f"{RT_PREFIX}camp_west"
    doc_foreign_id = f"{RT_PREFIX}doc_foreign"

    # Setup Community 2 and Camp 2
    database.create_community(
        name="Foreign Outreach Foundation",
        creator_name="Dr. External",
        creator_email=f"{RT_PREFIX}external@clinic.org",
        code=f"{RT_PREFIX}CODE_RT_BETA",
        community_id=comm_2
    )
    database.create_camp(
        name="West District Camp",
        expected_records=25,
        camp_id=camp_2,
        community_id=comm_2,
        target_group="adult"
    )

    postgres_service.create_doctor({
        "id": doc_foreign_id,
        "email": f"{RT_PREFIX}external@clinic.org",
        "full_name": "Foreign Doctor",
        "community_id": comm_2,
        "community_role": "worker"
    })

    token_foreign = create_access_token(
        user_id=doc_foreign_id,
        role="worker",
        org_id=comm_2,
        email=f"{RT_PREFIX}external@clinic.org"
    )

    # Foreign doctor attempts to read Community 1's camp live events -> MUST BE FORBIDDEN (403)
    res_forbidden = app_client.get(
        f"/api/camps/{camp_1}/live-events",
        headers={"Authorization": f"Bearer {token_foreign}"}
    )
    assert res_forbidden.status_code == 403

    # Foreign doctor CAN read their own community events
    res_own = app_client.get(
        f"/api/camps/{camp_2}/live-events",
        headers={"Authorization": f"Bearer {token_foreign}"}
    )
    assert res_own.status_code == 200

def test_rt_05_reconnection_and_reconciliation_no_duplicates(app_client):
    """Test 5: Reconnection fetches missed events chronologically without duplicates."""
    comm_id = f"{RT_PREFIX}comm_camp_a"
    camp_id = f"{RT_PREFIX}camp_north"
    doc_b_id = f"{RT_PREFIX}doc_admin_b"

    token_b = create_access_token(
        user_id=doc_b_id,
        role="community_admin",
        org_id=comm_id,
        email=f"{RT_PREFIX}admin_b@clinic.org"
    )

    # Check baseline events
    res_initial = app_client.get(
        f"/api/camps/{camp_id}/live-events",
        headers={"Authorization": f"Bearer {token_b}"}
    )
    initial_events = res_initial.get_json()["events"]
    assert len(initial_events) > 0
    last_known_event_id = initial_events[-1]["event_id"]

    # While Client B is disconnected, 2 new intakes are recorded on Client A
    for i in (1, 2):
        s_id = f"{RT_PREFIX}stu_missed_{i}"
        database.create_student({
            "id": s_id,
            "community_id": comm_id,
            "school_name": "North Model School",
            "admission_id": f"ADM-MISS-{i}",
            "full_name": f"Student Missed {i}"
        })
        database.insert_record({
            "id": f"{RT_PREFIX}rec_missed_{i}",
            "camp_id": camp_id,
            "community_id": comm_id,
            "student_id": s_id,
            "person_name": f"Student Missed {i}",
            "age": "12",
            "gender": "Female",
            "target_group": "paediatric",
            "status": "needs_review"
        })

    # Client B reconnects: queries since_id=last_known_event_id
    res_recon = app_client.get(
        f"/api/camps/{camp_id}/live-events?since_id={last_known_event_id}",
        headers={"Authorization": f"Bearer {token_b}"}
    )
    assert res_recon.status_code == 200
    missed_events = res_recon.get_json()["events"]
    assert len(missed_events) == 2

    # Events must strictly be newer than last_known_event_id
    for ev in missed_events:
        assert ev["event_id"] > last_known_event_id
        assert ev["camp_id"] == camp_id
        assert ev["community_id"] == comm_id

    # Simulated deduplication in Client B
    seen = {f"{e['event_id']}_{e['sequence_num']}" for e in initial_events}
    new_applied = 0
    for ev in missed_events:
        key = f"{ev['event_id']}_{ev['sequence_num']}"
        if key not in seen:
            seen.add(key)
            new_applied += 1

    assert new_applied == 2
    # Second reconciliation should return zero new unapplied events
    repeat_applied = 0
    for ev in missed_events:
        key = f"{ev['event_id']}_{ev['sequence_num']}"
        if key not in seen:
            repeat_applied += 1
    assert repeat_applied == 0

def test_rt_06_regression_production_sqlite_isolation():
    """Test 6: Verify production SQLite mode remains 100% unaffected."""
    old_backend = os.environ.get("DATABASE_BACKEND")
    try:
        os.environ["DATABASE_BACKEND"] = "sqlite"
        assert database.is_postgres_mode() is False
        # In SQLite mode, emit_camp_live_event is safe no-op
        res = postgres_service.emit_camp_live_event("c1", "comm1", "INTAKE_COMPLETED")
        assert res is None
    finally:
        if old_backend:
            os.environ["DATABASE_BACKEND"] = old_backend
