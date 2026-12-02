"""Wrap-up 5 Phase C tests: idempotent record creation (C1-C3)."""

from pathlib import Path
import uuid
import pytest

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def w5_c_env(tmp_path, monkeypatch):
    db = str(tmp_path / "w5_c.db")
    monkeypatch.setenv("DATABASE_PATH", db)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("JWT_SECRET", "wrapup5-phase-c-jwt-secret-at-least-32-bytes")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_MODE", "0")
    database.init_db(db)
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["SUPABASE_ENABLED"] = False

    database.create_camp("Camp A", 20, "2026-11-26", camp_id="camp_a", community_id="comm_a", db_path=db)
    database.create_camp("Camp B", 20, "2026-11-26", camp_id="camp_b", community_id="comm_b", db_path=db)
    database.get_or_create_doctor(email="adm_a@c.org", full_name="A", auth_id="adm_a", community_id="comm_a", community_role="community_admin", db_path=db)
    database.get_or_create_doctor(email="adm_b@c.org", full_name="B", auth_id="adm_b", community_id="comm_b", community_role="community_admin", db_path=db)
    tokens = {
        "adm_a": create_access_token(user_id="adm_a", role="community_admin", org_id="comm_a", email="adm_a@c.org"),
        "adm_b": create_access_token(user_id="adm_b", role="community_admin", org_id="comm_b", email="adm_b@c.org"),
    }
    return app.test_client(), db, tokens


def test_c1_idempotent_same_id_twice_creates_one_row(w5_c_env):
    """C1/C3: Same UUID v4 id twice in same community -> 201 then 200 idempotent_replay=True, 1 row."""
    client, db, tokens = w5_c_env
    hdr_a = {"Authorization": f"Bearer {tokens['adm_a']}"}
    rec_uuid = str(uuid.uuid4())
    payload = {"id": rec_uuid, "camp_id": "camp_a", "person_name": "Idem Child", "age": 7}

    r1 = client.post("/api/records", json=payload, headers=hdr_a)
    assert r1.status_code == 201
    assert r1.get_json()["id"] == rec_uuid

    r2 = client.post("/api/records", json={**payload, "person_name": "Modified On Replay"}, headers=hdr_a)
    assert r2.status_code == 200
    j2 = r2.get_json()
    assert j2.get("idempotent_replay") is True
    assert j2["person_name"] == "Idem Child"

    recs = [r for r in database.list_records(camp_id="camp_a", db_path=db) if r["id"] == rec_uuid]
    assert len(recs) == 1


def test_c1_same_id_cross_community_returns_409_without_phi(w5_c_env):
    """C1/C3: Same UUID v4 id from another community -> 409 generic message, original untouched."""
    client, db, tokens = w5_c_env
    hdr_a = {"Authorization": f"Bearer {tokens['adm_a']}"}
    hdr_b = {"Authorization": f"Bearer {tokens['adm_b']}"}
    rec_uuid = str(uuid.uuid4())

    r1 = client.post("/api/records", json={"id": rec_uuid, "camp_id": "camp_a", "person_name": "SECRET_CHILD_PHI_A", "age": 8}, headers=hdr_a)
    assert r1.status_code == 201

    r2 = client.post("/api/records", json={"id": rec_uuid, "camp_id": "camp_b", "person_name": "Other Child", "age": 9}, headers=hdr_b)
    assert r2.status_code == 409
    assert "SECRET_CHILD_PHI_A" not in r2.get_data(as_text=True)

    orig = database.get_record_by_id(rec_uuid, db)
    assert orig["person_name"] == "SECRET_CHILD_PHI_A"
    assert orig["community_id"] == "comm_a"


@pytest.mark.parametrize("bad_id", ["not-a-uuid", str(uuid.uuid1()), "12345", "rec_manual_1"])
def test_c1_invalid_id_returns_400(w5_c_env, bad_id):
    """C1/C3: Non-UUID-v4 id -> 400."""
    client, _, tokens = w5_c_env
    hdr_a = {"Authorization": f"Bearer {tokens['adm_a']}"}
    r = client.post("/api/records", json={"id": bad_id, "camp_id": "camp_a", "person_name": "Bad ID"}, headers=hdr_a)
    assert r.status_code == 400


def test_c1_no_id_still_creates_new_record(w5_c_env):
    """C1/C3: Documented behaviour — omitting id still creates a new record each time."""
    client, db, tokens = w5_c_env
    hdr_a = {"Authorization": f"Bearer {tokens['adm_a']}"}
    r1 = client.post("/api/records", json={"camp_id": "camp_a", "person_name": "No ID Child"}, headers=hdr_a)
    r2 = client.post("/api/records", json={"camp_id": "camp_a", "person_name": "No ID Child"}, headers=hdr_a)
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.get_json()["id"] != r2.get_json()["id"]


def test_c2_frontend_draft_uuid_lifecycle():
    """C2: frontend/js/app.js generates draftRecordId once per draft and clears it after save."""
    app_js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert "draftRecordId: null" in app_js
    assert "_generateUuidV4" in app_js
    assert "id: draftId || undefined" in app_js and "state.draftRecordId" in app_js
    assert "state.draftRecordId = null;" in app_js
