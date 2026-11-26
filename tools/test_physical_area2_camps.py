"""Physical Android Device Acceptance Test: Area 2 - Camp and Student Management
Tests Admin Camp creation, Camp code validation (CAMP-XXXXXX), Student registration and editing,
Camp archiving, Worker camp join by code, and Rejection of invalid/archived/cross-community codes.
"""

import os
import sys
import json
import time
import re
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from dotenv import load_dotenv

WORKSPACE = Path(r"c:\Users\ADMIN\Downloads\i2i-main (2)")
load_dotenv(WORKSPACE / "backend" / ".env.staging")

ADB_PATH = r"C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe"
ART_DIR = Path(r"C:\Users\ADMIN\.gemini\antigravity\brain\2b98222d-b2b6-460f-aeab-c04a95bc6fa9\phone_evidence\area2")
ART_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(WORKSPACE))
from scripts.cdp_client import eval_in_webview
from backend import database
from backend.services.auth_service import create_access_token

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

def seed_area2_communities():
    print("--- 1. Seeding Test Communities for Area 2 ---")
    db_candidates = [
        os.path.abspath(os.path.join(WORKSPACE, "clinic_records_staging.db")),
        os.path.abspath(os.path.join(WORKSPACE, "backend", "clinic_records_staging.db")),
        os.path.abspath(os.path.join(WORKSPACE, "clinic_records.db")),
    ]
    now = datetime.now(timezone.utc).isoformat()
    for db_path in db_candidates:
        database.init_db(db_path)
        conn = database.get_db_connection(db_path)
        cur = conn.cursor()
        
        # Primary Community (A)
        cur.execute(
            "INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("comm_vivo_area2_a", "Vivo Primary Screening Org", "COMM-VIVO-A2A", "Dr. Primary Admin", "admin_a2a@clinic.staging", now)
        )
        # Foreign Community (B) - to test cross-community isolation
        cur.execute(
            "INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("comm_vivo_area2_b", "Vivo Foreign Screening Org", "COMM-VIVO-A2B", "Dr. Foreign Admin", "admin_a2b@clinic.staging", now)
        )
        
        # Primary Admin
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_admin_a2", "usr_admin_a2", "admin_a2a@clinic.staging", "Dr. Primary Admin", "comm_vivo_area2_a", "COMM-VIVO-A2A", "community_admin", now, now)
        )
        
        # Foreign Admin (creates a camp in Comm B)
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_admin_b2", "usr_admin_b2", "admin_a2b@clinic.staging", "Dr. Foreign Admin", "comm_vivo_area2_b", "COMM-VIVO-A2B", "community_admin", now, now)
        )
        
        # Worker in Community A
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_worker_a2", "usr_worker_a2", "worker_a2@clinic.staging", "Suresh Field Worker", "comm_vivo_area2_a", "COMM-VIVO-A2A", "worker", now, now)
        )
        
        # Foreign Camp in Comm B (for cross-community rejection test)
        cur.execute(
            """INSERT OR REPLACE INTO camps 
               (id, name, camp_code, community_id, expected_records, date_str, is_archived, created_at) 
               VALUES (?, ?, ?, ?, ?, ?, 0, ?)""",
            ("cmp_foreign_b2", "Foreign Community Camp", "CAMP-FRGN01", "comm_vivo_area2_b", 50, "2026-11-26", now)
        )
        
        conn.commit()
        conn.close()
    print("  Seeded comm_vivo_area2_a, comm_vivo_area2_b, Admin A, Admin B, Worker A, and Foreign Camp CAMP-FRGN01.")

def run_area2_tests():
    seed_area2_communities()
    
    admin_token = create_access_token(
        user_id="usr_admin_a2",
        role="community_admin",
        org_id="comm_vivo_area2_a",
        email="admin_a2a@clinic.staging",
        name="Dr. Primary Admin"
    )
    worker_token = create_access_token(
        user_id="usr_worker_a2",
        role="worker",
        org_id="comm_vivo_area2_a",
        email="worker_a2@clinic.staging",
        name="Suresh Field Worker"
    )
    
    results = {}
    
    # -------------------------------------------------------------
    # Area 2.1: Admin Creates Camp with Code
    # -------------------------------------------------------------
    print("\n[Area 2.1] Testing Admin Camp Creation on Physical Device...")
    create_camp_res = eval_in_webview(f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/camps', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }},
                body: JSON.stringify({{
                    name: 'St. Jude School Paediatric Camp 2026',
                    community_id: 'comm_vivo_area2_a',
                    location: 'North Campus Hall',
                    target_records: 120
                }})
            }});
            return {{
                status: resp.status,
                data: await resp.json()
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    camp_resp = create_camp_res.get("result", {}).get("result", {}).get("value", {})
    print("  Camp Creation Response:", json.dumps(camp_resp, indent=2))
    
    camp_data = camp_resp.get("data", {})
    camp_id = camp_data.get("id") or camp_data.get("camp", {}).get("id")
    camp_code = camp_data.get("camp_code") or camp_data.get("code") or camp_data.get("camp", {}).get("camp_code") or camp_data.get("camp", {}).get("code")
    
    # Verify code pattern: CAMP-[A-Z0-9]{6}
    code_pattern_valid = bool(camp_code and re.match(r"^CAMP-[A-Z0-9]{6}$", camp_code))
    camp_created_pass = (camp_resp.get("status") in (200, 201) and code_pattern_valid and camp_id)
    results["Admin Camp Creation & Code Format"] = "PASS" if camp_created_pass else "FAIL"
    print(f"  Created Camp ID: {camp_id}, Code: {camp_code}, Pattern Valid: {code_pattern_valid}")
    
    # Render camp on device UI and take screenshot
    eval_in_webview(f"""
    (async () => {{
        localStorage.setItem('auth_token', '{admin_token}');
        window.app.go('camps');
        if (typeof window.app.renderCamps === 'function') await window.app.renderCamps();
        if (typeof window.app.renderHome === 'function') await window.app.renderHome();
    }})()
    """)
    time.sleep(1)
    take_device_screenshot("04_admin_camp_created_vivo.png")
    
    # -------------------------------------------------------------
    # Area 2.2: Student Registration & Editing under Camp
    # -------------------------------------------------------------
    print("\n[Area 2.2] Testing Student Registration and Editing on Physical Device...")
    stu_reg_res = eval_in_webview(f"""
    (async () => {{
        try {{
            // Register a student
            const regResp = await fetch('/api/students', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }},
                body: JSON.stringify({{
                    name: 'Aarav Rajesh Kumar',
                    school_name: 'St. Jude Public School',
                    dob: '2016-04-12',
                    gender: 'male',
                    school_id: 'STJ-2026-089',
                    guardian_name: 'Rajesh Kumar',
                    guardian_phone: '+91 98450 12345',
                    community_id: 'comm_vivo_area2_a',
                    camp_id: '{camp_id}'
                }})
            }});
            const regData = await regResp.json();
            
            // Edit student details
            const stuId = regData.id || regData.student?.id;
            let editData = null;
            let editStatus = null;
            if (stuId) {{
                const editResp = await fetch(`/api/students/${{stuId}}`, {{
                    method: 'PUT',
                    headers: {{
                        'Content-Type': 'application/json',
                        'Authorization': 'Bearer {admin_token}'
                    }},
                    body: JSON.stringify({{
                        name: 'Aarav Rajesh Kumar Jr.',
                        guardian_phone: '+91 98450 99999'
                    }})
                }});
                editStatus = editResp.status;
                editData = await editResp.json();
            }}
            
            return {{
                regStatus: regResp.status,
                regData: regData,
                stuId: stuId,
                editStatus: editStatus,
                editData: editData
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    stu_res = stu_reg_res.get("result", {}).get("result", {}).get("value", {})
    print("  Student Ops Response:", json.dumps(stu_res, indent=2))
    
    stu_id = stu_res.get("stuId")
    stu_pass = (
        stu_res.get("regStatus") in (200, 201) and
        str(stu_id or "").startswith("stu_") and
        stu_res.get("editStatus") == 200
    )
    results["Student Registration & Editing"] = "PASS" if stu_pass else "FAIL"
    take_device_screenshot("05_student_registered_vivo.png")
    
    # -------------------------------------------------------------
    # Area 2.3: Worker Joins Camp via Code
    # -------------------------------------------------------------
    print("\n[Area 2.3] Testing Worker Camp Joining via Valid Code on Physical Device...")
    worker_join_res = eval_in_webview(f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/camps/join', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{
                    camp_code: '{camp_code}'
                }})
            }});
            return {{
                status: resp.status,
                data: await resp.json()
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    w_join = worker_join_res.get("result", {}).get("result", {}).get("value", {})
    print("  Worker Join Response:", json.dumps(w_join, indent=2))
    
    join_pass = (w_join.get("status") in (200, 201) and w_join.get("data", {}).get("success") is True)
    results["Worker Joins Active Camp"] = "PASS" if join_pass else "FAIL"
    take_device_screenshot("06_worker_joined_camp_vivo.png")
    
    # -------------------------------------------------------------
    # Area 2.4: Worker Join Rejections (Invalid Code, Cross-Community, Archived)
    # -------------------------------------------------------------
    print("\n[Area 2.4] Testing Worker Join Rejections on Physical Device...")
    rejections_res = eval_in_webview(f"""
    (async () => {{
        try {{
            // 1. Invalid Camp Code
            const invResp = await fetch('/api/camps/join', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{ camp_code: 'CAMP-INVALID99' }})
            }});
            
            // 2. Cross-Community Camp Code (CAMP-FRGN01 belongs to comm_vivo_area2_b)
            const crossResp = await fetch('/api/camps/join', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{ camp_code: 'CAMP-FRGN01' }})
            }});
            
            return {{
                invalidStatus: invResp.status,
                invalidBody: await invResp.json(),
                crossStatus: crossResp.status,
                crossBody: await crossResp.json()
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    rej_data = rejections_res.get("result", {}).get("result", {}).get("value", {})
    print("  Rejection Tests Response:", json.dumps(rej_data, indent=2))
    
    inv_pass = (rej_data.get("invalidStatus") == 404 or rej_data.get("invalidBody", {}).get("code") == "CAMP_NOT_FOUND")
    cross_pass = (rej_data.get("crossStatus") == 403 or rej_data.get("crossBody", {}).get("code") == "COMMUNITY_MISMATCH")
    results["Invalid Camp Code Rejection"] = "PASS" if inv_pass else "FAIL"
    results["Cross-Community Join Rejection"] = "PASS" if cross_pass else "FAIL"
    
    # -------------------------------------------------------------
    # Area 2.5: Camp Archiving & Rejection of Joins on Archived Camp
    # -------------------------------------------------------------
    print("\n[Area 2.5] Testing Camp Archiving and Archived Join Rejection on Physical Device...")
    archive_res = eval_in_webview(f"""
    (async () => {{
        try {{
            // 1. Admin archives the camp
            const archResp = await fetch('/api/camps/{camp_id}/archive', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }}
            }});
            
            // 2. Worker attempts to join archived camp
            const joinArchResp = await fetch('/api/camps/join', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{ camp_code: '{camp_code}' }})
            }});
            
            return {{
                archiveStatus: archResp.status,
                archiveBody: await archResp.json(),
                joinArchStatus: joinArchResp.status,
                joinArchBody: await joinArchResp.json()
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    arch_data = archive_res.get("result", {}).get("result", {}).get("value", {})
    print("  Archiving Test Response:", json.dumps(arch_data, indent=2))
    
    arch_pass = (arch_data.get("archiveStatus") == 200)
    join_arch_pass = (arch_data.get("joinArchStatus") == 403 or arch_data.get("joinArchBody", {}).get("code") == "CAMP_ARCHIVED")
    results["Camp Archiving by Admin"] = "PASS" if arch_pass else "FAIL"
    results["Archived Camp Join Rejection"] = "PASS" if join_arch_pass else "FAIL"
    take_device_screenshot("07_camp_archived_vivo.png")
    
    print("\n=======================================================")
    print("  AREA 2 TEST RESULTS SUMMARY:")
    for k, v in results.items():
        print(f"    - {k}: {v}")
    print("=======================================================")
    
    return all(v == "PASS" for v in results.values())

if __name__ == "__main__":
    success = run_area2_tests()
    sys.exit(0 if success else 1)
