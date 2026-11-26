"""Ink2Insights - Two-Role Authorization Model Test Suite

Comprehensive tests verifying the strict two-role model ('community_admin', 'worker'):
1. Worker reviewing own record: allowed (HTTP 200).
2. Worker reviewing another worker's record: forbidden (HTTP 403).
3. Worker approving own record: allowed (HTTP 200).
4. Worker approving another worker's record: forbidden (HTTP 403).
5. Worker viewing own audit history: allowed (HTTP 200).
6. Worker viewing another worker's audit history: forbidden (HTTP 403).
7. Admin accessing records across camps in own community: allowed (HTTP 200).
8. Admin accessing another community's records: forbidden (HTTP 403).
9. Worker editing identity fields on own record: allowed (HTTP 200).
10. Worker editing clinical fields: forbidden (HTTP 403).
11. Worker editing another worker's record: forbidden (HTTP 403).
12. Role validation: Both valid roles accepted; unsupported legacy roles rejected.
13. All four exports enforce admin role and community/camp isolation.
14. Export audit insertion failure prevents file delivery (fails closed).
15. Staging launcher explicitly sets APP_ENV=staging.
"""

import os
import sys
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(REPO_ROOT, "backend")
for p in [REPO_ROOT, BACKEND_DIR]:
    if p not in sys.path:
        sys.path.insert(0, p)

from backend import database
from backend.app import create_app
from backend.services.auth_service import create_access_token


class TestTwoRoleAuthorization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_env = {k: os.environ.get(k) for k in ("DEMO_MODE", "DATABASE_BACKEND")}
        os.environ["DEMO_MODE"] = "0"
        os.environ["DATABASE_BACKEND"] = "sqlite"
        # Create an isolated temporary SQLite database for testing
        cls.db_fd, cls.db_path = tempfile.mkstemp(suffix="_two_role_test.db")
        os.close(cls.db_fd)
        database.init_db(cls.db_path)

        # Seed Community 1 and Community 2
        with database.get_db_connection(cls.db_path) as conn:
            cur = conn.cursor()
            now = datetime.now(timezone.utc).isoformat()
            cur.execute("""
                INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                VALUES ('comm_alpha', 'Community Alpha', 'ALPHA1', 'Admin Alpha', 'admin@alpha.org', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at, expires_at)
                VALUES ('comm_beta', 'Community Beta', 'BETA1', 'Admin Beta', 'admin@beta.org', ?, ?);
            """, (now, now))

            # Seed camps in Alpha
            cur.execute("""
                INSERT OR REPLACE INTO camps (id, name, location, date_str, target_group, community_id, created_at)
                VALUES ('camp_alpha_1', 'Alpha Camp 1', 'North', ?, 'All', 'comm_alpha', ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO camps (id, name, location, date_str, target_group, community_id, created_at)
                VALUES ('camp_alpha_2', 'Alpha Camp 2', 'South', ?, 'All', 'comm_alpha', ?);
            """, (now, now))

            # Seed camp in Beta
            cur.execute("""
                INSERT OR REPLACE INTO camps (id, name, location, date_str, target_group, community_id, created_at)
                VALUES ('camp_beta_1', 'Beta Camp 1', 'East', ?, 'All', 'comm_beta', ?);
            """, (now, now))

            # Seed doctor profiles
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, created_at, updated_at)
                VALUES ('usr_admin_alpha', 'usr_admin_alpha', 'admin@alpha.org', 'Admin Alpha', 'Admin', 'comm_alpha', 'community_admin', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, created_at, updated_at)
                VALUES ('usr_worker_1', 'usr_worker_1', 'worker1@alpha.org', 'Worker One', 'Worker', 'comm_alpha', 'worker', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, created_at, updated_at)
                VALUES ('usr_worker_2', 'usr_worker_2', 'worker2@alpha.org', 'Worker Two', 'Worker', 'comm_alpha', 'worker', ?, ?);
            """, (now, now))
            cur.execute("""
                INSERT OR REPLACE INTO doctors (id, auth_id, email, full_name, specialization, community_id, community_role, created_at, updated_at)
                VALUES ('usr_admin_beta', 'usr_admin_beta', 'admin@beta.org', 'Admin Beta', 'Admin', 'comm_beta', 'community_admin', ?, ?);
            """, (now, now))

            # Seed records
            # rec_1: belongs to Alpha Camp 1, scanned by worker 1
            cur.execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, scanned_by, person_name, status, created_at, updated_at)
                VALUES ('rec_alpha_worker1', 'camp_alpha_1', 'comm_alpha', 'usr_worker_1', 'John Doe', 'needs_review', ?, ?);
            """, (now, now))
            # rec_2: belongs to Alpha Camp 2, scanned by worker 2
            cur.execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, scanned_by, person_name, status, created_at, updated_at)
                VALUES ('rec_alpha_worker2', 'camp_alpha_2', 'comm_alpha', 'usr_worker_2', 'Jane Smith', 'needs_review', ?, ?);
            """, (now, now))
            # rec_3: belongs to Beta Camp 1, scanned by someone in Beta
            cur.execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, scanned_by, person_name, status, created_at, updated_at)
                VALUES ('rec_beta_worker', 'camp_beta_1', 'comm_beta', 'usr_beta_user', 'Bob Beta', 'needs_review', ?, ?);
            """, (now, now))
            # rec_paed: paediatric record in camp_alpha_1, scanned by worker 1
            cur.execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, scanned_by, person_name, status, is_paediatric, target_group, created_at, updated_at)
                VALUES ('rec_alpha_paed', 'camp_alpha_1', 'comm_alpha', 'usr_worker_1', 'Child Doe', 'needs_review', 1, 'paediatric', ?, ?);
            """, (now, now))

            conn.commit()

        # Initialize Flask test app
        cls.flask_app = create_app(cls.db_path)
        cls.flask_app.config["TESTING"] = True
        cls.flask_app.config["SUPABASE_ENABLED"] = False
        cls.client = cls.flask_app.test_client()

        # Create valid tokens
        cls.token_admin_alpha = create_access_token(user_id="usr_admin_alpha", role="community_admin", org_id="comm_alpha", email="admin@alpha.org")
        cls.token_admin_beta = create_access_token(user_id="usr_admin_beta", role="community_admin", org_id="comm_beta", email="admin@beta.org")
        cls.token_worker_1 = create_access_token(user_id="usr_worker_1", role="worker", org_id="comm_alpha", email="worker1@alpha.org")
        cls.token_worker_2 = create_access_token(user_id="usr_worker_2", role="worker", org_id="comm_alpha", email="worker2@alpha.org")
        cls.token_legacy_doctor = create_access_token(user_id="usr_doctor", role="doctor", org_id="comm_alpha", email="doctor@alpha.org")
        cls.token_legacy_fw = create_access_token(user_id="usr_fw", role="field_worker", org_id="comm_alpha", email="fw@alpha.org")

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

    # -------------------------------------------------------------------------
    # 1. Clinical Review Tests
    # -------------------------------------------------------------------------
    def test_worker_review_own_record_allowed(self):
        """Worker reviewing own record is allowed (HTTP 200)."""
        res = self.client.put(
            "/api/records/rec_alpha_worker1/review",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"reviewed_by": "Worker One", "notes": "Checked details"}
        )
        self.assertEqual(res.status_code, 200)

    def test_worker_review_other_worker_record_forbidden(self):
        """Worker reviewing another worker's record is blocked with HTTP 403."""
        res = self.client.put(
            "/api/records/rec_alpha_worker2/review",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"reviewed_by": "Worker One"}
        )
        self.assertEqual(res.status_code, 403)
        data = res.get_json()
        self.assertEqual(data.get("error"), "forbidden")

    def test_admin_review_across_camps_allowed(self):
        """Admin can review records across all camps in their own community."""
        # Record in camp 1
        res1 = self.client.put(
            "/api/records/rec_alpha_worker1/review",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={"reviewed_by": "Admin Alpha"}
        )
        self.assertEqual(res1.status_code, 200)

        # Record in camp 2
        res2 = self.client.put(
            "/api/records/rec_alpha_worker2/review",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={"reviewed_by": "Admin Alpha"}
        )
        self.assertEqual(res2.status_code, 200)

    def test_admin_review_other_community_forbidden(self):
        """Admin reviewing record in another community is blocked with HTTP 403."""
        res = self.client.put(
            "/api/records/rec_beta_worker/review",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={"reviewed_by": "Admin Alpha"}
        )
        self.assertEqual(res.status_code, 403)

    # -------------------------------------------------------------------------
    # 2. Clinical Approval Tests
    # -------------------------------------------------------------------------
    def test_worker_approve_own_record_allowed(self):
        """Worker approving own record is allowed (HTTP 200)."""
        res = self.client.post(
            "/api/records/rec_alpha_worker1/approve",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={}
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json().get("status"), "approved")

    def test_worker_approve_other_worker_record_forbidden(self):
        """Worker approving another worker's record is blocked with HTTP 403."""
        res = self.client.post(
            "/api/records/rec_alpha_worker2/approve",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={}
        )
        self.assertEqual(res.status_code, 403)

    def test_admin_approve_in_own_community_allowed(self):
        """Admin can approve records across camps in own community."""
        res = self.client.post(
            "/api/records/rec_alpha_worker2/approve",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={}
        )
        self.assertEqual(res.status_code, 200)

    def test_admin_approve_other_community_forbidden(self):
        """Admin approving record from another community receives HTTP 403."""
        res = self.client.post(
            "/api/records/rec_beta_worker/approve",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={}
        )
        self.assertEqual(res.status_code, 403)

    # -------------------------------------------------------------------------
    # 3. Audit History Tests
    # -------------------------------------------------------------------------
    def test_worker_view_own_audit_allowed(self):
        """Worker viewing audit history of own record is allowed (HTTP 200)."""
        res = self.client.get(
            "/api/records/rec_alpha_worker1/audit",
            headers={"Authorization": f"Bearer {self.token_worker_1}"}
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn("audit_log", res.get_json())

    def test_worker_view_other_worker_audit_forbidden(self):
        """Worker viewing audit history of another worker's record receives HTTP 403."""
        res = self.client.get(
            "/api/records/rec_alpha_worker2/audit",
            headers={"Authorization": f"Bearer {self.token_worker_1}"}
        )
        self.assertEqual(res.status_code, 403)

    def test_admin_view_audit_in_own_community_allowed(self):
        """Admin viewing audit history in own community is allowed (HTTP 200)."""
        res = self.client.get(
            "/api/records/rec_alpha_worker2/audit",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"}
        )
        self.assertEqual(res.status_code, 200)

    def test_admin_view_audit_other_community_forbidden(self):
        """Admin viewing audit history in another community receives HTTP 403."""
        res = self.client.get(
            "/api/records/rec_beta_worker/audit",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"}
        )
        self.assertEqual(res.status_code, 403)

    # -------------------------------------------------------------------------
    # 4. Record Editing Tests
    # -------------------------------------------------------------------------
    def test_worker_edit_identity_fields_own_record_allowed(self):
        """Worker editing permitted identity fields on own record is allowed (HTTP 200)."""
        res = self.client.put(
            "/api/records/rec_alpha_worker1",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"person_name": "Johnathan Doe", "phone": "9876543210", "gender": "male"}
        )
        self.assertEqual(res.status_code, 200)

    def test_worker_edit_clinical_fields_forbidden(self):
        """Worker attempting to modify clinical fields receives HTTP 403 CLINICAL_FIELDS_FORBIDDEN."""
        res = self.client.put(
            "/api/records/rec_alpha_worker1",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"blood_pressure": "120/80", "pulse": 72}
        )
        self.assertEqual(res.status_code, 403)
        data = res.get_json()
        self.assertEqual(data.get("code"), "CLINICAL_FIELDS_FORBIDDEN")

    def test_worker_edit_other_worker_record_forbidden(self):
        """Worker editing another worker's record receives HTTP 403."""
        res = self.client.put(
            "/api/records/rec_alpha_worker2",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"person_name": "Unauthorized Edit"}
        )
        self.assertEqual(res.status_code, 403)

    def test_admin_edit_in_own_community_allowed(self):
        """Admin can edit both identity and clinical fields within own community."""
        res = self.client.put(
            "/api/records/rec_alpha_worker2",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={"person_name": "Jane Admin Modified", "blood_pressure": "118/78"}
        )
        self.assertEqual(res.status_code, 200)

    # -------------------------------------------------------------------------
    # 5. Role Validation & Signup / Invitation Tests
    # -------------------------------------------------------------------------
    def test_signup_role_defaults_and_validation(self):
        """Signup validates approved roles ('community_admin', 'worker') and rejects unsupported roles."""
        import backend.app as _app_mod
        def _fake_signup(email="", **kwargs):
            return {"success": True, "user": {"id": f"supa-{email}"}}

        with patch.object(_app_mod.SupabaseService, "is_configured", return_value=True), \
             patch.object(_app_mod.SupabaseService, "auth_sign_up", side_effect=_fake_signup), \
             patch.object(_app_mod.SupabaseService, "sync_user_profile", return_value={"success": True}):
            # 1. Signup with valid role 'worker'
            res_w = self.client.post("/api/auth/signup", json={
                "email": "new_worker@test.org",
                "password": "Password123!",
                "full_name": "New Worker",
                "role": "worker"
            })
            self.assertEqual(res_w.status_code, 201)
            self.assertEqual(res_w.get_json()["user"]["role"], "worker")

            # 2. Signup with valid role 'community_admin'
            res_a = self.client.post("/api/auth/signup", json={
                "email": "new_admin@test.org",
                "password": "Password123!",
                "full_name": "New Admin",
                "role": "community_admin"
            })
            self.assertEqual(res_a.status_code, 201)
            self.assertEqual(res_a.get_json()["user"]["role"], "community_admin")

            # 3. Signup with unsupported legacy role 'doctor' is rejected
            res_d = self.client.post("/api/auth/signup", json={
                "email": "doctor@test.org",
                "password": "Password123!",
                "full_name": "Dr. Legacy",
                "role": "doctor"
            })
            self.assertEqual(res_d.status_code, 400)
            self.assertEqual(res_d.get_json()["code"], "INVALID_ROLE")

    def test_invitation_role_and_authority(self):
        """Invitations enforce community_admin authority and two-role model."""
        # 1. Admin creates worker invitation -> allowed
        res1 = self.client.post(
            "/api/community/invites",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={"community_id": "comm_alpha", "role": "worker"}
        )
        self.assertEqual(res1.status_code, 201)

        # 2. Worker attempts to create invitation -> forbidden (HTTP 403)
        res2 = self.client.post(
            "/api/community/invites",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"community_id": "comm_alpha", "role": "worker"}
        )
        self.assertEqual(res2.status_code, 403)

        # 3. Admin attempts to create invite with invalid role -> rejected (HTTP 400)
        res3 = self.client.post(
            "/api/community/invites",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"},
            json={"community_id": "comm_alpha", "role": "superuser"}
        )
        self.assertEqual(res3.status_code, 400)

    # -------------------------------------------------------------------------
    # 6. Export Isolation & Audit Logging Tests
    # -------------------------------------------------------------------------
    def test_export_requires_community_admin(self):
        """Worker role is rejected with HTTP 403 on all 4 export routes."""
        headers = {"Authorization": f"Bearer {self.token_worker_1}"}
        self.assertEqual(self.client.get("/api/export", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/export/adult/excel", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/export/paediatric/excel", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/camps/camp_alpha_1/export", headers=headers).status_code, 403)

    def test_export_cross_community_camp_forbidden(self):
        """Admin attempting to export a camp from another community receives HTTP 403."""
        headers = {"Authorization": f"Bearer {self.token_admin_alpha}"}
        # camp_beta_1 belongs to comm_beta
        res1 = self.client.get("/api/export?camp_id=camp_beta_1", headers=headers)
        self.assertEqual(res1.status_code, 403)
        res2 = self.client.get("/api/export/adult/excel?camp_id=camp_beta_1", headers=headers)
        self.assertEqual(res2.status_code, 403)
        res3 = self.client.get("/api/export/paediatric/excel?camp_id=camp_beta_1", headers=headers)
        self.assertEqual(res3.status_code, 403)
        res4 = self.client.get("/api/camps/camp_beta_1/export", headers=headers)
        self.assertEqual(res4.status_code, 403)

    def test_export_cross_community_record_ids_forbidden(self):
        """Admin passing record IDs belonging to another community is rejected with HTTP 403."""
        headers = {"Authorization": f"Bearer {self.token_admin_alpha}"}
        # rec_beta_worker belongs to comm_beta
        res = self.client.get("/api/export?record_ids=rec_beta_worker", headers=headers)
        self.assertEqual(res.status_code, 403)

    def test_export_audit_failure_prevents_file_delivery(self):
        """If export audit insertion fails (e.g. missing table), export fails closed with HTTP 500 and file is not sent."""
        headers = {"Authorization": f"Bearer {self.token_admin_alpha}"}
        # Without export_audit_log table, database.log_export_audit returns (False, err)
        with patch.object(database, "log_export_audit", return_value=(False, "no such table: export_audit_log")):
            res = self.client.get("/api/export", headers=headers)
            self.assertEqual(res.status_code, 500)
            data = res.get_json()
            self.assertEqual(data.get("code"), "EXPORT_AUDIT_LOG_FAILED")

    def test_export_audit_success_delivers_file(self):
        """When export audit logging succeeds, export file is delivered successfully (HTTP 200)."""
        headers = {"Authorization": f"Bearer {self.token_admin_alpha}"}
        with patch.object(database, "log_export_audit", return_value=(True, None)):
            res = self.client.get("/api/export", headers=headers)
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.headers.get("Content-Disposition", "").startswith("attachment;"))

    # -------------------------------------------------------------------------
    # 7. Staging Launcher Tests
    # -------------------------------------------------------------------------
    def test_staging_launcher_configuration(self):
        """Staging launchers exist, explicitly set APP_ENV=staging, and do not touch local dev."""
        # 1. start_staging.bat
        bat_path = os.path.join(REPO_ROOT, "start_staging.bat")
        self.assertTrue(os.path.exists(bat_path), "start_staging.bat must exist")
        with open(bat_path, "r", encoding="utf-8") as f:
            bat_content = f.read()
        self.assertIn("set APP_ENV=staging", bat_content)

        # 2. start_staging.sh
        sh_path = os.path.join(REPO_ROOT, "start_staging.sh")
        self.assertTrue(os.path.exists(sh_path), "start_staging.sh must exist")
        with open(sh_path, "r", encoding="utf-8") as f:
            sh_content = f.read()
        self.assertIn("export APP_ENV=staging", sh_content)

        # 3. start_local.bat preserved
        local_bat = os.path.join(REPO_ROOT, "start_local.bat")
        self.assertTrue(os.path.exists(local_bat))
        with open(local_bat, "r", encoding="utf-8") as f:
            local_content = f.read()
        self.assertIn("set APP_ENV=development", local_content)

    # -------------------------------------------------------------------------
    # 8. Record Ownership, Visibility, Deletion, and Spoofing Tests
    # -------------------------------------------------------------------------
    def test_scanned_by_spoofing_overwritten_by_backend(self):
        """Authenticated worker submitting client-supplied scanned_by is overwritten by g.user_id."""
        res = self.client.post(
            "/api/records",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={
                "camp_id": "camp_alpha_1",
                "community_id": "comm_alpha",
                "person_name": "Spoof Test Patient",
                "scanned_by": "spoofed_admin_id"
            }
        )
        self.assertIn(res.status_code, (200, 201))
        created_rec = res.get_json() or {}
        rec_id = created_rec.get("id")
        self.assertIsNotNone(rec_id)

        # Verify in database that scanned_by was overwritten with authenticated identity
        fetched = database.get_record_by_id(rec_id, self.db_path)
        self.assertEqual(fetched.get("scanned_by"), "usr_worker_1")

        # Verify editing record cannot reassign scanned_by
        put_res = self.client.put(
            f"/api/records/{rec_id}",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"person_name": "Spoof Edit Patient", "scanned_by": "another_user_id"}
        )
        self.assertEqual(put_res.status_code, 200)
        fetched_after = database.get_record_by_id(rec_id, self.db_path)
        self.assertEqual(fetched_after.get("scanned_by"), "usr_worker_1")

    def test_worker_cannot_list_another_worker_records(self):
        """Worker listing records only sees records where scanned_by == g.user_id."""
        res = self.client.get(
            "/api/records?community_id=comm_alpha",
            headers={"Authorization": f"Bearer {self.token_worker_1}"}
        )
        self.assertEqual(res.status_code, 200)
        raw = res.get_json()
        records = raw if isinstance(raw, list) else (raw.get("records") or [])
        for r in records:
            self.assertEqual(r.get("scanned_by"), "usr_worker_1")
        # Ensure rec_alpha_worker2 is not present
        ids = [r.get("id") for r in records]
        self.assertNotIn("rec_alpha_worker2", ids)

    def test_worker_cannot_get_another_worker_record(self):
        """Worker inspecting another worker's record receives HTTP 403."""
        res = self.client.get(
            "/api/records/rec_alpha_worker2",
            headers={"Authorization": f"Bearer {self.token_worker_1}"}
        )
        self.assertEqual(res.status_code, 403)

    def test_admin_list_and_get_records_own_community(self):
        """Admin can list and view all records in their own community across all camps."""
        res = self.client.get(
            "/api/records?community_id=comm_alpha",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"}
        )
        self.assertEqual(res.status_code, 200)
        raw = res.get_json()
        records = raw if isinstance(raw, list) else (raw.get("records") or [])
        ids = [r.get("id") for r in records]
        self.assertIn("rec_alpha_worker1", ids)
        self.assertIn("rec_alpha_worker2", ids)

        # Can also GET individual records across camps
        self.assertEqual(self.client.get("/api/records/rec_alpha_worker1", headers={"Authorization": f"Bearer {self.token_admin_alpha}"}).status_code, 200)
        self.assertEqual(self.client.get("/api/records/rec_alpha_worker2", headers={"Authorization": f"Bearer {self.token_admin_alpha}"}).status_code, 200)

    def test_admin_cannot_get_record_other_community(self):
        """Admin attempting to GET record from another community receives HTTP 403."""
        res = self.client.get(
            "/api/records/rec_beta_worker",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"}
        )
        self.assertEqual(res.status_code, 403)

    def test_worker_delete_own_record_success(self):
        """Worker can delete their own scanned record."""
        # Seed record for worker 1 to delete
        now = datetime.now(timezone.utc).isoformat()
        with database.get_db_connection(self.db_path) as conn:
            conn.cursor().execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, scanned_by, person_name, status, created_at, updated_at)
                VALUES ('rec_worker1_del', 'camp_alpha_1', 'comm_alpha', 'usr_worker_1', 'To Delete', 'needs_review', ?, ?);
            """, (now, now))
            conn.commit()

        res = self.client.delete(
            "/api/records/rec_worker1_del",
            headers={"Authorization": f"Bearer {self.token_worker_1}"}
        )
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(database.get_record_by_id("rec_worker1_del", self.db_path))

    def test_worker_cannot_delete_another_worker_record(self):
        """Worker attempting to delete another worker's record receives HTTP 403."""
        res = self.client.delete(
            "/api/records/rec_alpha_worker2",
            headers={"Authorization": f"Bearer {self.token_worker_1}"}
        )
        self.assertEqual(res.status_code, 403)
        self.assertIsNotNone(database.get_record_by_id("rec_alpha_worker2", self.db_path))

    def test_admin_delete_record_own_community(self):
        """Community Admin can delete records in their own community."""
        now = datetime.now(timezone.utc).isoformat()
        with database.get_db_connection(self.db_path) as conn:
            conn.cursor().execute("""
                INSERT OR REPLACE INTO records (id, camp_id, community_id, scanned_by, person_name, status, created_at, updated_at)
                VALUES ('rec_admin_del', 'camp_alpha_2', 'comm_alpha', 'usr_worker_2', 'Admin Delete Test', 'needs_review', ?, ?);
            """, (now, now))
            conn.commit()

        res = self.client.delete(
            "/api/records/rec_admin_del",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"}
        )
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(database.get_record_by_id("rec_admin_del", self.db_path))

    def test_admin_cannot_delete_record_other_community(self):
        """Community Admin cannot delete records from another community (HTTP 403)."""
        res = self.client.delete(
            "/api/records/rec_beta_worker",
            headers={"Authorization": f"Bearer {self.token_admin_alpha}"}
        )
        self.assertEqual(res.status_code, 403)
        self.assertIsNotNone(database.get_record_by_id("rec_beta_worker", self.db_path))

    def test_unsupported_role_fails_closed_on_records(self):
        """Tokens with unsupported legacy roles fail closed (HTTP 403)."""
        headers_doc = {"Authorization": f"Bearer {self.token_legacy_doctor}"}
        headers_fw = {"Authorization": f"Bearer {self.token_legacy_fw}"}

        # GET records
        self.assertEqual(self.client.get("/api/records", headers=headers_doc).status_code, 403)
        self.assertEqual(self.client.get("/api/records", headers=headers_fw).status_code, 403)

        # GET record by ID
        self.assertEqual(self.client.get("/api/records/rec_alpha_worker1", headers=headers_doc).status_code, 403)
        self.assertEqual(self.client.get("/api/records/rec_alpha_worker1", headers=headers_fw).status_code, 403)

        # DELETE record
        self.assertEqual(self.client.delete("/api/records/rec_alpha_worker1", headers=headers_doc).status_code, 403)
        self.assertEqual(self.client.delete("/api/records/rec_alpha_worker1", headers=headers_fw).status_code, 403)

        # PUT record
        self.assertEqual(self.client.put("/api/records/rec_alpha_worker1", headers=headers_doc, json={"person_name": "X"}).status_code, 403)
        self.assertEqual(self.client.put("/api/records/rec_alpha_worker1", headers=headers_fw, json={"person_name": "X"}).status_code, 403)

    def test_community_create_worker_forbidden(self):
        """Worker cannot create a community (HTTP 403 COMMUNITY_ADMIN_REQUIRED)."""
        res = self.client.post(
            "/api/community/create",
            headers={"Authorization": f"Bearer {self.token_worker_1}"},
            json={"name": "Worker Comm"}
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "COMMUNITY_ADMIN_REQUIRED")

    def test_export_audit_row_count_matches_form_type_filtering(self):
        """Export audit row count matches the exact filtered dataset for adult vs paediatric."""
        headers = {"Authorization": f"Bearer {self.token_admin_alpha}"}

        # Test Adult Excel export on camp_alpha_1 (has 1 adult, 1 paediatric)
        with patch.object(database, "log_export_audit", return_value=(True, None)) as mock_audit:
            res_adult = self.client.get("/api/export/adult/excel?camp_id=camp_alpha_1", headers=headers)
            self.assertEqual(res_adult.status_code, 200)
            mock_audit.assert_called_once()
            _, kwargs = mock_audit.call_args
            self.assertEqual(kwargs.get("row_count"), 1)
            self.assertEqual(kwargs.get("export_type"), "adult_excel")

        # Test Paediatric Excel export on camp_alpha_1 (has 1 adult, 1 paediatric)
        with patch.object(database, "log_export_audit", return_value=(True, None)) as mock_audit:
            res_paed = self.client.get("/api/export/paediatric/excel?camp_id=camp_alpha_1", headers=headers)
            self.assertEqual(res_paed.status_code, 200)
            mock_audit.assert_called_once()
            _, kwargs = mock_audit.call_args
            self.assertEqual(kwargs.get("row_count"), 1)
            self.assertEqual(kwargs.get("export_type"), "paediatric_excel")


if __name__ == "__main__":
    unittest.main()
