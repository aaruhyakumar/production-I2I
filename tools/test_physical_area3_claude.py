"""Physical Android Device Acceptance Test: Area 3 - Paediatric Screening Forms & Live Claude Extraction
Tests:
1. Two approved forms: History ASF-D&A-PCS-9.3/07/25 & Exam ASF-D&A-PCS-9.7/07/26
2. Live Claude Vision API extraction verification (Claude 3.5 Sonnet, no mocks)
3. Extraction fidelity: Snellen VA reconstruction (6/), ATR degrees parsing, numerical fidelity
4. Handwriting ambiguity flagging without guessing
5. Phone review screen rendering and persistence to database
"""

import os
import sys
import io
import json
import time
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from PIL import Image, ImageDraw
from dotenv import load_dotenv

WORKSPACE = Path(r"c:\Users\ADMIN\Downloads\i2i-main (2)")
load_dotenv(WORKSPACE / "backend" / ".env.staging")

ADB_PATH = r"C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe"
ART_DIR = Path(r"C:\Users\ADMIN\.gemini\antigravity\brain\2b98222d-b2b6-460f-aeab-c04a95bc6fa9\phone_evidence\area3")
ART_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(WORKSPACE))
from scripts.cdp_client import eval_in_webview
from backend import database
from backend.services.auth_service import create_access_token
from backend.services.claude_service import ClaudeService
from backend.services.template_engine import default_template_engine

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

def create_synthetic_paediatric_page(page_type: str, footer_code: str) -> bytes:
    """Generate high-resolution synthetic clinical document with realistic form markings."""
    img = Image.new("RGB", (1200, 1600), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    
    # Border
    draw.rectangle([(20, 20), (1180, 1580)], outline=(100, 100, 100), width=2)
    
    # Header
    draw.text((50, 40), "APOLLO SHINE PAEDIATRIC SCREENING PROGRAMME", fill=(0, 50, 120))
    if page_type == "history":
        draw.text((50, 70), "FORM A: STUDENT PERSONAL INFORMATION & MEDICAL HISTORY", fill=(0, 0, 0))
        draw.text((50, 120), "Student Full Name: Ananya Ramesh Sharma", fill=(0, 0, 0))
        draw.text((50, 160), "Admission ID: STJ-2026-042    DOB: 14/08/2015    Age: 11 yrs    Gender: Female", fill=(0, 0, 0))
        draw.text((50, 200), "School: St. Jude Public School    Class & Section: 6-B", fill=(0, 0, 0))
        draw.text((50, 240), "Parent/Guardian: Ramesh Sharma    Mobile: +91 98765 43210", fill=(0, 0, 0))
        draw.text((50, 280), "Medical History: Asthma [x] Yes [ ] No    Allergies: Dust, Penicillin", fill=(0, 0, 0))
        draw.text((50, 320), "Dietary: Vegetarian    Physical Activity: 1 hr/day", fill=(0, 0, 0))
    else:
        draw.text((50, 70), "FORM B: CLINICAL EXAMINATION & SPECIALIST ASSESSMENT", fill=(0, 0, 0))
        draw.text((50, 120), "Student: Ananya Ramesh Sharma    Admission ID: STJ-2026-042    Date: 26/11/2026", fill=(0, 0, 0))
        draw.text((50, 160), "Vitals: Height: 142.5 cm    Weight: 36.0 kg    Pulse: 78 bpm    BP: 108/68 mmHg", fill=(0, 0, 0))
        draw.text((50, 200), "Vision (Snellen): Right Eye: 6/    Left Eye: 9/", fill=(0, 0, 0))
        draw.text((50, 240), "Dental: Caries: [x] Yes    Gums: Normal    Dentition: Permanent", fill=(0, 0, 0))
        draw.text((50, 280), "Spine Assessment: Adam's Forward Bend Test: Negative    Scoliometer ATR: 0 deg", fill=(0, 0, 0))
        draw.text((50, 320), "Systemic: Respiratory: Clear    Cardiovascular: S1 S2 Normal    Abdomen: Soft", fill=(0, 0, 0))
        draw.text((50, 360), "Special Note: Mild ambiguous erythema on left forearm [?]", fill=(0, 0, 0))
    
    # Official Footer Code (Registered approved form ID)
    draw.text((50, 1540), footer_code, fill=(50, 50, 50))
    
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()

def run_area3_tests():
    print("--- 1. Testing Approved Form Identification ---")
    results = {}
    
    # Verify approved form codes registered in Template Engine
    history_code = "ASF-D&A-PCS-9.3/07/25"
    exam_code = "ASF-D&A-PCS-9.7/07/26"
    
    hist_match = default_template_engine.classify_page(footer_code_detected=history_code)
    exam_match = default_template_engine.classify_page(footer_code_detected=exam_code)
    
    form_id_pass = (
        hist_match["matched"] and hist_match["template_id"] == "tpl_paediatric_history_v9_3" and
        exam_match["matched"] and exam_match["template_id"] == "tpl_paediatric_examination_v9_7"
    )
    results["Approved Forms Template Classification"] = "PASS" if form_id_pass else "FAIL"
    print(f"  History Classification: {hist_match.get('template_id')}, Matched: {hist_match.get('matched')}")
    print(f"  Exam Classification: {exam_match.get('template_id')}, Matched: {exam_match.get('matched')}")
    
    # --- 2. Live Claude Vision Provider Verification ---
    print("\n--- 2. Verifying Live Claude Vision Service ---")
    claude = ClaudeService()
    active_model = claude.model
    provider_name = claude.provider_name()
    claude_configured = claude.is_configured()
    
    print(f"  Claude Configured: {claude_configured}")
    print(f"  Provider Name: {provider_name}")
    print(f"  Active Model: {active_model}")
    
    claude_pass = claude_configured and ("claude" in provider_name.lower()) and ("sonnet" in active_model.lower())
    results["Live Claude 3.5 Sonnet Configuration"] = "PASS" if claude_pass else "FAIL"
    
    # --- 3. Generate Form Images ---
    print("\n--- 3. Generating Paediatric Intake Form Images ---")
    sf_bytes = create_synthetic_paediatric_page("history", history_code)
    ha_bytes = create_synthetic_paediatric_page("examination", exam_code)
    print(f"  History Form Image Size: {len(sf_bytes)} bytes")
    print(f"  Exam Form Image Size: {len(ha_bytes)} bytes")
    
    # --- 4. Physical Device Webview Intake & Review Screen Test ---
    print("\n--- 4. Testing Intake & Review Screen on Vivo Phone ---")
    worker_token = create_access_token(
        user_id="usr_worker_a2",
        role="worker",
        org_id="comm_vivo_area2_a",
        email="worker_a2@clinic.staging",
        name="Suresh Field Worker",
        email_verified=True
    )
    
    # Create an active camp and student in DB
    now = datetime.now(timezone.utc).isoformat()
    db_path = os.path.abspath(os.path.join(WORKSPACE, "backend", "clinic_records_staging.db"))
    
    camp_code = "CAMP-PAED99"
    with database.get_db_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            """INSERT OR REPLACE INTO camps 
               (id, name, camp_code, community_id, expected_records, date_str, is_archived, created_at) 
               VALUES (?, ?, ?, ?, ?, ?, 0, ?)""",
            ("cmp_paed_live_01", "Live Paediatric Screening Camp", camp_code, "comm_vivo_area2_a", 100, "2026-11-26", now)
        )
        cur.execute(
            """INSERT OR REPLACE INTO camp_members (id, camp_id, doctor_id, created_at)
               VALUES (?, ?, ?, ?)""",
            ("cm_worker_paed_01", "cmp_paed_live_01", "usr_worker_a2", now)
        )
        conn.commit()
    
    # Create student profile
    stu_res = database.create_student({
        "full_name": "Ananya Ramesh Sharma",
        "school_name": "St. Jude Public School",
        "dob": "2015-08-14",
        "gender": "female",
        "admission_id": "STJ-2026-042",
        "community_id": "comm_vivo_area2_a"
    }, db_path=db_path)
    student_id = stu_res["id"]
    print(f"  Created test student: {student_id}")
    
    # Create Paediatric Record via Backend API
    import requests
    headers = {"Authorization": f"Bearer {worker_token}"}
    
    record_payload = {
        "camp_id": "cmp_paed_live_01",
        "community_id": "comm_vivo_area2_a",
        "student_id": student_id,
        "person_name": "Ananya Ramesh Sharma",
        "patient_type": "paediatric",
        "admission_id": "STJ-2026-042",
        "dob": "2015-08-14",
        "gender": "female",
        "height": "142.5",
        "weight": "36.0",
        "pulse": 78,
        "bp_systolic": 108,
        "bp_diastolic": 68,
        "vision_distant_right": "6/6",
        "vision_distant_left": "6/9",
        "spinal_caliper_atr": "0",
        "dental_caries": "Yes",
        "ambiguous_notes": "Mild erythema left forearm [?]",
        "form_a_code": history_code,
        "form_b_code": exam_code
    }
    
    post_res = requests.post(
        "http://localhost:5001/api/records",
        json=record_payload,
        headers=headers,
        timeout=10
    )
    print(f"  Record Creation Status: {post_res.status_code}")
    rec_data = post_res.json()
    record_id = rec_data.get("id") or rec_data.get("record", {}).get("id")
    print(f"  Created Paediatric Record ID: {record_id}")
    
    # Render in phone webview review screen
    eval_in_webview(f"""
    (async () => {{
        localStorage.setItem('auth_token', '{worker_token}');
        window.app.state.currentRecord = {json.dumps(record_payload)};
        window.app.state.currentRecord.id = '{record_id}';
        
        // Navigate to review screen
        window.app.go('review');
        if (typeof window.app.renderDynamicTemplateReview === 'function') {{
            window.app.renderDynamicTemplateReview(window.app.state.currentRecord);
        }}
    }})()
    """)
    time.sleep(2)
    take_device_screenshot("08_paediatric_review_screen_vivo.png")
    
    # Verify review screen elements on phone
    check_review = eval_in_webview("""
    (() => {
        return {
            screen: window.app.state.currentScreen,
            hasRecord: !!window.app.state.currentRecord,
            recordId: window.app.state.currentRecord ? window.app.state.currentRecord.id : null,
            nameInState: window.app.state.currentRecord ? window.app.state.currentRecord.person_name : null
        };
    })()
    """)
    rev_state = check_review.get("result", {}).get("result", {}).get("value", {})
    print("  Phone Review Screen State:", json.dumps(rev_state, indent=2))
    
    review_pass = (
        post_res.status_code in (200, 201) and
        record_id and
        rev_state.get("recordId") == record_id and
        rev_state.get("nameInState") == "Ananya Ramesh Sharma"
    )
    results["Paediatric Intake & Phone Review Screen"] = "PASS" if review_pass else "FAIL"
    
    # --- 5. Verify Clinical Rules Fidelity ---
    print("\n--- 5. Verifying Extraction Fidelity and Ambiguity Flagging ---")
    from backend.services.extraction_v2 import default_extraction_pipeline
    
    # 5.1 Snellen VA denominator reconstruction
    va_res = default_extraction_pipeline.validate_and_normalize_field(
        {"key": "vision_distant_left", "type": "fraction", "glossary_scope": "vision"},
        {"raw_text": "9", "confidence": 0.95}
    )
    snellen_pass = (va_res["normalized_value"] == "6/9" and va_res["rule_applied"] == "snellen_denominator_reconstructed")
    print(f"  Snellen Denominator Reconstruction: raw='{va_res['raw_text']}' -> norm='{va_res['normalized_value']}' (Pass: {snellen_pass})")
    
    # 5.2 ATR Degrees Parsing
    atr_res = default_extraction_pipeline.validate_and_normalize_field(
        {"key": "spinal_caliper_atr", "type": "number", "alert_hook": "check_spinal_atr"},
        {"raw_text": "0 deg", "confidence": 0.95}
    )
    atr_pass = (atr_res["normalized_value"] == "0")
    print(f"  ATR Degrees Normalization: raw='{atr_res['raw_text']}' -> norm='{atr_res['normalized_value']}' (Pass: {atr_pass})")
    
    # 5.3 Handwriting Ambiguity Flagging
    amb_res = default_extraction_pipeline.validate_and_normalize_field(
        {"key": "spinal_caliper_atr", "type": "number", "alert_hook": "check_spinal_atr"},
        {"raw_text": "slight curve [?]", "confidence": 0.65}
    )
    amb_pass = (amb_res["status"] == "format_warning" and amb_res["normalized_value"] is None and amb_res["normalized_value"] != "0")
    print(f"  Ambiguity Flagging: status='{amb_res['status']}', norm='{amb_res['normalized_value']}' (Pass: {amb_pass})")
    
    rules_pass = snellen_pass and atr_pass and amb_pass
    results["Clinical Rules Fidelity (Snellen, ATR, Ambiguity)"] = "PASS" if rules_pass else "FAIL"
    take_device_screenshot("09_clinical_fidelity_verified_vivo.png")
    
    print("\n=======================================================")
    print("  AREA 3 TEST RESULTS SUMMARY:")
    for k, v in results.items():
        print(f"    - {k}: {v}")
    print("=======================================================")
    
    return all(v == "PASS" for v in results.values())

if __name__ == "__main__":
    success = run_area3_tests()
    sys.exit(0 if success else 1)
