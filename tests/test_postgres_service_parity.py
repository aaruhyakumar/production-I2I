"""Focused unit tests for F-01 Stage 2: PostgresService Parity & Integrity."""

import pytest
from unittest.mock import MagicMock

from backend.services.postgres_service import PostgresService, TABLE_COLUMNS


def _make_svc():
    svc = PostgresService(url="https://example.supabase.co", key="test-service-key")
    svc._session = MagicMock()
    return svc


def _resp(status_code=200, json_data=None, text="", headers=None):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = json_data if json_data is not None else []
    r.text = text or ""
    r.headers = headers or {}
    return r


def test_camp_members_table_columns_match_migration_002():
    assert TABLE_COLUMNS["camp_members"] == {
        "id", "camp_id", "community_id", "user_id", "joined_via", "joined_at", "is_active"
    }


def test_join_camp_by_code_deployed_schema_and_security():
    svc = _make_svc()

    # Unverified user rejected
    with pytest.raises(PermissionError, match="EMAIL_NOT_VERIFIED"):
        svc.join_camp_by_code("CAMP-ABC123", "usr_w1", user_role="worker", is_verified=False)

    # Admin rejected
    with pytest.raises(PermissionError, match="ROLE_INELIGIBLE"):
        svc.join_camp_by_code("CAMP-ABC123", "usr_a1", user_role="community_admin", is_verified=True)

    # Community mismatch rejected
    svc._session.get.return_value = _resp(200, [{"id": "cmp_1", "name": "C1", "camp_code": "CAMP-ABC123", "community_id": "comm_a", "is_archived": False}])
    with pytest.raises(PermissionError, match="COMMUNITY_MISMATCH"):
        svc.join_camp_by_code("CAMP-ABC123", "usr_w1", user_role="worker", user_community_id="comm_b", is_verified=True)

    # Valid join uses user_id, community_id, joined_via, is_active
    svc._session.get.side_effect = [
        _resp(200, [{"id": "cmp_1", "name": "C1", "camp_code": "CAMP-ABC123", "community_id": "comm_a", "is_archived": False}]),
        _resp(200, [])
    ]
    svc._session.post.return_value = _resp(201, [{"id": "cm_1"}])
    res = svc.join_camp_by_code("CAMP-ABC123", "usr_w1", user_role="worker", user_community_id="comm_a", is_verified=True)
    assert res["status"] == "JOINED"
    posted = svc._session.post.call_args.kwargs["json"]
    assert posted["user_id"] == "usr_w1"
    assert posted["community_id"] == "comm_a"
    assert posted["joined_via"] == "camp_code"
    assert posted["is_active"] is True
    assert "doctor_id" not in posted


def test_list_worker_assigned_camps_uses_user_id_and_is_active():
    svc = _make_svc()
    svc._session.get.side_effect = [
        _resp(200, [{"camp_id": "cmp_1"}]),
        _resp(200, [{"id": "cmp_1", "name": "Active Camp", "is_archived": False}, {"id": "cmp_2", "is_archived": True}])
    ]
    camps = svc.list_worker_assigned_camps("usr_w1", community_id="comm_a")
    assert len(camps) == 1
    assert camps[0]["id"] == "cmp_1"
    first_url = svc._session.get.call_args_list[0].args[0]
    assert "user_id=eq.usr_w1" in first_url
    assert "is_active=eq.true" in first_url


def test_list_records_filters_and_pagination():
    svc = _make_svc()
    svc._session.get.return_value = _resp(
        206,
        [{"id": "rec_1", "person_name": "Ananya", "camps": {"name": "School Camp"}}],
        headers={"Content-Range": "0-0/3"}
    )
    res = svc.list_records(
        camp_id="cmp_1",
        status="needs_review",
        query="Ananya",
        scanned_by="usr_w1",
        page=1,
        limit=1,
        community_id="comm_a"
    )
    called_url = svc._session.get.call_args.args[0]
    assert "scanned_by=eq.usr_w1" in called_url
    assert "status=eq.needs_review" in called_url
    assert "community_id=eq.comm_a" in called_url
    assert "select=*,camps(name)" in called_url
    assert res["total"] == 3
    assert res["total_pages"] == 3
    assert res["has_more"] is True
    assert res["records"][0]["camp_name"] == "School Camp"


def test_insert_record_compensating_rollback_on_records_failure():
    """D6: insert_record uses atomic rpc_create_record_and_attach_reservation and raises on RPC failure."""
    svc = _make_svc()
    svc._session.post.return_value = _resp(400, text="Bad Request")

    with pytest.raises(RuntimeError, match="RPC rpc_create_record_and_attach_reservation failed"):
        svc.insert_record({"id": "rec_fail", "is_paediatric": True, "person_name": "Test"})

    svc._session.post.assert_called_once()
    assert "rpc/rpc_create_record_and_attach_reservation" in svc._session.post.call_args.args[0]


def test_update_record_raises_on_http_failure():
    svc = _make_svc()
    svc._session.get.return_value = _resp(200, [{"id": "rec_1", "is_paediatric": True, "camp_id": "c1", "community_id": "comm_1"}])
    svc._session.patch.return_value = _resp(400, text="Invalid column")

    with pytest.raises(RuntimeError, match="Failed updating paediatric_records"):
        svc.update_record("rec_1", {"person_name": "Updated"})


def test_audit_and_approve_record_gates():
    svc = _make_svc()
    # Consent withheld blocks approval
    svc._session.get.return_value = _resp(200, [{"id": "rec_1", "is_paediatric": True, "consent_given": False}])
    ok, _, reason = svc.approve_record("rec_1", "usr_adm")
    assert ok is False and reason == "consent_withheld"

    # Log and retrieve audit
    svc._session.post.return_value = _resp(201, [{"id": "aud_1"}])
    aud_id = svc.log_record_audit("rec_1", "comm_1", "usr_adm", "community_admin", "approve")
    assert aud_id.startswith("aud_")

    svc._session.get.return_value = _resp(200, [{"id": "aud_1", "action": "approve"}])
    logs = svc.get_record_audit_logs("rec_1")
    assert len(logs) == 1 and logs[0]["action"] == "approve"


def test_student_update_history_and_analytics():
    svc = _make_svc()
    svc._session.get.side_effect = [
        _resp(200, [{"id": "stu_1", "full_name": "Old"}]),
        _resp(200, [{"id": "stu_1", "full_name": "New Name", "canonical_name": "newname"}]),
    ]
    svc._session.patch.return_value = _resp(200, [{"id": "stu_1"}])
    updated = svc.update_student("stu_1", {"full_name": "New Name"})
    assert updated["canonical_name"] == "newname"
    patched = svc._session.patch.call_args.kwargs["json"]
    assert patched["canonical_name"] == "newname"

    svc._session.get.side_effect = None
    svc._session.get.return_value = _resp(200, [{"id": "se_1", "camps": {"name": "Camp X", "date_str": "Today", "location": "Hall"}}])
    hist = svc.get_student_screening_history("stu_1")
    assert hist[0]["camp_name"] == "Camp X"

    svc._session.get.return_value = _resp(200, [
        {
            "status": "reviewed",
            "gender": "Male",
            "age": "10",
            "blood_pressure": "142/92",
            "examination_details": "dental caries, pallor",
            "referral_details": "ophthalmology eye check",
            "extraction_notes": "",
            "created_at": "2026-11-26T05:00:00+00:00"
        },
        {
            "status": "needs_review",
            "gender": "Female",
            "age": "12",
            "blood_pressure": "110/70",
            "examination_details": "clear",
            "referral_details": "no referral",
            "extraction_notes": "",
            "created_at": "2026-11-26T06:00:00+00:00"
        },
    ])
    analytics = svc.get_camp_analytics("cmp_1")
    assert analytics["camp_id"] == "cmp_1"
    assert analytics["total_patients"] == 2
    assert analytics["reviewed"] == 1
    assert analytics["needs_review"] == 1
    assert analytics["review_rate_pct"] == 50.0
    assert analytics["average_age"] == 11.0
    assert analytics["abnormal_bp_count"] == 1
    assert analytics["gender_distribution"]["Male"] == 1
    assert analytics["gender_distribution"]["Female"] == 1
    assert analytics["age_distribution"]["0-18"] == 2
    assert analytics["dental_stats"]["caries_identified"] == 1
    assert analytics["pallor_stats"]["pallor_positive"] == 1
    assert analytics["vision_stats"]["refraction_deficit"] == 1
    assert analytics["referral_distribution"]["Ophthalmology"] == 1
    assert analytics["daily_volume"] == [{"date": "2026-11-26", "count": 2}]


def test_camp_analytics_empty_camp_matches_sqlite_contract(tmp_path):
    from backend import database
    db_file = str(tmp_path / "empty_analytics.db")
    database.init_db(db_file)
    sqlite_res = database.get_camp_analytics("cmp_empty", db_path=db_file)

    svc = _make_svc()
    svc._session.get.return_value = _resp(200, [])
    pg_res = svc.get_camp_analytics("cmp_empty")

    required_keys = {
        "camp_id", "total_patients", "reviewed", "needs_review", "failed",
        "review_rate_pct", "average_age", "abnormal_bp_count",
        "gender_distribution", "age_distribution", "bp_distribution",
        "vision_stats", "dental_stats", "pallor_stats",
        "referral_distribution", "daily_volume"
    }
    assert required_keys.issubset(set(pg_res.keys()))
    for k in set(sqlite_res.keys()):
        assert k in pg_res
        assert pg_res[k] == sqlite_res[k]


def test_list_records_sanitizes_postgrest_reserved_characters():
    svc = _make_svc()
    svc._session.get.return_value = _resp(200, [])

    # Injection attempt with commas, parens, and asterisks must be neutralized
    svc.list_records(query="Ananya,status.eq.approved)*(test", scanned_by="usr_w1", community_id="comm_a")
    called_url = svc._session.get.call_args.args[0]
    or_part = [p for p in called_url.split("&") if p.startswith("or=")][0]
    # Only the 4 intended clauses separated by 3 commas, no extra unescaped commas/parens inside values
    assert or_part.count(",") == 3
    assert "Ananya%20status.eq.approved%20test" in or_part
    assert "scanned_by=eq.usr_w1" in called_url

    # Query consisting solely of reserved grammar characters omits `or=` cleanly
    svc.list_records(query="(),*", scanned_by="usr_w1")
    called_url_empty = svc._session.get.call_args.args[0]
    assert "or=(" not in called_url_empty


def test_join_camp_by_code_handles_concurrent_duplicate_23505():
    svc = _make_svc()
    svc._session.get.side_effect = [
        _resp(200, [{"id": "cmp_1", "name": "C1", "camp_code": "CAMP-ABC123", "community_id": "comm_a", "is_archived": False}]),
        _resp(200, [])  # Initial check sees no row (concurrent race)
    ]
    # Concurrent insert hits unique constraint uq_camp_member (23505)
    svc._session.post.return_value = _resp(
        409,
        text='{"code":"23505","message":"duplicate key value violates unique constraint \\"uq_camp_member\\""}'
    )
    res = svc.join_camp_by_code("CAMP-ABC123", "usr_w1", user_role="worker", user_community_id="comm_a", is_verified=True)
    assert res["success"] is True
    assert res["status"] == "ALREADY_MEMBER"
    assert res["camp_id"] == "cmp_1"

    # Unrelated 409/500 errors must still raise RuntimeError
    svc._session.get.side_effect = [
        _resp(200, [{"id": "cmp_1", "name": "C1", "camp_code": "CAMP-ABC123", "community_id": "comm_a", "is_archived": False}]),
        _resp(200, [])
    ]
    svc._session.post.return_value = _resp(409, text='{"code":"23503","message":"foreign key violation"}')
    with pytest.raises(RuntimeError, match="Failed to join camp"):
        svc.join_camp_by_code("CAMP-ABC123", "usr_w1", user_role="worker", user_community_id="comm_a", is_verified=True)


def test_doctor_creation_no_stray_event_and_safe_role_default():
    svc = _make_svc()
    svc._session.get.return_value = _resp(200, [])
    svc._session.post.return_value = _resp(201, [{"id": "doc_1", "email": "new@clinic.org", "community_role": None}])

    doc = svc.get_or_create_doctor("new@clinic.org", "New User")
    assert doc["community_role"] is None
    # Only 1 POST (doctors), no stray camp_live_events POST
    assert svc._session.post.call_count == 1
    posted = svc._session.post.call_args.kwargs["json"]
    assert posted["community_role"] is None
