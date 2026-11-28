"""Shared Camp Analytics Aggregation Service (SQLite & PostgreSQL).

Computes paediatric-aware clinical telemetry (IAP BMI centiles, paediatric/adult BP staging,
Spinal Caliper ATR >= 5 deg, structured dental & vision screening, and referral breakdown)
with zero hardcoded fake fallback percentages.
"""

import json
import re
from typing import Any, Dict, List, Optional

try:
    from .paediatric_screening import classify_paediatric
except ImportError:
    from services.paediatric_screening import classify_paediatric


def _extract_val(obj: Any) -> str:
    """Extract a scalar string from raw, list, or {value} structured field values."""
    if isinstance(obj, dict):
        obj = obj.get("value")
    elif isinstance(obj, (list, tuple)) and len(obj) > 0:
        obj = obj[0]
    if obj is None:
        return ""
    return str(obj).strip()


def _parse_structured_record(raw_sr: Any) -> Dict[str, Any]:
    if isinstance(raw_sr, dict):
        return raw_sr
    if isinstance(raw_sr, str) and raw_sr.strip():
        try:
            parsed = json.loads(raw_sr)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def compute_camp_analytics_from_rows(rows: List[Dict[str, Any]], camp_id: Optional[str] = None) -> Dict[str, Any]:
    """Compute aggregate analytics from normalized record rows."""
    total = len(rows)
    reviewed = sum(1 for r in rows if r.get("status") in ("reviewed", "approved"))
    needs_review = sum(1 for r in rows if r.get("status") == "needs_review")
    failed = sum(1 for r in rows if r.get("status") == "failed")

    gender_map = {"Male": 0, "Female": 0, "Other": 0}
    age_groups = {"0-18": 0, "19-35": 0, "36-55": 0, "56+": 0}
    valid_ages: List[int] = []

    bp_classes = {
        "Normal (<120/80)": 0,
        "Elevated (120-129/<80)": 0,
        "Stage 1 (130-139/80-89)": 0,
        "Stage 2 (>=140/>=90)": 0,
        "Unspecified": 0,
    }
    bmi_counts = {"underweight": 0, "normal": 0, "overweight": 0, "unspecified": 0}
    atr_flagged = 0
    atr_recorded = 0

    vision_stats = {"normal": 0, "refraction_deficit": 0, "cataract_suspect": 0}
    dental_stats = {"healthy": 0, "caries_identified": 0}
    pallor_stats = {"normal": 0, "pallor_positive": 0}
    referral_counts = {
        "Cardiology": 0,
        "Ophthalmology": 0,
        "Dental": 0,
        "Orthopaedics": 0,
        "ENT": 0,
        "General Hospital": 0,
        "No Referral Required": 0,
    }
    daily_counts: Dict[str, int] = {}

    for r in rows:
        created = str(r.get("created_at") or "")
        d_str = created[:10] if len(created) >= 10 else "Recent"
        daily_counts[d_str] = daily_counts.get(d_str, 0) + 1

        # Gender
        g_raw = str(r.get("gender") or "").strip().lower()
        if g_raw in ("m", "male", "boy"):
            gender_map["Male"] += 1
        elif g_raw in ("f", "female", "girl"):
            gender_map["Female"] += 1
        elif g_raw:
            gender_map["Other"] += 1

        # Age
        age_val: Optional[int] = None
        raw_age = str(r.get("age") or "").strip()
        num_match = re.search(r"\d+", raw_age)
        if num_match:
            age_val = int(num_match.group(0))
            valid_ages.append(age_val)
            if age_val <= 18:
                age_groups["0-18"] += 1
            elif age_val <= 35:
                age_groups["19-35"] += 1
            elif age_val <= 55:
                age_groups["36-55"] += 1
            else:
                age_groups["56+"] += 1

        sr = _parse_structured_record(r.get("structured_record"))
        h_asmt = sr.get("health_assessment") if isinstance(sr.get("health_assessment"), dict) else {}
        paed_g = sr.get("paediatric_growth") if isinstance(sr.get("paediatric_growth"), dict) else {}
        den = sr.get("dental") if isinstance(sr.get("dental"), dict) else {}
        vis = sr.get("vision") if isinstance(sr.get("vision"), dict) else {}
        ref = sr.get("referral") if isinstance(sr.get("referral"), dict) else {}

        height_v = r.get("height") or _extract_val(h_asmt.get("height_cm"))
        weight_v = r.get("weight") or _extract_val(h_asmt.get("weight_kg"))
        bp_v = r.get("blood_pressure") or _extract_val(h_asmt.get("blood_pressure_mmhg"))
        atr_v = r.get("spinal_caliper_atr") or _extract_val(paed_g.get("atr_degrees")) or _extract_val(h_asmt.get("spinal_caliper_atr")) or _extract_val(h_asmt.get("atr_degrees"))

        is_paed = bool(r.get("is_paediatric")) or (r.get("target_group") == "paediatric") or (age_val is not None and age_val <= 18)

        # Paediatric engine evaluation when applicable
        paed_res = classify_paediatric({
            "age": age_val,
            "gender": r.get("gender"),
            "height_cm": height_v,
            "weight_kg": weight_v,
            "bp": bp_v,
            "atr": atr_v,
            "dob": r.get("dob") or _extract_val((sr.get("personal_information") or {}).get("dob")),
            "exam_date": _extract_val(h_asmt.get("examination_date")),
        })

        # 1. BP classification (paediatric stage when available, else adult thresholds)
        bp_classified = False
        pbp = paed_res.get("paediatric_bp_classification") or {}
        if is_paed and pbp.get("stage") in ("Normal", "Elevated", "Stage-1-HTN", "Stage-2-HTN"):
            stage = pbp["stage"]
            if stage == "Normal":
                bp_classes["Normal (<120/80)"] += 1
            elif stage == "Elevated":
                bp_classes["Elevated (120-129/<80)"] += 1
            elif stage == "Stage-1-HTN":
                bp_classes["Stage 1 (130-139/80-89)"] += 1
            elif stage == "Stage-2-HTN":
                bp_classes["Stage 2 (>=140/>=90)"] += 1
            bp_classified = True
        if not bp_classified and "/" in str(bp_v or ""):
            parts = str(bp_v).split("/")
            sys_m = re.search(r"\d+", parts[0])
            dia_m = re.search(r"\d+", parts[1]) if len(parts) > 1 else None
            if sys_m and dia_m:
                sys_val, dia_val = int(sys_m.group(0)), int(dia_m.group(0))
                if sys_val >= 140 or dia_val >= 90:
                    bp_classes["Stage 2 (>=140/>=90)"] += 1
                elif sys_val >= 130 or dia_val >= 80:
                    bp_classes["Stage 1 (130-139/80-89)"] += 1
                elif sys_val >= 120 and dia_val < 80:
                    bp_classes["Elevated (120-129/<80)"] += 1
                else:
                    bp_classes["Normal (<120/80)"] += 1
                bp_classified = True
        if not bp_classified:
            bp_classes["Unspecified"] += 1

        # 2. BMI classification
        pbmi = paed_res.get("paediatric_bmi_classification") or {}
        calc_bmi = paed_res.get("paediatric_calculated_bmi")
        if calc_bmi is None:
            raw_bmi = _extract_val(h_asmt.get("bmi"))
            bmi_m = re.search(r"\d+(?:\.\d+)?", raw_bmi)
            if bmi_m:
                calc_bmi = float(bmi_m.group(0))
        if is_paed and pbmi.get("category"):
            cat = pbmi["category"]
            if cat in ("Severely Thin", "Moderately Thin"):
                bmi_counts["underweight"] += 1
            elif cat in ("Overweight", "Obese"):
                bmi_counts["overweight"] += 1
            else:
                bmi_counts["normal"] += 1
        elif calc_bmi is not None and calc_bmi > 0:
            if calc_bmi < 18.5:
                bmi_counts["underweight"] += 1
            elif calc_bmi < 25.0:
                bmi_counts["normal"] += 1
            else:
                bmi_counts["overweight"] += 1
        else:
            bmi_counts["unspecified"] += 1

        # 3. ATR >= 5 degrees
        atr_cls = paed_res.get("atr_classification") or {}
        if atr_cls.get("atr_value") is not None:
            atr_recorded += 1
            if atr_cls.get("alert_triggered"):
                atr_flagged += 1

        # 4. Vision, Dental, Pallor & Referrals
        exam_text = (str(r.get("examination_details") or "") + " " + str(r.get("extraction_notes") or "")).lower()
        ref_text = (_extract_val(ref.get("specialist_referred_to")) + " " + str(r.get("referral_details") or "")).lower()

        va_r = _extract_val(vis.get("distant_vision_right") or vis.get("right_eye")).upper()
        va_l = _extract_val(vis.get("distant_vision_left") or vis.get("left_eye")).upper()
        abn_va_tokens = ("6/9", "6/12", "6/18", "6/24", "6/36", "6/60", "CF", "HM", "PL", "DEFECTIVE", "REDUCED")
        has_structured_va = bool(va_r or va_l)
        has_abn_va = any(t in va_r or t in va_l for t in abn_va_tokens)
        has_eye_referral = any(w in ref_text for w in ("ophthalm", "refraction", "cataract", "spectacles", "eye"))

        if "cataract" in exam_text or "cataract" in ref_text:
            vision_stats["cataract_suspect"] += 1
        elif has_abn_va or (not has_structured_va and has_eye_referral):
            vision_stats["refraction_deficit"] += 1
        else:
            vision_stats["normal"] += 1

        dental_st = _extract_val(den.get("normal") or den.get("dental_status")).lower()
        dental_abn = _extract_val(den.get("abnormality") or den.get("dental_abnormality")).lower()
        exam_no_neg_caries = re.sub(r"\b(no|without|nil|absent)\s+(dental\s+)?(caries|cavity|cavities|calculus|gingivitis|malocclusion)\b", "", exam_text)
        if (dental_abn and dental_abn not in ("none", "nil", "no", "na", "normal", "nad", "healthy")) or (
            dental_st and dental_st not in ("normal", "nad", "wnl", "healthy", "none", "nil")
        ) or any(w in exam_no_neg_caries or w in ref_text for w in ("caries", "calculus", "gingivitis", "cavity", "malocclusion")):
            dental_stats["caries_identified"] += 1
        else:
            dental_stats["healthy"] += 1

        pallor_val = _extract_val(h_asmt.get("pallor")).lower()
        exam_no_neg_pallor = re.sub(r"\b(no|without|nil|absent)\s+(pallor|anemia|anemic)\b", "", exam_text)
        if pallor_val in ("yes", "present", "positive", "mild", "moderate", "severe") or any(
            w in exam_no_neg_pallor for w in ("pallor", "anemia", "anemic")
        ):
            pallor_stats["pallor_positive"] += 1
        else:
            pallor_stats["normal"] += 1

        if any(w in ref_text for w in ("cardio", "heart", "ecg")):
            referral_counts["Cardiology"] += 1
        elif any(w in ref_text for w in ("eye", "ophthalm", "vision", "cataract")):
            referral_counts["Ophthalmology"] += 1
        elif any(w in ref_text for w in ("dental", "tooth", "teeth")):
            referral_counts["Dental"] += 1
        elif any(w in ref_text for w in ("ortho", "scoliosis", "atr", "spine")):
            referral_counts["Orthopaedics"] += 1
        elif any(w in ref_text for w in ("ent", "ear", "nose", "throat", "tonsil")):
            referral_counts["ENT"] += 1
        elif ref_text.strip() and not any(n in ref_text for n in ("no referral", "none", "nil", "not required", "n/a")):
            referral_counts["General Hospital"] += 1
        else:
            referral_counts["No Referral Required"] += 1

    bp_measured = max(0, total - bp_classes["Unspecified"])
    bp_denom = bp_measured if bp_measured > 0 else total
    bp_normal_pct = round((bp_classes["Normal (<120/80)"] / bp_denom) * 100, 1) if bp_denom > 0 else 0.0
    bp_pre_pct = round((bp_classes["Elevated (120-129/<80)"] / bp_denom) * 100, 1) if bp_denom > 0 else 0.0
    bp_htn_count = bp_classes["Stage 1 (130-139/80-89)"] + bp_classes["Stage 2 (>=140/>=90)"]
    bp_htn_pct = round((bp_htn_count / bp_denom) * 100, 1) if bp_denom > 0 else 0.0

    bmi_measured = max(0, total - bmi_counts["unspecified"])
    bmi_denom = bmi_measured if bmi_measured > 0 else total
    bmi_under_pct = round((bmi_counts["underweight"] / bmi_denom) * 100, 1) if bmi_denom > 0 else 0.0
    bmi_norm_pct = round((bmi_counts["normal"] / bmi_denom) * 100, 1) if bmi_denom > 0 else 0.0
    bmi_over_pct = round((bmi_counts["overweight"] / bmi_denom) * 100, 1) if bmi_denom > 0 else 0.0

    dental_caries_pct = round((dental_stats["caries_identified"] / total) * 100, 1) if total > 0 else 0.0
    vision_def_count = vision_stats["refraction_deficit"] + vision_stats["cataract_suspect"]
    vision_deficit_pct = round((vision_def_count / total) * 100, 1) if total > 0 else 0.0
    atr_flagged_pct = round((atr_flagged / atr_recorded) * 100, 1) if atr_recorded > 0 else 0.0
    pallor_positive_pct = round((pallor_stats["pallor_positive"] / total) * 100, 1) if total > 0 else 0.0

    avg_age = round(sum(valid_ages) / len(valid_ages), 1) if valid_ages else 0.0
    review_rate = round((reviewed / total) * 100, 1) if total > 0 else 0.0
    sorted_daily = [{"date": k, "count": v} for k, v in sorted(daily_counts.items())]

    return {
        "camp_id": camp_id,
        "total_patients": total,
        "reviewed": reviewed,
        "needs_review": needs_review,
        "failed": failed,
        "review_rate_pct": review_rate,
        "avg_age": avg_age,
        "abnormal_bp_count": bp_htn_count,
        "bp_normal_pct": bp_normal_pct,
        "bp_prehypertension_pct": bp_pre_pct,
        "bp_hypertension_pct": bp_htn_pct,
        "bmi_underweight_pct": bmi_under_pct,
        "bmi_normal_pct": bmi_norm_pct,
        "bmi_overweight_pct": bmi_over_pct,
        "bmi_distribution": bmi_counts,
        "atr_recorded_count": atr_recorded,
        "atr_flagged_count": atr_flagged,
        "atr_flagged_pct": atr_flagged_pct,
        "dental_caries_pct": dental_caries_pct,
        "vision_deficit_pct": vision_deficit_pct,
        "pallor_positive_pct": pallor_positive_pct,
        "bp_measured_count": bp_measured,
        "bmi_measured_count": bmi_measured,
        "gender_distribution": gender_map,
        "age_distribution": age_groups,
        "bp_classification": bp_classes,
        "vision_screening": vision_stats,
        "dental_screening": dental_stats,
        "pallor_indicators": pallor_stats,
        "referral_breakdown": referral_counts,
        "triage_distribution": {
            "reviewed": reviewed,
            "needs_review": needs_review,
            "failed": failed,
        },
        "daily_volume": sorted_daily,
    }
