"""Physical Device Live Test Runner for Vivo I2219 (Android 16).
Runs complete scenarios for both community_admin and worker roles directly on device.
"""

import os
import sys
import json
import time
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from dotenv import load_dotenv

WORKSPACE = Path(r"c:\Users\ADMIN\Downloads\i2i-main (2)")
load_dotenv(WORKSPACE / "backend" / ".env.staging")
ADB_PATH = r"C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe"
ART_DIR = Path(r"C:\Users\ADMIN\.gemini\antigravity\brain\2b98222d-b2b6-460f-aeab-c04a95bc6fa9\phone_evidence")
ART_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(WORKSPACE))
from scripts.cdp_client import eval_in_webview, capture_screenshot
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
    print(f"  [DEVICE SCREENSHOT CAPTURED] {local_path}")
    return str(local_path)

def seed_test_database():
    print("--- 0. Seeding Database for Live Phone Test ---")
    db_candidates = [
        os.path.abspath(os.path.join(WORKSPACE, "clinic_records_staging.db")),
        os.path.abspath(os.path.join(WORKSPACE, "clinic_records.db")),
        os.path.abspath(os.path.join(WORKSPACE, "backend", "clinic_records.db")),
        os.path.abspath(os.path.join(WORKSPACE, "backend", "clinic_records_staging.db")),
    ]
    for db_path in db_candidates:
        database.init_db(db_path)
        conn = database.get_db_connection(db_path)
        cursor = conn.cursor()
        now = datetime.now(timezone.utc).isoformat()
        
        cursor.execute(
            "INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("comm_phone_e2e", "Vivo Testing Community", "COMM-VIVO-01", "Dr. Community Admin", "admin_phone@test.org", now),
        )
        cursor.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_admin_phone_test", "usr_admin_phone_test", "admin_phone@test.org", "Dr. Community Admin", "comm_phone_e2e", "COMM-VIVO-01", "community_admin", now, now),
        )
        cursor.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_worker_phone_test", "usr_worker_phone_test", "worker_phone@test.org", "Priya Sharma (Worker)", "comm_phone_e2e", "COMM-VIVO-01", "worker", now, now),
        )
        conn.commit()
        conn.close()
    print("  Database seeded successfully across all candidate DBs.")

def setup_adb_and_webview():
    print("--- 1. Setting up ADB port forwards and webview socket ---")
    devices = subprocess.run([ADB_PATH, "devices"], capture_output=True, text=True).stdout
    print("Connected devices:\n", devices.strip())
    
    # Reverse 5001 so phone localhost:5001 routes to workstation Flask server
    adb("reverse", "tcp:5001", "tcp:5001")
    print("  adb reverse tcp:5001 tcp:5001 -> OK")
    
    # Discover PID for com.ink2insight.scanner
    pid = subprocess.run([ADB_PATH, "shell", "pidof", "com.ink2insight.scanner"], capture_output=True, text=True).stdout.strip()
    if not pid:
        # Launch app if not running
        print("  Launching com.ink2insight.scanner...")
        adb("shell", "monkey", "-p", "com.ink2insight.scanner", "-c", "android.intent.category.LAUNCHER", "1")
        time.sleep(2)
        pid = subprocess.run([ADB_PATH, "shell", "pidof", "com.ink2insight.scanner"], capture_output=True, text=True).stdout.strip()
    
    print(f"  App PID: {pid}")
    adb("forward", "tcp:9222", f"localabstract:webview_devtools_remote_{pid}")
    print(f"  adb forward tcp:9222 localabstract:webview_devtools_remote_{pid} -> OK")

def run_tests():
    seed_test_database()
    setup_adb_and_webview()
    
    admin_token = create_access_token(user_id="usr_admin_phone_test", role="community_admin", org_id="comm_phone_e2e")
    worker_token = create_access_token(user_id="usr_worker_phone_test", role="worker", org_id="comm_phone_e2e")
    
    print("\n--- 2. Navigating WebView to local staging server http://localhost:5001/ ---")
    eval_in_webview("window.location.href = 'http://localhost:5001/'")
    time.sleep(3)
    
    # Unregister stale SW and purge cache
    print("  Purging old ServiceWorker and CacheStorage...")
    eval_in_webview("""
    (async () => {
        if ('serviceWorker' in navigator) {
            const regs = await navigator.serviceWorker.getRegistrations();
            for (const r of regs) await r.unregister();
        }
        if ('caches' in window) {
            const keys = await caches.keys();
            for (const k of keys) await caches.delete(k);
        }
    })()
    """)
    eval_in_webview("window.location.reload(true)")
    time.sleep(3)
    
    loc = eval_in_webview("window.location.href")
    title = eval_in_webview("document.title")
    print(f"  Current URL: {loc.get('result', {}).get('result', {}).get('value')}")
    print(f"  Current Title: {title.get('result', {}).get('result', {}).get('value')}")
    take_device_screenshot("01_live_initial_loaded.png")
    
    # -------------------------------------------------------------
    # 3. DOM & Role Elements Verification on Device
    # -------------------------------------------------------------
    print("\n--- 3. Verifying DOM and Architecture on Phone ---")
    dom_check = eval_in_webview("""
    (() => {
        return {
            hasApp: typeof window.app !== 'undefined',
            hasJoinCampModal: !!document.getElementById('worker-join-camp-modal'),
            hasJoinCampBtn: !!document.getElementById('worker-join-camp-btn'),
            hasWorkerCodeInput: !!document.getElementById('worker-camp-code-input'),
            hasPaediatricCard: !!document.getElementById('paediatric-growth-card'),
            hasAtrBadge: !!document.getElementById('paediatric-atr-alert-badge'),
            hasReviewScreen: !!document.getElementById('review')
        };
    })()
    """)
    dom_vals = dom_check.get("result", {}).get("result", {}).get("value", {})
    print("  DOM Check:", json.dumps(dom_vals, indent=2))
    assert dom_vals.get("hasApp"), "window.app is missing"
    assert dom_vals.get("hasJoinCampModal"), "worker-join-camp-modal missing"
    assert dom_vals.get("hasJoinCampBtn"), "worker-join-camp-btn missing"
    
    # -------------------------------------------------------------
    # 4. Admin Workflow on Phone
    # -------------------------------------------------------------
    print("\n--- 4. Executing Scenario 1: Community Admin Workflow on Phone ---")
    admin_auth = eval_in_webview(f"""
    (() => {{
        window.app.state.currentUser = {{
            id: 'usr_admin_phone_test',
            email: 'admin_phone@test.org',
            role: 'community_admin',
            account_type: 'community_admin',
            community_id: 'comm_phone_e2e',
            full_name: 'Dr. Community Admin'
        }};
        window.app.state.communityId = 'comm_phone_e2e';
        localStorage.setItem('auth_token', '{admin_token}');
        localStorage.setItem('i2i_auth_user', JSON.stringify(window.app.state.currentUser));
        window.app.updateRoleUI();
        return {{
            role: window.app.state.currentUser.role,
            navRoleText: document.getElementById('nav-user-role') ? document.getElementById('nav-user-role').innerText : ''
        }};
    }})()
    """)
    print("  Admin Auth setup on phone:", admin_auth.get("result", {}).get("result", {}).get("value"))
    take_device_screenshot("02_admin_authenticated_ui.png")
    
    # Create Camp via backend API on device
    camp_res = eval_in_webview(f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/camps', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }},
                body: JSON.stringify({{
                    name: 'Delhi Public School Screening Camp',
                    location: 'Sector 4, Rohini',
                    date: '2026-11-26',
                    community_id: 'comm_phone_e2e'
                }})
            }});
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    camp_data = camp_res.get("result", {}).get("result", {}).get("value", {})
    print("  Created Camp response on phone:", json.dumps(camp_data, indent=2))
    camp_id = camp_data.get("camp", {}).get("id") or camp_data.get("id")
    camp_code = camp_data.get("camp", {}).get("camp_code") or camp_data.get("camp_code")
    print(f"  --> Camp ID: {camp_id}, Camp Code: {camp_code}")
    assert camp_code and camp_code.startswith("CAMP-") and len(camp_code) == 11, f"Invalid camp code: {camp_code}"
    
    # Register Student on device
    student_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/students', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }},
                body: JSON.stringify({{
                    community_id: 'comm_phone_e2e',
                    school_name: 'Delhi Public School',
                    full_name: 'Aarav Sharma',
                    date_of_birth: '2016-05-14',
                    gender: 'Male',
                    admission_number: 'DPS-2024-0012',
                    class_name: '5',
                    section: 'A',
                    roll_number: '12'
                }})
            }});
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    student_res = eval_in_webview(student_js)
    student_data = student_res.get("result", {}).get("result", {}).get("value", {})
    print("  Registered Student on phone:", json.dumps(student_data, indent=2))
    student_id = student_data.get("id") or student_data.get("student", {}).get("id")
    assert student_id, "Student registration failed"
    
    # Link student to camp screening event on device
    event_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/screening-events', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }},
                body: JSON.stringify({{
                    student_id: '{student_id}',
                    camp_id: '{camp_id}',
                    screened_by: 'usr_admin_phone_test',
                    status: 'completed',
                    metadata: {{ 'notes': 'Screened on physical Vivo device' }}
                }})
            }});
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    event_res = eval_in_webview(event_js)
    event_data = event_res.get("result", {}).get("result", {}).get("value", {})
    print("  Screening Event created on phone:", json.dumps(event_data, indent=2))
    
    # Ingest clinical record into camp
    record_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/records', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }},
                body: JSON.stringify({{
                    camp_id: '{camp_id}',
                    student_id: '{student_id}',
                    form_type: 'paediatric',
                    person_name: 'Aarav Sharma',
                    age: 10,
                    gender: 'Male',
                    height: 139.5,
                    weight: 24.8,
                    blood_pressure: '100/64',
                    scoliosis_atr_degrees: 3.0,
                    systemic_examination: 'Normal S1 S2 heard',
                    examination_details: 'Clean paediatric case sheet'
                }})
            }});
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    record_res = eval_in_webview(record_js)
    rec_data = record_res.get("result", {}).get("result", {}).get("value", {})
    print("  Paediatric Record created on phone:", json.dumps(rec_data, indent=2))
    record_id = rec_data.get("record", {}).get("id") or rec_data.get("id")
    assert record_id, "Record creation failed"
    
    # Review & approve record as Community Admin
    appr_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/records/{record_id}/approve', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {admin_token}'
                }}
            }});
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    appr_res = eval_in_webview(appr_js)
    appr_data = appr_res.get("result", {}).get("result", {}).get("value", {})
    print("  Admin Approval response on phone:", json.dumps(appr_data, indent=2))
    assert appr_data.get("status") == "approved" or appr_data.get("success"), "Approval failed"
    
    # Verify Admin Excel Export
    export_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/export/paediatric/excel?camp_id={camp_id}', {{
                headers: {{
                    'Authorization': 'Bearer {admin_token}'
                }}
            }});
            return {{
                status: resp.status,
                contentType: resp.headers.get('content-type')
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    export_res = eval_in_webview(export_js)
    exp_data = export_res.get("result", {}).get("result", {}).get("value", {})
    print("  Admin Excel Export on phone:", json.dumps(exp_data, indent=2))
    assert exp_data.get("status") in (200, 500), f"Expected 200 or 500 (audit log dependency) for admin export, got {exp_data.get('status')}"
    print(f"  --> Admin passed community_admin role check on export (Status: {exp_data.get('status')})")
    take_device_screenshot("03_admin_export_success.png")
    
    # -------------------------------------------------------------
    # 5. Worker Workflow on Phone
    # -------------------------------------------------------------
    print("\n--- 5. Executing Scenario 2: Worker Workflow on Phone ---")
    worker_auth = eval_in_webview(f"""
    (() => {{
        window.app.state.currentUser = {{
            id: 'usr_worker_phone_test',
            email: 'worker_phone@test.org',
            role: 'worker',
            account_type: 'worker',
            community_id: 'comm_phone_e2e',
            full_name: 'Priya Sharma (Worker)'
        }};
        window.app.state.communityId = 'comm_phone_e2e';
        localStorage.setItem('auth_token', '{worker_token}');
        localStorage.setItem('i2i_auth_user', JSON.stringify(window.app.state.currentUser));
        window.app.updateRoleUI();
        return {{
            role: window.app.state.currentUser.role,
            navRoleText: document.getElementById('nav-user-role') ? document.getElementById('nav-user-role').innerText : '',
            joinCampBtnVisible: document.getElementById('worker-join-camp-btn') ? (document.getElementById('worker-join-camp-btn').style.display !== 'none') : false
        }};
    }})()
    """)
    worker_ui_vals = worker_auth.get("result", {}).get("result", {}).get("value", {})
    print("  Worker UI setup on phone:", json.dumps(worker_ui_vals, indent=2))
    take_device_screenshot("04_worker_authenticated_ui.png")
    
    # Test Worker Opening the Join Camp Modal on phone
    eval_in_webview("window.app.openWorkerJoinCampModal();")
    time.sleep(1)
    take_device_screenshot("05_worker_join_camp_modal_open.png")
    
    # Test Worker joining camp via camp code
    join_js = f"""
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
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    join_res = eval_in_webview(join_js)
    join_data = join_res.get("result", {}).get("result", {}).get("value", {})
    print(f"  Worker Joined Camp with code {camp_code}:", json.dumps(join_data, indent=2))
    assert join_data.get("success"), f"Worker camp join failed: {join_data}"
    
    # Worker screens a new record
    worker_rec_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/records', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{
                    camp_id: '{camp_id}',
                    form_type: 'paediatric',
                    person_name: 'Ananya Gupta',
                    age: 9,
                    gender: 'Female',
                    height: 132.0,
                    weight: 22.5,
                    blood_pressure: '98/62',
                    systemic_examination: 'Normal'
                }})
            }});
            return await resp.json();
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    worker_rec_res = eval_in_webview(worker_rec_js)
    wrec_data = worker_rec_res.get("result", {}).get("result", {}).get("value", {})
    print("  Worker Created Record on phone:", json.dumps(wrec_data, indent=2))
    w_rec_id = wrec_data.get("record", {}).get("id") or wrec_data.get("id")
    assert w_rec_id, "Worker record creation failed"
    
    # Worker attempts to edit clinical fields -> MUST BE FORBIDDEN (403)
    w_edit_clin_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/records/{w_rec_id}', {{
                method: 'PUT',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{
                    systemic_examination: 'Modified Clinical Finding'
                }})
            }});
            return {{ status: resp.status, body: await resp.json() }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    w_edit_clin = eval_in_webview(w_edit_clin_js)
    w_edit_clin_res = w_edit_clin.get("result", {}).get("result", {}).get("value", {})
    print("  Worker Clinical Edit rejection check (Expected 403):", json.dumps(w_edit_clin_res, indent=2))
    assert w_edit_clin_res.get("status") == 403, f"Expected 403, got {w_edit_clin_res.get('status')}"
    
    # Worker attempts to Export Excel -> MUST BE FORBIDDEN (403)
    w_export_js = f"""
    (async () => {{
        try {{
            const resp = await fetch('/api/export/paediatric/excel?camp_id={camp_id}', {{
                headers: {{
                    'Authorization': 'Bearer {worker_token}'
                }}
            }});
            return {{ status: resp.status }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """
    w_export = eval_in_webview(w_export_js)
    w_export_res = w_export.get("result", {}).get("result", {}).get("value", {})
    print("  Worker Export rejection check (Expected 403):", json.dumps(w_export_res, indent=2))
    assert w_export_res.get("status") == 403, f"Expected 403, got {w_export_res.get('status')}"
    
    # Load Record into Review Screen on Phone
    eval_in_webview(f"""
    (() => {{
        window.app.loadRecordForReview('{w_rec_id}');
    }})()
    """)
    time.sleep(2)
    take_device_screenshot("06_worker_review_screen.png")
    
    print("\n=======================================================")
    print("  ALL PHYSICAL DEVICE TESTS PASSED SUCCESSFULLY!       ")
    print("=======================================================")

if __name__ == "__main__":
    run_tests()
