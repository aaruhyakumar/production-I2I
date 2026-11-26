"""Package 1 Safety Defect Tests: Release Authorization & Camp Join Precedence."""

import os
import tempfile
import unittest
from datetime import datetime, timezone

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


class TestPackage1SafetyFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_env = {k: os.environ.get(k) for k in ("DEMO_MODE", "DATABASE_BACKEND")}
        os.environ["DEMO_MODE"] = "0"
        os.environ["DATABASE_BACKEND"] = "sqlite"
        cls.db_fd, cls.db_path = tempfile.mkstemp(suffix="_pkg1_test.db")
        os.close(cls.db_fd)
        database.init_db(cls.db_path)

        now = datetime.now(timezone.utc).isoformat()
        with database.get_db_connection(cls.db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                VALUES ('comm_alpha', 'Community Alpha', 'ALPHA1', 'Admin Alpha', 'admin@alpha.org', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                VALUES ('comm_beta', 'Community Beta', 'BETA1', 'Admin Beta', 'admin@beta.org', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO camps (id, name, location, date_str, target_group, community_id, camp_code, created_at)
                VALUES ('camp_alpha_1', 'Alpha Camp 1', 'North', ?, 'All', 'comm_alpha', 'CAMP-ALPHA1', ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO camps (id, name, location, date_str, target_group, community_id, camp_code, created_at)
                VALUES ('camp_beta_1', 'Beta Camp 1', 'East', ?, 'All', 'comm_beta', 'CAMP-BETA01', ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_admin_alpha', 'usr_admin_alpha', 'admin@alpha.org', 'Admin Alpha', 'Admin', 'comm_alpha', 'community_admin', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_worker_alpha1', 'usr_worker_alpha1', 'w1@alpha.org', 'Worker 1', 'Worker', 'comm_alpha', 'worker', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_worker_alpha2', 'usr_worker_alpha2', 'w2@alpha.org', 'Worker 2', 'Worker', 'comm_alpha', 'worker', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_admin_beta', 'usr_admin_beta', 'admin@beta.org', 'Admin Beta', 'Admin', 'comm_beta', 'community_admin', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, is_active, created_at, updated_at)
                VALUES ('usr_worker_beta1', 'usr_worker_beta1', 'wb@beta.org', 'Worker Beta', 'Worker', 'comm_beta', 'worker', 1, ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, person_name, age, gender, status, scanned_by, created_at, updated_at)
                VALUES ('rec_w1_alpha', 'camp_alpha_1', 'comm_alpha', 'Child One', 8, 'Male', 'needs_review', 'usr_worker_alpha1', ?, ?);
            """, (now, now))
            conn.commit()

        cls.app = create_app(db_path=cls.db_path)
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

        cls.tok_admin_alpha = create_access_token("usr_admin_alpha", "community_admin", org_id="comm_alpha", email="admin@alpha.org")
        cls.tok_w1_alpha = create_access_token("usr_worker_alpha1", "worker", org_id="comm_alpha", email="w1@alpha.org")
        cls.tok_w2_alpha = create_access_token("usr_worker_alpha2", "worker", org_id="comm_alpha", email="w2@alpha.org")
        cls.tok_admin_beta = create_access_token("usr_admin_beta", "community_admin", org_id="comm_beta", email="admin@beta.org")
        cls.tok_w1_beta = create_access_token("usr_worker_beta1", "worker", org_id="comm_beta", email="wb@beta.org", email_verified=True)

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if os.path.exists(cls.db_path):
            try:
                os.remove(cls.db_path)
            except Exception:
                pass

    # --- Defect 1: POST /api/records/<record_id>/release authorization ---
    def test_release_admin_same_community_allowed(self):
        res = self.client.post(
            "/api/records/rec_w1_alpha/release",
            headers={"Authorization": f"Bearer {self.tok_admin_alpha}"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["success"])

    def test_release_worker_owner_allowed(self):
        res = self.client.post(
            "/api/records/rec_w1_alpha/release",
            headers={"Authorization": f"Bearer {self.tok_w1_alpha}"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["success"])

    def test_release_worker_not_owner_denied_403(self):
        res = self.client.post(
            "/api/records/rec_w1_alpha/release",
            headers={"Authorization": f"Bearer {self.tok_w2_alpha}"},
        )
        self.assertEqual(res.status_code, 403)

    def test_release_cross_community_admin_and_worker_denied_403(self):
        res_admin = self.client.post(
            "/api/records/rec_w1_alpha/release",
            headers={"Authorization": f"Bearer {self.tok_admin_beta}"},
        )
        self.assertEqual(res_admin.status_code, 403)

        res_worker = self.client.post(
            "/api/records/rec_w1_alpha/release",
            headers={"Authorization": f"Bearer {self.tok_w1_beta}"},
        )
        self.assertEqual(res_worker.status_code, 403)

    def test_release_missing_or_invalid_token_401(self):
        res_no_tok = self.client.post("/api/records/rec_w1_alpha/release")
        self.assertEqual(res_no_tok.status_code, 401)

        res_bad_tok = self.client.post(
            "/api/records/rec_w1_alpha/release",
            headers={"Authorization": "Bearer invalid.jwt.token"},
        )
        self.assertEqual(res_bad_tok.status_code, 401)

    def test_release_unknown_record_404(self):
        res = self.client.post(
            "/api/records/rec_does_not_exist/release",
            headers={"Authorization": f"Bearer {self.tok_admin_alpha}"},
        )
        self.assertEqual(res.status_code, 404)

    # --- Defect 2: Camp join error precedence ---
    def test_join_camp_verified_worker_wrong_community_returns_community_mismatch(self):
        res = self.client.post(
            "/api/camps/join",
            headers={"Authorization": f"Bearer {self.tok_w1_beta}"},
            json={"camp_code": "CAMP-ALPHA1"},
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "COMMUNITY_MISMATCH")
