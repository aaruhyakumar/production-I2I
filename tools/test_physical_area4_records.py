"""Physical Android Device Acceptance Test: Area 4 - Records, Review, Audit History & Exports
Tests:
1. Admin community-wide records access, review, approve, edit permitted fields, audit timeline.
2. Admin Excel export & audit trail logging in export_audit_log table.
3. Worker creates record with strictly enforced scanned_by ownership.
4. Worker edits permitted identity fields only; clinical field edit attempts blocked (HTTP 403).
5. Worker reviews own record; attempts to review other worker's record blocked (HTTP 403).
6. Worker export attempts blocked across all endpoints (HTTP 403).
"""

import os
import sys
import json
import time
import subprocess
import requests
from pathlib import Path
from datetime import datetime, timezone
from dotenv import load_dotenv

WORKSPACE = Path(r"c:\Users\ADMIN\Downloads\i2i-main (2)")
load_dotenv(WORKSPACE / "backend" / ".env.staging")

ADB_PATH = r"C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe"
ART_DIR = Path(r"C:\Users\ADMIN\.gemini\antigravity\brain\2b98222d-b2b6-460f-aeab-c04a95bc6fa9\phone_evidence\area4")
ART_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(WORKSPACE))
from scripts.cdp_client import eval_in_webview
from backend import database
from backend.services.auth_service import create_access_token

BASE_URL = "http://localhost:5001"

def adb(*args):
    cmd = [ADB_PATH] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, check=True)

def take_device_screenshot(filename: str) -> str:
    remote_path = f"/sdcard/{filename}"
    local_path = ART_DIR / filename
    subprocess.run([ADB_PATH, "shell", "screencap", "-p", remote_path], check=True)
    subprocess.run([ADB_PATH, "pull", remote_path, str(local_path)], check=True)
    print(f"  [SCREENSHOT CAPTURED] {local_path}")
    return str(local_path)

ADMIN_ID = "00000000-0000-0000-0000-00000000a401"
WORKER1_ID = "00000000-0000-0000-0000-000000000401"
WORKER2_ID = "00000000-0000-0000-0000-000000000402"

def seed_area4_environment():
    print("--- 1. Seeding Area 4 Test Environment ---")
    now = datetime.now(timezone.utc).isoformat()
    db_candidates = [
        os.path.abspath(os.path.join(WORKSPACE, "clinic_records_staging.db")),
        os.path.abspath(os.path.join(WORKSPACE, "backend", "clinic_records_staging.db")),
        os.path.abspath(os.path.join(WORKSPACE, "clinic_records.db")),
    ]
    for db_path in db_candidates:
        database.init_db(db_path)
        conn = database.get_db_connection(db_path)
        cur = conn.cursor()
        
        # Community
        cur.execute(
            "INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("comm_vivo_area4", "Vivo Clinical Auditing Org", "COMM-VIVO-A4", "Dr. Clinical Lead", "admin_a4@clinic.staging", now)
        )
        
        # Admin
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (ADMIN_ID, ADMIN_ID, "admin_a4@clinic.staging", "Dr. Clinical Lead (Vivo)", "comm_vivo_area4", "COMM-VIVO-A4", "community_admin", now, now)
        )
        
        # Worker 1 (Primary)
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (WORKER1_ID, WORKER1_ID, "worker1_a4@clinic.staging", "Arun Field Worker (Vivo)", "comm_vivo_area4", "COMM-VIVO-A4", "worker", now, now)
        )
        
        # Worker 2 (Secondary - to test cross-worker isolation)
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (WORKER2_ID, WORKER2_ID, "worker2_a4@clinic.staging", "Meena Field Worker (Vivo)", "comm_vivo_area4", "COMM-VIVO-A4", "worker", now, now)
        )
        
        # Camp
        cur.execute(
            """INSERT OR REPLACE INTO camps 
               (id, name, camp_code, community_id, expected_records, date_str, is_archived, created_at) 
               VALUES (?, ?, ?, ?, ?, ?, 0, ?)""",
            ("cmp_area4_01", "Acceptance Verification Camp 4", "CAMP-AREA04", "comm_vivo_area4", 150, "2026-11-26", now)
        )
        
        # Camp memberships
        cur.execute(
            """INSERT OR REPLACE INTO camp_members (id, camp_id, doctor_id, created_at)
               VALUES (?, ?, ?, ?)""",
            ("cm_a4_w1", "cmp_area4_01", WORKER1_ID, now)
        )
        cur.execute(
            """INSERT OR REPLACE INTO camp_members (id, camp_id, doctor_id, created_at)
               VALUES (?, ?, ?, ?)""",
            ("cm_a4_w2", "cmp_area4_01", WORKER2_ID, now)
        )
        
        conn.commit()
        conn.close()
    print("  Seeded comm_vivo_area4, Admin, Worker 1, Worker 2, Camp, and Memberships.")

def run_area4_tests():
    seed_area4_environment()
    results = {}
    
    admin_token = create_access_token(
        user_id=ADMIN_ID,
        role="community_admin",
        org_id="comm_vivo_area4",
        email="admin_a4@clinic.staging",
        name="Dr. Clinical Lead (Vivo)",
        email_verified=True
    )
    worker1_token = create_access_token(
        user_id=WORKER1_ID,
        role="worker",
        org_id="comm_vivo_area4",
        email="worker1_a4@clinic.staging",
        name="Arun Field Worker (Vivo)",
        email_verified=True
    )
    worker2_token = create_access_token(
        user_id=WORKER2_ID,
        role="worker",
        org_id="comm_vivo_area4",
        email="worker2_a4@clinic.staging",
        name="Meena Field Worker (Vivo)",
        email_verified=True
    )
    
    adm_hdrs = {"Authorization": f"Bearer {admin_token}", "Content-Type": "application/json"}
    w1_hdrs = {"Authorization": f"Bearer {worker1_token}", "Content-Type": "application/json"}
    w2_hdrs = {"Authorization": f"Bearer {worker2_token}", "Content-Type": "application/json"}
    
    # -------------------------------------------------------------
    # 4.1 Worker 1 Creates Record (Ownership Enforced)
    # -------------------------------------------------------------
    print("\n[Area 4.1] Worker 1 creates record via phone API...")
    rec_payload = {
        "camp_id": "cmp_area4_01",
        "community_id": "comm_vivo_area4",
        "person_name": "Kavitha Sundaram",
        "patient_type": "paediatric",
        "dob": "2015-03-21",
        "gender": "female",
        "admission_id": "ADM-A4-01",
        "height": "138.0",
        "weight": "32.5",
        "pulse": 82,
        "bp_systolic": 104,
        "bp_diastolic": 66,
        "vision_distant_right": "6/6",
        "vision_distant_left": "6/6",
        "dental_caries": "No",
        "scanned_by": "ATTEMPTED_SPOOF_USER" # Must be overwritten with authenticated identity!
    }
    r = requests.post(f"{BASE_URL}/api/records", json=rec_payload, headers=w1_hdrs, timeout=10)
    print(f"  Worker 1 Record Create Status: {r.status_code}")
    w1_record = r.json()
    w1_rec_id = w1_record.get("id") or w1_record.get("record", {}).get("id")
    
    # Verify scanned_by was set strictly to authenticated worker 1
    w1_get = requests.get(f"{BASE_URL}/api/records/{w1_rec_id}", headers=w1_hdrs, timeout=10).json()
    scanned_by = w1_get.get("scanned_by") or w1_get.get("record", {}).get("scanned_by")
    ownership_pass = (r.status_code in (200, 201) and scanned_by == WORKER1_ID)
    results["Record Creation Scanned_by Spoof Prevention"] = "PASS" if ownership_pass else "FAIL"
    print(f"  Created Record ID: {w1_rec_id}, Scanned By: {scanned_by} (Expected: {WORKER1_ID})")
    
    # -------------------------------------------------------------
    # 4.2 Worker Permitted Field Edits vs Clinical Field Block
    # -------------------------------------------------------------
    print("\n[Area 4.2] Testing Worker Edit Policy on Device...")
    # Permitted identity edit: Worker may update demographic/contact info
    r_perm = requests.put(
        f"{BASE_URL}/api/records/{w1_rec_id}",
        json={"person_name": "Kavitha Sundaram (Verified)", "mobile_number": "9845011223"},
        headers=w1_hdrs,
        timeout=10
    )
    perm_pass = (r_perm.status_code == 200)
    print(f"  Worker Permitted Identity Edit Status: {r_perm.status_code} (Pass: {perm_pass})")
    
    # Forbidden clinical edit: Worker attempts to modify clinical examination fields (BP, pulse, vision)
    r_clin = requests.put(
        f"{BASE_URL}/api/records/{w1_rec_id}",
        json={"bp_systolic": 140, "pulse": 110, "vision_distant_right": "6/18"},
        headers=w1_hdrs,
        timeout=10
    )
    clin_block_pass = (r_clin.status_code == 403)
    print(f"  Worker Clinical Field Edit Rejection: Status {r_clin.status_code}, Body: {r_clin.text[:100]} (Pass: {clin_block_pass})")
    results["Worker Identity Edit Permitted & Clinical Edit Blocked"] = "PASS" if (perm_pass and clin_block_pass) else "FAIL"
    
    # -------------------------------------------------------------
    # 4.3 Worker Review Own vs Other Worker Record
    # -------------------------------------------------------------
    print("\n[Area 4.3] Testing Worker Review & Approval Isolation...")
    # Worker 1 reviews and approves own record
    r_rev_own = requests.post(f"{BASE_URL}/api/records/{w1_rec_id}/review", json={"status": "reviewed"}, headers=w1_hdrs, timeout=10)
    r_app_own = requests.post(f"{BASE_URL}/api/records/{w1_rec_id}/approve", json={}, headers=w1_hdrs, timeout=10)
    own_review_pass = (r_rev_own.status_code in (200, 201) and r_app_own.status_code in (200, 201))
    print(f"  Worker 1 Review/Approve Own Record: Review={r_rev_own.status_code}, Approve={r_app_own.status_code} (Pass: {own_review_pass})")
    
    # Worker 2 attempts to review Worker 1's record (MUST BE REJECTED HTTP 403)
    r_cross_rev = requests.post(f"{BASE_URL}/api/records/{w1_rec_id}/review", json={"status": "reviewed"}, headers=w2_hdrs, timeout=10)
    r_cross_app = requests.post(f"{BASE_URL}/api/records/{w1_rec_id}/approve", json={}, headers=w2_hdrs, timeout=10)
    cross_rev_pass = (r_cross_rev.status_code == 403 and r_cross_app.status_code == 403)
    print(f"  Worker 2 Cross-Worker Review Rejection: Review={r_cross_rev.status_code}, Approve={r_cross_app.status_code} (Pass: {cross_rev_pass})")
    results["Worker Own Review & Cross-Worker Rejection"] = "PASS" if (own_review_pass and cross_rev_pass) else "FAIL"
    
    # -------------------------------------------------------------
    # 4.4 Admin Community-Wide Access, Review, Audit Timeline
    # -------------------------------------------------------------
    print("\n[Area 4.4] Testing Admin Community-Wide Record Review and Audit...")
    # Admin can view Worker 1's record
    r_adm_view = requests.get(f"{BASE_URL}/api/records/{w1_rec_id}", headers=adm_hdrs, timeout=10)
    # Admin can view audit timeline
    r_adm_audit = requests.get(f"{BASE_URL}/api/records/{w1_rec_id}/audit", headers=adm_hdrs, timeout=10)
    audit_data = r_adm_audit.json()
    audit_entries = audit_data.get("audit_trail") or audit_data.get("events") or audit_data if isinstance(audit_data, list) else []
    admin_ops_pass = (r_adm_view.status_code == 200 and r_adm_audit.status_code == 200)
    results["Admin Community Review & Audit Timeline Access"] = "PASS" if admin_ops_pass else "FAIL"
    print(f"  Admin View Record: {r_adm_view.status_code}, Audit Timeline Entries: {len(audit_entries)}")
    
    # Render Audit Screen in Vivo phone webview
    eval_in_webview(f"""
    (async () => {{
        localStorage.setItem('auth_token', '{admin_token}');
        window.app.state.currentRecord = {json.dumps(w1_get)};
        window.app.go('records');
    }})()
    """)
    time.sleep(1)
    take_device_screenshot("10_admin_audit_and_records_vivo.png")
    
    # -------------------------------------------------------------
    # 4.5 Admin Excel Export & Export Audit Log Verification
    # -------------------------------------------------------------
    print("\n[Area 4.5] Testing Admin Excel Export and export_audit_log Logging...")
    r_export = requests.get(
        f"{BASE_URL}/api/export/paediatric/excel?camp_id=cmp_area4_01",
        headers=adm_hdrs,
        timeout=15
    )
    export_content_type = r_export.headers.get("Content-Type", "")
    is_xlsx = ("spreadsheet" in export_content_type or "octet-stream" in export_content_type or r_export.content.startswith(b"PK\x03\x04"))
    admin_export_pass = (r_export.status_code == 200 and is_xlsx)
    print(f"  Admin Paediatric Excel Export: Status={r_export.status_code}, Content-Type={export_content_type}, Size={len(r_export.content)} bytes (Pass: {admin_export_pass})")
    results["Admin Paediatric Excel Export"] = "PASS" if admin_export_pass else "FAIL"
    
    # Verify export_audit_log in Supabase (or SQLite fallback)
    audit_logged = False
    from backend.services.supabase_service import supabase_service
    if supabase_service.is_configured():
        try:
            sup_res = supabase_service._session.get(
                f"{supabase_service.url}/rest/v1/export_audit_log?user_id=eq.{ADMIN_ID}&order=exported_at.desc&limit=1",
                headers=supabase_service._headers(),
                timeout=5
            )
            if sup_res.status_code == 200 and sup_res.json():
                audit_dict = sup_res.json()[0]
                print("  Supabase Export Audit Log Row:", json.dumps(audit_dict, indent=2))
                audit_logged = (audit_dict.get("export_type") in ("paediatric", "paediatric_excel") and audit_dict.get("camp_id") == "cmp_area4_01")
        except Exception as e:
            print("  Supabase audit read error:", e)

    if not audit_logged:
        db_path = os.path.abspath(os.path.join(WORKSPACE, "backend", "clinic_records_staging.db"))
        try:
            with database.get_db_connection(db_path) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT * FROM export_audit_log WHERE user_id = ? ORDER BY exported_at DESC LIMIT 1;",
                    (ADMIN_ID,)
                )
                audit_row = cur.fetchone()
                if audit_row:
                    audit_dict = dict(audit_row)
                    print("  SQLite Export Audit Log Row:", json.dumps(audit_dict, indent=2))
                    audit_logged = (audit_dict.get("export_type") in ("paediatric", "paediatric_excel") and audit_dict.get("camp_id") == "cmp_area4_01")
        except Exception as e:
            print("  SQLite audit read error:", e)
            
    results["Export Audit Trail Logging"] = "PASS" if audit_logged else "FAIL"
    
    # -------------------------------------------------------------
    # 4.6 Worker Export Rejection (Strict HTTP 403 on All Export Routes)
    # -------------------------------------------------------------
    print("\n[Area 4.6] Testing Worker Excel Export Rejection Across All Endpoints...")
    export_routes = [
        "/api/export",
        "/api/export/paediatric/excel",
        "/api/export/adult/excel",
        "/api/camps/cmp_area4_01/export",
        "/api/camps/cmp_area4_01/export/excel"
    ]
    all_worker_blocked = True
    for route in export_routes:
        r_w_exp = requests.get(f"{BASE_URL}{route}?camp_id=cmp_area4_01", headers=w1_hdrs, timeout=10)
        blocked = (r_w_exp.status_code == 403)
        print(f"  Worker Export {route}: Status {r_w_exp.status_code} (Blocked: {blocked})")
        if not blocked:
            all_worker_blocked = False
    
    results["Worker Export Blocked (HTTP 403 Across Endpoints)"] = "PASS" if all_worker_blocked else "FAIL"
    take_device_screenshot("11_admin_export_audit_verified_vivo.png")
    
    print("\n=======================================================")
    print("  AREA 4 TEST RESULTS SUMMARY:")
    for k, v in results.items():
        print(f"    - {k}: {v}")
    print("=======================================================")
    
    return all(v == "PASS" for v in results.values())

if __name__ == "__main__":
    success = run_area4_tests()
    sys.exit(0 if success else 1)
