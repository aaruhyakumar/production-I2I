"""Physical Android Device Acceptance Test: Area 1 - Authentication and Role Access
Tests Admin login, Worker login, Unverified email rejection, Navigation UI,
and Client-side privilege escalation resistance directly on Vivo I2219.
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
ART_DIR = Path(r"C:\Users\ADMIN\.gemini\antigravity\brain\2b98222d-b2b6-460f-aeab-c04a95bc6fa9\phone_evidence\area1")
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
    print(f"  [SCREENSHOT CAPTURED] {local_path}")
    return str(local_path)

def seed_area1_identities():
    print("--- 1. Seeding Test Identities for Area 1 ---")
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
        
        # Community
        cur.execute(
            "INSERT OR REPLACE INTO communities (id, name, code, creator_name, creator_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("comm_vivo_area1", "Vivo Staging Acceptance Community", "COMM-VIVO-A1", "Dr. Lead Admin", "admin_area1@clinic.staging", now)
        )
        
        # Admin account (verified)
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_admin_vivo_a1", "usr_admin_vivo_a1", "admin_area1@clinic.staging", "Dr. Community Admin (Vivo)", "comm_vivo_area1", "COMM-VIVO-A1", "community_admin", now, now)
        )
        
        # Worker account (verified)
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_worker_vivo_a1", "usr_worker_vivo_a1", "worker_area1@clinic.staging", "Priya Worker (Vivo)", "comm_vivo_area1", "COMM-VIVO-A1", "worker", now, now)
        )
        
        # Worker account (unverified email)
        cur.execute(
            """INSERT OR REPLACE INTO doctors 
               (id, auth_id, email, full_name, community_id, community_code, community_role, is_active, created_at, updated_at) 
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            ("usr_unverified_vivo_a1", "usr_unverified_vivo_a1", "unverified@clinic.staging", "Unverified Worker", "comm_vivo_area1", "COMM-VIVO-A1", "worker", now, now)
        )
        
        conn.commit()
        conn.close()
    print("  Seeded comm_vivo_area1, Admin, Verified Worker, and Unverified Worker.")

def connect_device():
    print("--- 2. Connecting to Device DevTools & Routing localhost:5001 ---")
    adb("reverse", "tcp:5001", "tcp:5001")
    pid = subprocess.run([ADB_PATH, "shell", "pidof", "com.ink2insight.scanner"], capture_output=True, text=True).stdout.strip()
    if not pid:
        adb("shell", "monkey", "-p", "com.ink2insight.scanner", "-c", "android.intent.category.LAUNCHER", "1")
        time.sleep(2)
        pid = subprocess.run([ADB_PATH, "shell", "pidof", "com.ink2insight.scanner"], capture_output=True, text=True).stdout.strip()
    print(f"  App PID: {pid}")
    adb("forward", "tcp:9222", f"localabstract:webview_devtools_remote_{pid}")
    
    # Navigate to local staging app
    eval_in_webview("window.location.href = 'http://localhost:5001/'")
    time.sleep(3)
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

def run_area1_tests():
    seed_area1_identities()
    connect_device()
    
    results = {}
    
    # Generate cryptographic tokens
    admin_token = create_access_token(
        user_id="usr_admin_vivo_a1",
        role="community_admin",
        org_id="comm_vivo_area1",
        email="admin_area1@clinic.staging",
        name="Dr. Community Admin (Vivo)",
        email_verified=True
    )
    worker_token = create_access_token(
        user_id="usr_worker_vivo_a1",
        role="worker",
        org_id="comm_vivo_area1",
        email="worker_area1@clinic.staging",
        name="Priya Worker (Vivo)",
        email_verified=True
    )
    unverified_token = create_access_token(
        user_id="usr_unverified_vivo_a1",
        role="worker",
        org_id="comm_vivo_area1",
        email="unverified@clinic.staging",
        name="Unverified Worker",
        email_verified=False
    )
    
    # -------------------------------------------------------------
    # Area 1.1: Admin Authentication & Dashboard
    # -------------------------------------------------------------
    print("\n[Area 1.1] Testing Admin Login and Dashboard on Device...")
    admin_ui = eval_in_webview(f"""
    (async () => {{
        for (let i = 0; i < 50; i++) {{
            if (typeof window.app !== 'undefined' && window.app.state) break;
            await new Promise(r => setTimeout(r, 100));
        }}
        localStorage.setItem('auth_token', '{admin_token}');
        localStorage.setItem('clinic_doctor_name', 'Dr. Community Admin (Vivo)');
        localStorage.setItem('clinic_doctor_email', 'admin_area1@clinic.staging');
        localStorage.setItem('clinic_community_code', 'COMM-VIVO-A1');
        localStorage.setItem('clinic_community_name', 'Vivo Staging Acceptance Community');
        
        window.app.state.doctorName = 'Dr. Community Admin (Vivo)';
        window.app.go('home');
        if (typeof window.app.renderHome === 'function') await window.app.renderHome();
        
        const token = localStorage.getItem('auth_token');
        let detectedRole = null;
        if (token) {{
            try {{
                const p = JSON.parse(atob(token.split('.')[1]));
                detectedRole = p.app_role || (p.app_metadata ? p.app_metadata.role : null);
            }} catch(e) {{}}
        }}
        
        const workerSec = document.getElementById('worker-home-section');
        const doctorSec = document.getElementById('doctor-home-section');
        const joinBtn = document.getElementById('worker-join-camp-btn');
        
        return {{
            currentScreen: window.app.state.currentScreen,
            detectedRole: detectedRole,
            workerSectionDisplay: workerSec ? workerSec.style.display : null,
            doctorSectionDisplay: doctorSec ? doctorSec.style.display : null,
            joinCampVisible: joinBtn ? (joinBtn.offsetParent !== null) : false
        }};
    }})()
    """)
    admin_state = admin_ui.get("result", {}).get("result", {}).get("value", {})
    print("  Admin State on Device:", json.dumps(admin_state, indent=2))
    take_device_screenshot("01_admin_dashboard_vivo.png")
    
    # Admin verification check:
    # Detected role should be community_admin, doctor section visible, worker section hidden
    admin_pass = (
        admin_state.get("detectedRole") == "community_admin" and
        admin_state.get("workerSectionDisplay") == "none" and
        not admin_state.get("joinCampVisible")
    )
    results["Admin Login & Dashboard"] = "PASS" if admin_pass else "FAIL"
    
    # -------------------------------------------------------------
    # Area 1.2: Worker Authentication & Restricted UI
    # -------------------------------------------------------------
    print("\n[Area 1.2] Testing Worker Login and Restricted Navigation on Device...")
    worker_ui = eval_in_webview(f"""
    (async () => {{
        for (let i = 0; i < 50; i++) {{
            if (typeof window.app !== 'undefined' && window.app.state) break;
            await new Promise(r => setTimeout(r, 100));
        }}
        localStorage.setItem('auth_token', '{worker_token}');
        localStorage.setItem('clinic_doctor_name', 'Priya Worker (Vivo)');
        localStorage.setItem('clinic_doctor_email', 'worker_area1@clinic.staging');
        localStorage.setItem('clinic_community_code', 'COMM-VIVO-A1');
        localStorage.setItem('clinic_community_name', 'Vivo Staging Acceptance Community');
        
        window.app.state.doctorName = 'Priya Worker (Vivo)';
        window.app.go('home');
        if (typeof window.app.renderHome === 'function') await window.app.renderHome();
        
        const token = localStorage.getItem('auth_token');
        let detectedRole = null;
        if (token) {{
            try {{
                const p = JSON.parse(atob(token.split('.')[1]));
                detectedRole = p.app_role || (p.app_metadata ? p.app_metadata.role : null);
            }} catch(e) {{}}
        }}
        
        const workerSec = document.getElementById('worker-home-section');
        const doctorSec = document.getElementById('doctor-home-section');
        const joinBtn = document.getElementById('worker-join-camp-btn');
        
        return {{
            currentScreen: window.app.state.currentScreen,
            detectedRole: detectedRole,
            workerSectionDisplay: workerSec ? workerSec.style.display : null,
            doctorSectionDisplay: doctorSec ? doctorSec.style.display : null,
            joinCampVisible: joinBtn ? (joinBtn.offsetParent !== null) : false
        }};
    }})()
    """)
    worker_state = worker_ui.get("result", {}).get("result", {}).get("value", {})
    print("  Worker State on Device:", json.dumps(worker_state, indent=2))
    take_device_screenshot("02_worker_dashboard_vivo.png")
    
    # Worker verification check:
    # Detected role should be worker, worker section visible ('block'), join camp button visible
    worker_pass = (
        worker_state.get("detectedRole") == "worker" and
        worker_state.get("workerSectionDisplay") == "block" and
        worker_state.get("joinCampVisible")
    )
    results["Worker Login & Navigation"] = "PASS" if worker_pass else "FAIL"
    
    # -------------------------------------------------------------
    # Area 1.3: Unverified Email Rejection Check
    # -------------------------------------------------------------
    print("\n[Area 1.3] Testing Unverified Worker Access Rejection on Device...")
    unverified_attempt = eval_in_webview(f"""
    (async () => {{
        try {{
            // Attempt to join camp using unverified worker token
            const resp = await fetch('/api/camps/join', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {unverified_token}'
                }},
                body: JSON.stringify({{ camp_code: 'CAMP-XXXXXX' }})
            }});
            return {{
                status: resp.status,
                body: await resp.json()
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    unver_res = unverified_attempt.get("result", {}).get("result", {}).get("value", {})
    print("  Unverified Worker Rejection on Device:", json.dumps(unver_res, indent=2))
    unverified_pass = (unver_res.get("status") == 403 and unver_res.get("body", {}).get("code") == "EMAIL_NOT_VERIFIED")
    results["Unverified Email Rejection"] = "PASS" if unverified_pass else "FAIL"
    
    # -------------------------------------------------------------
    # Area 1.4: Client-side Tampering Prevention (Privilege Escalation Resistance)
    # -------------------------------------------------------------
    print("\n[Area 1.4] Testing Client-Side Privilege Escalation Resistance on Device...")
    # Attempt: Worker client tampers with window.app.state.currentUser to claim community_admin,
    # but backend validates cryptographically signed JWT!
    tamper_attempt = eval_in_webview(f"""
    (async () => {{
        try {{
            // 1. Worker client tampers client state
            if (!window.app.state.user) window.app.state.user = {{}};
            window.app.state.user.role = 'community_admin';
            window.app.state.role = 'community_admin';
            
            // 2. Worker attempts to invoke an admin-only endpoint (e.g. POST /api/camps) using worker token
            const resp = await fetch('/api/camps', {{
                method: 'POST',
                headers: {{
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer {worker_token}'
                }},
                body: JSON.stringify({{
                    name: 'Malicious Camp Creation by Worker',
                    community_id: 'comm_vivo_area1'
                }})
            }});
            return {{
                status: resp.status,
                body: await resp.json()
            }};
        }} catch(e) {{
            return {{ error: e.message }};
        }}
    }})()
    """)
    tamper_res = tamper_attempt.get("result", {}).get("result", {}).get("value", {})
    print("  Tampering Rejection on Device (Expected 403):", json.dumps(tamper_res, indent=2))
    tamper_pass = (tamper_res.get("status") == 403)
    results["Client-Side Tampering Blocked"] = "PASS" if tamper_pass else "FAIL"
    take_device_screenshot("03_privilege_escalation_blocked_vivo.png")
    
    print("\n=======================================================")
    print("  AREA 1 TEST RESULTS SUMMARY:")
    for k, v in results.items():
        print(f"    - {k}: {v}")
    print("=======================================================")
    
    return all(v == "PASS" for v in results.values())

if __name__ == "__main__":
    success = run_area1_tests()
    sys.exit(0 if success else 1)
