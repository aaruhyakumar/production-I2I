"""Tests for Step 1: Doctor access gating, strict login role check, and worker camp-code joining."""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


class TestStep1AuthAndCampJoin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_fd, cls.db_path = tempfile.mkstemp(suffix="_step1_test.db")
        os.close(cls.db_fd)
        database.init_db(cls.db_path)

        with database.get_db_connection(cls.db_path) as conn:
            cur = conn.cursor()
            now = datetime.now(timezone.utc).isoformat()
            cur.execute(
                """INSERT INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                   VALUES ('comm_real', 'Real Clinic', 'REAL1', 'Dr. Owner', 'owner@real.org', ?, ?);""",
                (now, now),
            )
            cur.execute(
                """INSERT INTO camps (id, name, location, date_str, target_group, community_id, camp_code, created_at)
                   VALUES ('camp_real_1', 'Real Camp 1', 'Chennai', 'Today', 'adult', 'comm_real', 'CAMP-REAL01', ?);""",
                (now,),
            )
            cur.execute(
                """INSERT INTO camps (id, name, location, date_str, target_group, community_id, camp_code, created_at)
                   VALUES ('camp_real_2', 'Real Camp 2', 'Chennai', 'Today', 'adult', 'comm_real', 'CAMP-REAL02', ?);""",
                (now,),
            )
            cur.execute(
                """INSERT INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, created_at, updated_at)
                   VALUES ('doc_owner', 'doc_owner', 'owner@real.org', 'Dr. Owner', 'Physician', 'comm_real', 'community_admin', ?, ?);""",
                (now, now),
            )
            cur.execute(
                """INSERT INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, created_at, updated_at)
                   VALUES ('wrk_unassigned', 'wrk_unassigned', 'worker.new@camp.org', 'New Worker', 'Field Worker', 'comm_default', 'worker', ?, ?);""",
                (now, now),
            )
            conn.commit()

        cls.app = create_app(cls.db_path)
        cls.app.config["TESTING"] = True
        cls.app.config["SUPABASE_ENABLED"] = False
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        if os.path.exists(cls.db_path):
            try:
                os.remove(cls.db_path)
            except Exception:
                pass

    def test_doctor_signup_requires_access_code_when_configured(self):
        self.app.config["ENFORCE_DOCTOR_ACCESS_CODE"] = True
        try:
            with patch.dict(os.environ, {"DOCTOR_ACCESS_CODE": "SECRET-DOC-99", "APP_ENV": "development"}):
                bad = self.client.post("/api/auth/signup", json={
                    "email": "unauthorized.doc@test.org",
                    "password": "Password123!",
                    "full_name": "Random Person",
                    "role": "community_admin",
                    "account_type": "doctor",
                })
                self.assertEqual(bad.status_code, 403)
                self.assertEqual(bad.get_json()["code"], "DOCTOR_ACCESS_REQUIRED")

                wrong = self.client.post("/api/auth/signup", json={
                    "email": "unauthorized.doc@test.org",
                    "password": "Password123!",
                    "full_name": "Random Person",
                    "role": "community_admin",
                    "account_type": "doctor",
                    "doctor_access_code": "WRONG",
                })
                self.assertEqual(wrong.status_code, 403)

                ok = self.client.post("/api/auth/signup", json={
                    "email": "approved.doc@test.org",
                    "password": "Password123!",
                    "full_name": "Dr. Approved",
                    "role": "community_admin",
                    "account_type": "doctor",
                    "doctor_access_code": "SECRET-DOC-99",
                })
                self.assertEqual(ok.status_code, 201)
        finally:
            self.app.config.pop("ENFORCE_DOCTOR_ACCESS_CODE", None)

    def test_login_rejects_role_mismatch(self):
        import backend.app as _app_mod
        with patch.object(_app_mod.SupabaseService, "is_configured", return_value=True), \
             patch.object(_app_mod.SupabaseService, "auth_sign_in", return_value={
                 "success": True,
                 "access_token": "tok_worker",
                 "refresh_token": "ref_worker",
                 "user": {
                     "id": "wrk_unassigned",
                     "email": "worker.new@camp.org",
                     "user_metadata": {"role": "worker", "account_type": "user", "full_name": "New Worker"},
                     "app_metadata": {}
                 }
             }), \
             patch.object(_app_mod.SupabaseService, "get_user_community_memberships", return_value=[]):
            res = self.client.post("/api/auth/login", json={
                "email": "worker.new@camp.org",
                "password": "Password123!",
                "expected_role": "community_admin",
            })
            self.assertEqual(res.status_code, 403)
            self.assertEqual(res.get_json()["code"], "ROLE_MISMATCH")

            res_ok = self.client.post("/api/auth/login", json={
                "email": "worker.new@camp.org",
                "password": "Password123!",
                "expected_role": "worker",
            })
            self.assertEqual(res_ok.status_code, 200)
            self.assertEqual(res_ok.get_json()["user"]["role"], "worker")

    def test_unassigned_worker_joins_camp_and_sees_only_joined_camps(self):
        tok_worker = create_access_token(
            user_id="wrk_unassigned",
            role="worker",
            org_id="comm_default",
            email="worker.new@camp.org",
            email_verified=True,
        )
        # Before joining, worker sees 0 camps
        r0 = self.client.get("/api/camps", headers={"Authorization": f"Bearer {tok_worker}"})
        self.assertEqual(r0.status_code, 200)
        self.assertEqual(len(r0.get_json()), 0)

        # Join camp_real_1 via CAMP-REAL01 (no COMMUNITY_MISMATCH despite comm_default)
        rj = self.client.post(
            "/api/camps/join",
            headers={"Authorization": f"Bearer {tok_worker}"},
            json={"camp_code": "CAMP-REAL01"},
        )
        self.assertEqual(rj.status_code, 200)
        self.assertEqual(rj.get_json()["camp_id"], "camp_real_1")

        # Now worker sees ONLY camp_real_1 (not camp_real_2)
        r1 = self.client.get("/api/camps", headers={"Authorization": f"Bearer {tok_worker}"})
        self.assertEqual(r1.status_code, 200)
        camps = r1.get_json()
        self.assertEqual(len(camps), 1)
        self.assertEqual(camps[0]["id"], "camp_real_1")

    def test_passwordless_worker_join_login_with_camp_code(self):
        bad = self.client.post("/api/auth/worker-join", json={"camp_code": "CAMP-NOPE99", "worker_name": "Alex"})
        self.assertEqual(bad.status_code, 404)
        self.assertEqual(bad.get_json()["code"], "CAMP_NOT_FOUND")

        ok = self.client.post("/api/auth/worker-join", json={"camp_code": "CAMP-REAL02", "worker_name": "Alex"})
        self.assertEqual(ok.status_code, 200)
        data = ok.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["user"]["role"], "worker")
        self.assertEqual(data["camp"]["id"], "camp_real_2")
        tok = data["token"]

        r_camps = self.client.get("/api/camps", headers={"Authorization": f"Bearer {tok}"})
        self.assertEqual(r_camps.status_code, 200)
        self.assertEqual([c["id"] for c in r_camps.get_json()], ["camp_real_2"])


if __name__ == "__main__":
    unittest.main()
