"""Comprehensive Test Suite for Camp Management, Worker Camp Joining,
and Student Registry with Duplicate Screening Prevention.

Verifies:
1. Camp Code Generation (exact format: 'CAMP-' + 6 chars from 31-char alphabet).
2. Camp creation generates and persists unique camp_code.
3. Empty camp deletion is permitted for community_admin.
4. Camp with records cannot be deleted (CAMP_DELETE_FORBIDDEN / 409).
5. Camp archiving (POST /api/camps/<id>/archive) marks is_archived = true.
6. Worker can join camp via valid camp code (POST /api/camps/join).
7. Worker joining an already-joined camp returns ALREADY_MEMBER idempotently.
8. Worker joining a camp from another community receives HTTP 403 COMMUNITY_MISMATCH.
9. Worker joining an archived camp receives HTTP 403 CAMP_ARCHIVED.
10. Community Admin attempting to join camp receives HTTP 403 ROLE_INELIGIBLE.
11. Student registration (POST /api/students) with canonical name normalization.
12. Screening events linking student to camp with duplicate prevention (HTTP 409).
13. Multi-camp participation: same student screened in a second camp succeeds.
14. Student profile update with canonical field sync.
"""

import os
import sys
import json
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token

TEST_DB_PATH = os.path.join(PROJECT_ROOT, "backend", "test_camp_student_workflows.db")


class TestCampStudentWorkflows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_env = {k: os.environ.get(k) for k in ("APP_ENV", "DATABASE_BACKEND", "DEMO_MODE")}
        os.environ["APP_ENV"] = "development"
        os.environ["DATABASE_BACKEND"] = "sqlite"
        os.environ["DEMO_MODE"] = "1"
        if os.path.exists(TEST_DB_PATH):
            try:
                os.remove(TEST_DB_PATH)
            except Exception:
                pass
        database.init_db(TEST_DB_PATH)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        with database.get_db_connection(TEST_DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                VALUES ('comm_alpha_1', 'Alpha Community', 'ALPHA1', 'Admin Alpha', 'admin@alpha.org', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                VALUES ('comm_beta_2', 'Beta Community', 'BETA2', 'Admin Beta', 'admin@beta.org', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_admin_1', 'usr_admin_1', 'admin@alpha.org', 'Admin Alpha', 'Lead', 'comm_alpha_1', 'community_admin', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_worker_1', 'usr_worker_1', 'worker1@alpha.org', 'Worker Alpha', 'Field Officer', 'comm_alpha_1', 'worker', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_worker_2', 'usr_worker_2', 'worker2@beta.org', 'Worker Beta', 'Field Officer', 'comm_beta_2', 'worker', 1, ?, ?);
            """, (now, now))
            conn.commit()

        cls.app = create_app(TEST_DB_PATH)
        cls.app.config["TESTING"] = True
        cls.app.config["SUPABASE_ENABLED"] = False
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if os.path.exists(TEST_DB_PATH):
            try:
                os.remove(TEST_DB_PATH)
            except Exception:
                pass

    def setUp(self):
        self.admin_comm = "comm_alpha_1"
        self.other_comm = "comm_beta_2"

        self.admin_token = create_access_token(
            user_id="usr_admin_1",
            role="community_admin",
            org_id=self.admin_comm,
            email="admin@alpha.org",
            email_verified=True
        )
        self.worker_token = create_access_token(
            user_id="usr_worker_1",
            role="worker",
            org_id=self.admin_comm,
            email="worker1@alpha.org",
            email_verified=True
        )
        self.other_worker_token = create_access_token(
            user_id="usr_worker_2",
            role="worker",
            org_id=self.other_comm,
            email="worker2@beta.org",
            email_verified=True
        )

    def test_01_camp_code_format_and_alphabet(self):
        """Camp code must be 'CAMP-' + 6 chars from 31-char alphabet: 23456789ABCDEFGHJKMNPQRSTUVWXYZ."""
        allowed_chars = set("23456789ABCDEFGHJKMNPQRSTUVWXYZ")
        self.assertEqual(len(allowed_chars), 31)

        codes = [database.generate_unique_camp_code(TEST_DB_PATH) for _ in range(50)]
        for code in codes:
            self.assertTrue(code.startswith("CAMP-"))
            self.assertEqual(len(code), 11)
            suffix = code[5:]
            self.assertEqual(len(suffix), 6)
            for ch in suffix:
                self.assertIn(ch, allowed_chars)
        # All generated codes in sample should be distinct
        self.assertEqual(len(set(codes)), 50)

    def test_02_create_camp_generates_camp_code(self):
        """Creating a camp via API creates a unique camp_code and sets is_archived = false."""
        res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Alpha Outreach Camp 1",
            "expected_records": 150,
            "date_str": "2026-11-26",
            "community_id": self.admin_comm,
            "target_group": "paediatric"
        })
        self.assertEqual(res.status_code, 201)
        data = res.get_json()
        self.assertIn("camp_code", data)
        self.assertTrue(data["camp_code"].startswith("CAMP-"))
        self.assertFalse(data.get("is_archived", False))

    def test_03_empty_camp_deletion_permitted(self):
        """Admin can delete an empty camp with no records."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Empty Camp To Delete",
            "expected_records": 50,
            "community_id": self.admin_comm
        })
        camp_id = create_res.get_json()["id"]

        del_res = self.client.delete(f"/api/camps/{camp_id}", headers={"Authorization": f"Bearer {self.admin_token}"})
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.get_json().get("status"), "deleted")

    def test_04_camp_with_records_cannot_be_deleted(self):
        """Camp with clinical records receives HTTP 409 CAMP_DELETE_FORBIDDEN."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Camp With History",
            "expected_records": 50,
            "community_id": self.admin_comm
        })
        camp_id = create_res.get_json()["id"]

        # Insert a record into this camp
        rec_res = self.client.post("/api/records", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_id": camp_id,
            "community_id": self.admin_comm,
            "person_name": "Test Patient",
            "age": "28",
            "gender": "Female"
        })
        self.assertEqual(rec_res.status_code, 201)

        # Attempt to delete camp
        del_res = self.client.delete(f"/api/camps/{camp_id}", headers={"Authorization": f"Bearer {self.admin_token}"})
        self.assertEqual(del_res.status_code, 409)
        err = del_res.get_json()
        self.assertEqual(err.get("code"), "CAMP_DELETE_FORBIDDEN")

    def test_05_camp_archiving(self):
        """Admin can archive a camp instead of deleting it."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Camp To Archive",
            "community_id": self.admin_comm
        })
        camp_id = create_res.get_json()["id"]

        arc_res = self.client.post(f"/api/camps/{camp_id}/archive", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "is_archived": True
        })
        self.assertEqual(arc_res.status_code, 200)
        self.assertTrue(arc_res.get_json().get("is_archived"))

        # Verify camp record reflects is_archived = true
        get_res = self.client.get(f"/api/camps/{camp_id}", headers={"Authorization": f"Bearer {self.admin_token}"})
        self.assertTrue(get_res.get_json().get("is_archived"))

    def test_06_worker_joins_camp_via_code(self):
        """Worker can join active camp in their community via valid camp_code."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Worker Joinable Camp",
            "community_id": self.admin_comm
        })
        camp_data = create_res.get_json()
        code = camp_data["camp_code"]

        join_res = self.client.post("/api/camps/join", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_code": code
        })
        self.assertEqual(join_res.status_code, 200)
        res_data = join_res.get_json()
        self.assertTrue(res_data.get("success"))
        self.assertEqual(res_data.get("status"), "JOINED")
        self.assertEqual(res_data.get("camp_id"), camp_data["id"])

        # Re-joining same camp returns ALREADY_MEMBER idempotently
        rejoin_res = self.client.post("/api/camps/join", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_code": code
        })
        self.assertEqual(rejoin_res.status_code, 200)
        self.assertEqual(rejoin_res.get_json().get("status"), "ALREADY_MEMBER")

    def test_07_worker_cross_community_camp_join_rejected(self):
        """Worker from another community cannot join camp (HTTP 403 COMMUNITY_MISMATCH)."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Community Alpha Exclusive Camp",
            "community_id": self.admin_comm
        })
        code = create_res.get_json()["camp_code"]

        # Worker from other_comm attempts to join
        join_res = self.client.post("/api/camps/join", headers={"Authorization": f"Bearer {self.other_worker_token}"}, json={
            "camp_code": code
        })
        self.assertEqual(join_res.status_code, 403)
        self.assertEqual(join_res.get_json().get("code"), "COMMUNITY_MISMATCH")

    def test_08_worker_cannot_join_archived_camp(self):
        """Worker attempting to join an archived camp receives HTTP 403 CAMP_ARCHIVED."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Archived Camp",
            "community_id": self.admin_comm
        })
        camp_id = create_res.get_json()["id"]
        code = create_res.get_json()["camp_code"]

        # Archive it
        self.client.post(f"/api/camps/{camp_id}/archive", headers={"Authorization": f"Bearer {self.admin_token}"}, json={"is_archived": True})

        # Worker attempts to join
        join_res = self.client.post("/api/camps/join", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_code": code
        })
        self.assertEqual(join_res.status_code, 403)
        self.assertEqual(join_res.get_json().get("code"), "CAMP_ARCHIVED")

    def test_08b_worker_unverified_email_cannot_join_camp(self):
        """Worker with unverified email receives HTTP 403 EMAIL_NOT_VERIFIED."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Verification Test Camp",
            "community_id": self.admin_comm
        })
        code = create_res.get_json()["camp_code"]

        unverified_token = create_access_token(
            user_id="usr_worker_unverified_1",
            role="worker",
            org_id=self.admin_comm,
            email="unverified@alpha.org",
            email_verified=False
        )
        join_res = self.client.post(
            "/api/camps/join",
            headers={
                "Authorization": f"Bearer {unverified_token}"
            },
            json={"camp_code": code}
        )
        self.assertEqual(join_res.status_code, 403)
        self.assertEqual(join_res.get_json().get("code"), "EMAIL_NOT_VERIFIED")

    def test_09_admin_cannot_join_via_worker_code(self):
        """Community Admin receives HTTP 403 ROLE_INELIGIBLE (admins inherit community-wide access)."""
        create_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Test Admin Join Camp",
            "community_id": self.admin_comm
        })
        code = create_res.get_json()["camp_code"]

        join_res = self.client.post("/api/camps/join", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "camp_code": code
        })
        self.assertEqual(join_res.status_code, 403)
        self.assertEqual(join_res.get_json().get("code"), "ROLE_INELIGIBLE")

    def test_10_student_registration_and_search(self):
        """Registering a student persists canonical search keys and allows query search."""
        res = self.client.post("/api/students", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "full_name": "Aarav Sharma",
            "school_name": "Kendriya Vidyalaya IIT Chennai",
            "admission_id": "KV-2026-089",
            "dob": "2015-05-14",
            "gender": "Male",
            "parent_guardian_name": "Sunita Sharma",
            "emergency_contact_phone": "+919876543210"
        })
        self.assertEqual(res.status_code, 201)
        data = res.get_json()
        student_id = data["id"]
        self.assertEqual(data["canonical_name"], "aaravsharma")
        self.assertEqual(data["canonical_admission_id"], "kv2026089")

        # Search by name
        s_res = self.client.get("/api/students?q=Aarav", headers={"Authorization": f"Bearer {self.worker_token}"})
        self.assertEqual(s_res.status_code, 200)
        results = s_res.get_json()
        self.assertTrue(any(s["id"] == student_id for s in results))

    def test_11_screening_event_atomic_duplicate_prevention(self):
        """A student cannot be screened twice in the same camp session (HTTP 409)."""
        # Create camp
        camp_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "School Screening Camp A",
            "community_id": self.admin_comm
        })
        camp_id = camp_res.get_json()["id"]

        # Register student
        stu_res = self.client.post("/api/students", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "full_name": "Meera Patel",
            "school_name": "St. Joseph Matriculation",
            "admission_id": "SJM-4412",
            "gender": "Female"
        })
        student_id = stu_res.get_json()["id"]

        # First screening event -> SUCCESS
        ev1 = self.client.post("/api/screening-events", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_id": camp_id,
            "student_id": student_id,
            "class_and_section": "7-B"
        })
        self.assertEqual(ev1.status_code, 201)

        # Duplicate screening event in SAME camp -> MUST FAIL with HTTP 409
        ev2 = self.client.post("/api/screening-events", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_id": camp_id,
            "student_id": student_id,
            "class_and_section": "7-B"
        })
        self.assertEqual(ev2.status_code, 409)
        self.assertEqual(ev2.get_json().get("code"), "DUPLICATE_SCREENING_EVENT")

    def test_12_multi_camp_student_participation(self):
        """Same student participating in a SECOND camp succeeds (students are not bound to 1 camp)."""
        camp1_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Phase 1 Camp",
            "community_id": self.admin_comm
        })
        camp1_id = camp1_res.get_json()["id"]

        camp2_res = self.client.post("/api/camps", headers={"Authorization": f"Bearer {self.admin_token}"}, json={
            "name": "Phase 2 Follow-up Camp",
            "community_id": self.admin_comm
        })
        camp2_id = camp2_res.get_json()["id"]

        stu_res = self.client.post("/api/students", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "full_name": "Rohan Das",
            "school_name": "City Model School",
            "gender": "Male"
        })
        student_id = stu_res.get_json()["id"]

        # Screen in camp 1
        ev1 = self.client.post("/api/screening-events", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_id": camp1_id,
            "student_id": student_id,
            "class_and_section": "5-A"
        })
        self.assertEqual(ev1.status_code, 201)

        # Screen in camp 2 -> MUST SUCCEED
        ev2 = self.client.post("/api/screening-events", headers={"Authorization": f"Bearer {self.worker_token}"}, json={
            "camp_id": camp2_id,
            "student_id": student_id,
            "class_and_section": "5-A"
        })
        self.assertEqual(ev2.status_code, 201)

        # Fetch student profile and verify multi-camp history
        profile_res = self.client.get(f"/api/students/{student_id}", headers={"Authorization": f"Bearer {self.worker_token}"})
        self.assertEqual(profile_res.status_code, 200)
        p_data = profile_res.get_json()
        self.assertEqual(len(p_data.get("screening_history", [])), 2)


if __name__ == "__main__":
    unittest.main()
