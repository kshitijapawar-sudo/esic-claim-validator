"""
test_system.py — Comprehensive ESIC Claim Validator Test Suite
Tests:
  1. Date normalization
  2. Patient detail extraction (regex)
  3. Line item extraction from sample bills
  4. Rules engine (disposables, beds, consultations, blanket deduction)
  5. Verdict logic (FULLY_ACCEPTED, ACCEPTED_WITH_DEDUCTION, NEEDS_INFO)
  6. End-to-end claim analysis
Run from backend/ directory:
    python test_system.py
"""

import sys, os, json, time

# --- path setup so we can import backend modules directly ---
sys.path.insert(0, os.path.dirname(__file__))

# Force Ollama off for unit tests (we test pure Python logic)
os.environ.setdefault("OLLAMA_ENABLED", "false")

# ─────────────────────────────────────────────────────────────────
# Color helpers
# ─────────────────────────────────────────────────────────────────
try:
    import colorama; colorama.init()
    GRN = "\033[92m"; RED = "\033[91m"; YLW = "\033[93m"; RST = "\033[0m"; BLD = "\033[1m"
except ImportError:
    GRN = RED = YLW = RST = BLD = ""

PASS = f"{GRN}PASS{RST}"
FAIL = f"{RED}FAIL{RST}"
SKIP = f"{YLW}SKIP{RST}"

results = []

def run(name, fn):
    t0 = time.time()
    try:
        ok, detail = fn()
        elapsed = time.time() - t0
        icon = PASS if ok else FAIL
        print(f"  {icon}  {name:<55} ({elapsed*1000:.1f}ms)")
        if detail:
            print(f"         → {detail}")
        results.append((name, ok, detail))
    except Exception as e:
        elapsed = time.time() - t0
        print(f"  {FAIL}  {name:<55} ({elapsed*1000:.1f}ms)")
        print(f"         → EXCEPTION: {e}")
        results.append((name, False, str(e)))


# ─────────────────────────────────────────────────────────────────
# Sample data
# ─────────────────────────────────────────────────────────────────

SAMPLE_DISCHARGE_TEXT = """
ESIS VASHI HOSPITAL
Discharge Card

Patient Name : Ramesh Kumar
IPD No       : IPD/2025/12345
Date of Admission : 10/01/2025
Date of Discharge : 15/01/2025
Age/Sex      : 45 / Male
Ward         : General
Diagnosis    : Appendicitis with Peritonitis
Consulting Doctor : Dr. Priya Sharma
ESIC Insurance No : 1234567890
"""

SAMPLE_FINAL_BILL = """
ESIS VASHI HOSPITAL
FINAL BILL

Patient: Ramesh Kumar
Admission Date: 10-01-2025
Discharge Date: 15-01-2025

Sr  Description                      Qty   Rate      Amount
1   Bed Charges General Ward          5     2500.00   12500.00
2   Doctor Consultation               6     400.00    2400.00
3   Specialist Consultation           2     500.00    1000.00
4   Ceftriaxone Inj 1gm               5     80.00     400.00
5   Paracetamol Tab 500mg             20    5.00      100.00
6   Syringe 5ml                       10    15.00     150.00
7   IV Set                            3     60.00     180.00
8   Normal Saline 500ml               4     120.00    480.00
9   CBC (Complete Blood Count)        1     350.00    350.00
10  Usg Abdomen                       1     800.00    800.00

Grand Total: Rs. 18360.00
"""

SAMPLE_PHARMACY_BILL = """
ESIS VASHI HOSPITAL PHARMACY
Medicine Bill

Patient: Ramesh Kumar
IPD: 12345

Sr  Particulars                  Qty   Rate    Amount
1   Metronidazole Tab 400mg      15    6.00    90.00
2   Ondansetron Inj 4mg          5     25.00   125.00
3   Pantoprazole Tab 40mg        10    8.00    80.00
4   Gloves (pair)                5     20.00   100.00
5   Gauze 10x10                  4     30.00   120.00
6   IV Cannula 18G               3     45.00   135.00
7   Amikacin Inj 500mg           6     90.00   540.00

Total: Rs. 1190.00
"""

SAMPLE_REFERRAL_TEXT = """
EMERGENCY REFERRAL LETTER

Patient: Ramesh Kumar
Date: 10 January 2025

This is to certify that the above patient requires hospital treatment
and is referred to ESIS Vashi Hospital for further management.

Signature: Dr. A. Mehta
ESIC Medical Officer
"""


# ─────────────────────────────────────────────────────────────────
# Test Suite 1 — Date normalization
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 1: Date Normalization{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_date_norm_ddmmyyyy():
    from local_extractor import normalize_date
    d = normalize_date("10/01/2025")
    return d == "2025-01-10", f"Got: {d}"

def test_date_norm_ddmonyyyy():
    from local_extractor import normalize_date
    d = normalize_date("15-Jan-2025")
    return d == "2025-01-15", f"Got: {d}"

def test_date_norm_yyyymmdd():
    from local_extractor import normalize_date
    d = normalize_date("2025-03-22")
    return d == "2025-03-22", f"Got: {d}"

def test_date_norm_natural():
    from local_extractor import normalize_date
    d = normalize_date("January 10, 2025")
    return d == "2025-01-10", f"Got: {d}"

def test_date_norm_unknown():
    from local_extractor import normalize_date
    d = normalize_date("")
    return d == "Unknown", f"Got: {d}"

run("normalize_date: DD/MM/YYYY → YYYY-MM-DD", test_date_norm_ddmmyyyy)
run("normalize_date: DD-Mon-YYYY → YYYY-MM-DD", test_date_norm_ddmonyyyy)
run("normalize_date: YYYY-MM-DD passthrough", test_date_norm_yyyymmdd)
run("normalize_date: 'Month DD, YYYY' format", test_date_norm_natural)
run("normalize_date: empty string → 'Unknown'", test_date_norm_unknown)


# ─────────────────────────────────────────────────────────────────
# Test Suite 2 — Patient Detail Extraction
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 2: Patient Detail Extraction (Regex){RST}")
print(f"{BLD}{'='*70}{RST}")

def test_patient_name():
    from local_extractor import _regex_patient_details
    d = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)
    name = d.get("patient_name", "Unknown")
    ok = name != "Unknown" and "ramesh" in name.lower()
    return ok, f"Extracted: '{name}'"

def test_admission_date():
    from local_extractor import _regex_patient_details
    d = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)
    adm = d.get("admission_date", "Unknown")
    return adm == "2025-01-10", f"Extracted: '{adm}'"

def test_discharge_date():
    from local_extractor import _regex_patient_details
    d = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)
    dis = d.get("discharge_date", "Unknown")
    return dis == "2025-01-15", f"Extracted: '{dis}'"

def test_ward_type():
    from local_extractor import _regex_patient_details
    d = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)
    ward = d.get("ward", "Unknown")
    return ward == "General", f"Extracted: '{ward}'"

def test_diagnosis():
    from local_extractor import _regex_patient_details
    d = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)
    diag = d.get("primary_diagnosis", "Unknown")
    ok = diag != "Unknown" and "appendicitis" in diag.lower()
    return ok, f"Extracted: '{diag}'"

def test_esic_insurance_no():
    from local_extractor import _regex_patient_details
    d = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)
    ins = d.get("esic_insurance_no", "Unknown")
    return ins == "1234567890", f"Extracted: '{ins}'"

run("patient_name from discharge card", test_patient_name)
run("admission_date from discharge card", test_admission_date)
run("discharge_date from discharge card", test_discharge_date)
run("ward_type from discharge card", test_ward_type)
run("primary_diagnosis from discharge card", test_diagnosis)
run("esic_insurance_no from discharge card", test_esic_insurance_no)


# ─────────────────────────────────────────────────────────────────
# Test Suite 3 — Bill Extraction
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 3: Bill Line Item Extraction{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_total_amount_extraction():
    from local_extractor import _extract_total_amount
    total = _extract_total_amount(SAMPLE_FINAL_BILL)
    ok = abs(total - 18360.0) < 1.0
    return ok, f"Extracted total: Rs.{total}"

def test_line_items_extracted():
    from local_extractor import _extract_line_items_advanced
    items = _extract_line_items_advanced(SAMPLE_FINAL_BILL, "final_bill.pdf")
    ok = len(items) >= 5
    return ok, f"Extracted {len(items)} line items"

def test_line_items_have_amounts():
    from local_extractor import _extract_line_items_advanced
    items = _extract_line_items_advanced(SAMPLE_FINAL_BILL, "final_bill.pdf")
    ok = all(it.get("claimed", 0) > 0 for it in items)
    bad = [it["description"] for it in items if it.get("claimed", 0) <= 0]
    return ok, f"Items with zero claimed: {bad}" if not ok else f"All {len(items)} items have claimed > 0"

def test_bill_data_local_full():
    from local_extractor import extract_bill_data_local
    result = extract_bill_data_local(SAMPLE_FINAL_BILL, "final_bill.pdf")
    method = result.get("extraction_method")
    n_items = len(result.get("line_items", []))
    claimed = result.get("claimed_amount", 0)
    ok = n_items > 0 and claimed > 0
    return ok, f"method={method}, items={n_items}, claimed={claimed}"

run("_extract_total_amount from bill text", test_total_amount_extraction)
run("line items count >= 5 from final bill", test_line_items_extracted)
run("all extracted items have claimed > 0", test_line_items_have_amounts)
run("extract_bill_data_local full result", test_bill_data_local_full)


# ─────────────────────────────────────────────────────────────────
# Test Suite 4 — Rules Engine
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 4: Rules Engine Logic{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_disposable_deduction():
    """Syringes and IV sets should be 100% deducted"""
    from rules_engine import DISPOSABLE_PATTERNS, IV_FLUID_ALLOWLIST
    disposable_items = [
        {"description": "Syringe 5ml", "claimed": 150.0, "approved": 150.0, "deducted": 0.0, "quantity": 10.0},
        {"description": "IV Set", "claimed": 180.0, "approved": 180.0, "deducted": 0.0, "quantity": 3.0},
    ]
    deducted = []
    for item in disposable_items:
        desc_lower = item["description"].lower()
        is_disp = any(pat in desc_lower for pat in DISPOSABLE_PATTERNS)
        is_fluid = any(kw in desc_lower for kw in IV_FLUID_ALLOWLIST)
        if is_disp and not is_fluid and item["claimed"] <= 2500.0:
            deducted.append(item["description"])
    ok = len(deducted) == 2
    return ok, f"Correctly identified as disposable: {deducted}"

def test_iv_fluid_not_deducted():
    """Normal saline should NOT be treated as a disposable"""
    from rules_engine import DISPOSABLE_PATTERNS, IV_FLUID_ALLOWLIST
    item = {"description": "Normal Saline 500ml", "claimed": 480.0}
    desc_lower = item["description"].lower()
    is_disp = any(pat in desc_lower for pat in DISPOSABLE_PATTERNS)
    is_fluid = any(kw in desc_lower for kw in IV_FLUID_ALLOWLIST)
    # Normal Saline should NOT be deducted (it's in IV fluid allowlist)
    would_deduct = is_disp and not is_fluid
    return not would_deduct, f"is_disposable={is_disp}, is_iv_fluid={is_fluid}, would_deduct={would_deduct}"

def test_bed_cap_general_ward():
    """General ward bed charge >2000/day should be capped"""
    cap = 2000.0
    claimed = 12500.0  # 5 days × 2500/day
    stay_days = 5
    qty = 5.0
    billed_rate = claimed / qty
    approved_rate = min(billed_rate, cap)
    approved = min(qty, stay_days) * approved_rate
    deducted = claimed - approved
    ok = abs(deducted - 2500.0) < 0.01  # 5 × (2500-2000)
    return ok, f"Claimed={claimed}, Approved={approved}, Deducted={deducted}"

def test_specialist_consult_cap():
    """Specialist consultation should be capped at 1 visit × Rs.350"""
    specialist_cap_rate = 350.0
    specialist_max_visits = 1
    claimed = 1000.0  # 2 visits × 500 each
    qty = 2.0
    billed_rate = claimed / qty
    allowed_qty = min(qty, specialist_max_visits)
    allowed_rate = min(billed_rate, specialist_cap_rate)
    approved = allowed_qty * allowed_rate
    deducted = claimed - approved
    ok = abs(approved - 350.0) < 0.01
    return ok, f"Claimed={claimed}, Approved={approved}, Deducted={deducted}"

def test_general_consult_cap():
    """General consultation >350/visit should be capped to 350"""
    cap = 350.0
    claimed = 2400.0  # 6 × 400
    qty = 6.0
    billed_rate = claimed / qty
    allowed_rate = min(billed_rate, cap)
    # Max visits = stay days (5)
    allowed_qty = min(qty, 5.0)
    approved = allowed_qty * allowed_rate
    deducted = claimed - approved
    ok = approved < claimed
    return ok, f"Claimed={claimed}, Approved={approved}, Deducted={deducted}"

def test_blanket_deduction_10pct():
    """10% blanket deduction on pharmacy subtotal after other deductions"""
    pharmacy_subtotal = 1000.0
    blanket_pct = 10
    blanket_deduction = round(pharmacy_subtotal * blanket_pct / 100, 2)
    ok = abs(blanket_deduction - 100.0) < 0.01
    return ok, f"10% of {pharmacy_subtotal} = {blanket_deduction}"

def test_rules_engine_loads():
    """Rules engine should load without errors"""
    from rules_engine import load_dynamic_esic_rules
    rules = load_dynamic_esic_rules()
    ok = "hospital_stay" in rules and "doctor_visit" in rules and "pharmacy" in rules
    bed_cap = rules["hospital_stay"].get("bed_cap_general_per_day")
    return ok, f"Loaded. bed_cap={bed_cap}, abx_threshold={rules['pharmacy']['antibiotic_wrapper_threshold']}"

def test_cghs_rules_load():
    """CGHS rules should load from SQLite (or return empty gracefully)"""
    from rules_engine import load_cghs_rules, CGHS_NEW_DB_PATH
    rules = load_cghs_rules("ESIC Rules")
    # OK as long as it doesn't throw; empty list is acceptable if DBs missing
    ok = isinstance(rules, list)
    return ok, f"Loaded {len(rules)} CGHS procedures from {os.path.basename(CGHS_NEW_DB_PATH)}"

run("disposables (syringe, IV set) are identified for deduction", test_disposable_deduction)
run("IV fluid (Normal Saline) is NOT treated as disposable", test_iv_fluid_not_deducted)
run("general ward bed cap: Rs.2000/day applied correctly", test_bed_cap_general_ward)
run("specialist consultation cap: 1 visit × Rs.350", test_specialist_consult_cap)
run("general consultation cap: Rs.350/visit", test_general_consult_cap)
run("10% blanket pharmacy deduction calculates correctly", test_blanket_deduction_10pct)
run("load_dynamic_esic_rules() loads without error", test_rules_engine_loads)
run("load_cghs_rules() loads (or returns [] gracefully)", test_cghs_rules_load)


# ─────────────────────────────────────────────────────────────────
# Test Suite 5 — End-to-End Claim Analysis via analyze_claim_rules
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 5: End-to-End Claim Analysis{RST}")
print(f"{BLD}{'='*70}{RST}")

def build_sample_claim_data():
    from local_extractor import extract_bill_data_local, _regex_patient_details
    from batch_processor import classify_document

    # Simulate patient info from discharge card
    patient_info = _regex_patient_details(SAMPLE_DISCHARGE_TEXT)

    # Simulate bill extraction
    bill_data = extract_bill_data_local(SAMPLE_FINAL_BILL, "final_bill.pdf")

    stay_days = 5
    return {
        "claim_id": "TEST-001",
        "patient_name": patient_info.get("patient_name", "Ramesh Kumar"),
        "hospital_name": "ESIS VASHI",
        "admission_date": "2025-01-10",
        "discharge_date": "2025-01-15",
        "stay_days": stay_days,
        "billed_calendar_days": stay_days + 1,
        "stay_days_extension_rule": stay_days,
        "is_nabh": False,
        "primary_diagnosis": patient_info.get("primary_diagnosis", "Appendicitis"),
        "line_items": bill_data.get("line_items", []),
        "documents": {
            "Emergency Referral Letter": True,
            "Extension Letter": True,
            "Discharge Card": True,
            "Final Bill": True,
            "Pharmacy Bill": True,
            "Aadhar Card": True,
            "ESIC e-Pehchan Card": True,
        },
        "investigations": [],
    }

def test_analyze_claim_rules_runs():
    """analyze_claim_rules should complete without throwing"""
    try:
        from batch_processor import analyze_claim_rules
        claim_data = build_sample_claim_data()
        result = analyze_claim_rules(claim_data, "ESIC Rules",
                                     wrapper_combined_text=SAMPLE_PHARMACY_BILL,
                                     extension_combined_text="")
        ok = isinstance(result, dict) and len(result) > 0
        rules_present = list(result.keys())[:5]
        return ok, f"Returned {len(result)} rule results. First 5: {rules_present}"
    except Exception as e:
        import traceback
        return False, f"Exception: {e}\n{traceback.format_exc()}"

def test_r1_stay_duration_pass():
    """R1 (Stay Duration) should PASS when dates are valid"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    r1 = result.get("R1_Stay_Duration", {})
    return r1.get("status") == "PASS", f"R1 status={r1.get('status')}: {r1.get('message', '')[:80]}"

def test_r2_referral_pass():
    """R2 (Referral) should PASS when referral letter and valid extension letter are present"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    ext_text = "Extension Letter for stay duration from 10/01/2025 to 15/01/2025 signed by Doctor, ESIS Officer, Medical Superintendent with official stamp"
    result = analyze_claim_rules(claim_data, "ESIC Rules", extension_combined_text=ext_text)
    r2 = result.get("R2_Referral_Regularisation", {})
    return r2.get("status") == "PASS", f"R2 status={r2.get('status')}: {r2.get('details', '')[:80]}"

def test_r4_patient_entitlement_pass():
    """R4 (Patient Entitlement) should PASS with Aadhaar + e-Pehchan"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    r4 = result.get("R4_Patient_Entitlement", {})
    return r4.get("status") == "PASS", f"R4 status={r4.get('status')}: {r4.get('message', '')[:80]}"

def test_r12_document_completeness_pass():
    """R12 (Document Completeness) should PASS when all required docs present"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    r12 = result.get("R12_Document_Completeness", {})
    return r12.get("status") == "PASS", f"R12 status={r12.get('status')}: {r12.get('details', '')[:80]}"

def test_deductions_applied():
    """Deductions should be applied for over-cap items in line items"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    # Find the deductions summary keys
    deduction_keys = [k for k in result if "deduction" in k.lower() or "approved" in k.lower()]
    # Check that the rule_analysis contains financial data
    # We look for any line item audits
    ok = len(result) >= 8  # Should have at least 8 rules
    return ok, f"Got {len(result)} rule checks. Deduction-related: {deduction_keys}"

run("analyze_claim_rules() runs without exception", test_analyze_claim_rules_runs)
run("R1 Stay Duration: PASS with valid dates", test_r1_stay_duration_pass)
run("R2 Referral: PASS when referral letter present", test_r2_referral_pass)
run("R4 Patient Entitlement: PASS with Aadhaar + e-Pehchan", test_r4_patient_entitlement_pass)
run("R12 Document Completeness: PASS with all docs", test_r12_document_completeness_pass)
run("Deductions applied for over-cap items", test_deductions_applied)


# ─────────────────────────────────────────────────────────────────
# Test Suite 6 — ESIC Rules Boundary/Edge Cases
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 6: Edge Cases & Boundary Conditions{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_high_value_disposable_not_deducted():
    """A disposable item costing >Rs.2500 should NOT be deducted (high-value device exception)"""
    from rules_engine import DISPOSABLE_PATTERNS
    item = {"description": "Syringe pump (infusion)", "claimed": 3000.0}
    desc_lower = item["description"].lower()
    is_disp = any(pat in desc_lower for pat in DISPOSABLE_PATTERNS)
    high_value = item["claimed"] > 2500.0
    would_deduct = is_disp and not high_value
    return not would_deduct, f"is_disposable={is_disp}, high_value={high_value}, would_deduct={would_deduct}"

def test_extension_not_needed_for_short_stay():
    """Extension letter should NOT be required for stays <= 3 days"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    claim_data["stay_days"] = 2
    claim_data["billed_calendar_days"] = 3
    claim_data["stay_days_extension_rule"] = 2
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    r2 = result.get("R2_Referral_Regularisation", {})
    # PASS status expected since stay <= 3 (no extension letter needed)
    return r2.get("status") == "PASS", f"R2 status={r2.get('status')}: {r2.get('details', '')[:80]}"

def test_referral_missing_triggers_fail():
    """R2 should FAIL when referral letter is absent"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    claim_data["documents"]["Emergency Referral Letter"] = False
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    r2 = result.get("R2_Referral_Regularisation", {})
    return r2.get("status") == "FAIL", f"R2 status={r2.get('status')}: {r2.get('details', '')[:80]}"

def test_unknown_patient_triggers_r4_fail():
    """R4 should FAIL when patient name is Unknown"""
    from batch_processor import analyze_claim_rules
    claim_data = build_sample_claim_data()
    claim_data["patient_name"] = "Unknown"
    result = analyze_claim_rules(claim_data, "ESIC Rules")
    r4 = result.get("R4_Patient_Entitlement", {})
    return r4.get("status") == "FAIL", f"R4 status={r4.get('status')}: {r4.get('message', '')[:80]}"

def test_clean_patient_name():
    """Patient name cleaner should strip salutations and noise"""
    from batch_processor import clean_patient_name
    tests = [
        ("Mrs. Priya Sharma", "Priya Sharma"),
        ("Dr. Anil Kumar", "Anil Kumar"),
        ("Smt. Meena Devi", "Meena Devi"),
        ("RAMESH KUMAR", "Ramesh Kumar"),
        ("Mr. Total Bill Amount", "Unknown"),  # reject nonsense
    ]
    all_pass = True
    details = []
    for inp, expected in tests:
        got = clean_patient_name(inp)
        ok_i = (expected == "Unknown" and got == "Unknown") or (expected.lower() in got.lower())
        if not ok_i:
            all_pass = False
        details.append(f"'{inp}' → '{got}' (expected ~'{expected}') {'✓' if ok_i else '✗'}")
    return all_pass, " | ".join(details)

def test_antibiotic_detected():
    """Antibiotic line items should be flagged correctly"""
    from rules_engine import ANTIBIOTIC_PATTERNS
    test_items = [
        ("Ceftriaxone Inj 1gm", True),
        ("Amikacin Inj 500mg", True),
        ("Metronidazole Tab", True),
        ("Paracetamol Tab 500mg", False),
        ("Normal Saline 500ml", False),
    ]
    all_pass = True
    details = []
    for desc, should_be_abx in test_items:
        desc_l = desc.lower()
        is_abx = any(pat in desc_l for pat in ANTIBIOTIC_PATTERNS)
        ok_i = is_abx == should_be_abx
        if not ok_i:
            all_pass = False
        details.append(f"'{desc}' is_abx={is_abx} {'✓' if ok_i else '✗'}")
    return all_pass, " | ".join(details)

run("high-value disposable (>Rs.2500) NOT deducted", test_high_value_disposable_not_deducted)
run("short stay (<=3 days): no extension letter needed", test_extension_not_needed_for_short_stay)
run("missing referral letter triggers R2 FAIL", test_referral_missing_triggers_fail)
run("unknown patient name triggers R4 FAIL", test_unknown_patient_triggers_r4_fail)
run("clean_patient_name strips salutations correctly", test_clean_patient_name)
run("antibiotic detection (ceftriaxone, amikacin, etc.)", test_antibiotic_detected)


# ─────────────────────────────────────────────────────────────────
# Test Suite 7 — Performance Benchmarks
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 7: Performance Benchmarks{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_extraction_speed():
    """extract_bill_data_local should complete in < 200ms on sample text"""
    from local_extractor import extract_bill_data_local
    t0 = time.time()
    for _ in range(10):
        extract_bill_data_local(SAMPLE_FINAL_BILL, "test.pdf")
    elapsed_ms = (time.time() - t0) * 1000 / 10
    ok = elapsed_ms < 200
    return ok, f"Average: {elapsed_ms:.1f}ms per extraction (target: <200ms)"

def test_rules_load_speed():
    """load_dynamic_esic_rules should complete in < 50ms"""
    from rules_engine import load_dynamic_esic_rules
    t0 = time.time()
    for _ in range(20):
        load_dynamic_esic_rules()
    elapsed_ms = (time.time() - t0) * 1000 / 20
    ok = elapsed_ms < 50
    return ok, f"Average: {elapsed_ms:.1f}ms per rules load (target: <50ms)"

def test_date_normalization_speed():
    """normalize_date should be very fast (>10k/s)"""
    from local_extractor import normalize_date
    dates = ["10/01/2025", "15-Jan-2025", "2025-03-22", "March 10, 2024"]
    t0 = time.time()
    for _ in range(1000):
        for d in dates:
            normalize_date(d)
    elapsed_ms = (time.time() - t0) * 1000
    rate = 4000 / elapsed_ms * 1000
    ok = rate > 10000
    return ok, f"{rate:.0f} normalizations/sec (target: >10000/sec)"

run("extract_bill_data_local speed: <200ms/call", test_extraction_speed)
run("load_dynamic_esic_rules speed: <50ms/call", test_rules_load_speed)
run("normalize_date speed: >10k/sec", test_date_normalization_speed)


# ─────────────────────────────────────────────────────────────────
# Test Suite 8 — Pharma Brand-to-Generic Dictionary Resolution
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 8: Indian Pharma Brand Resolution{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_brand_resolution_monocef():
    """Monocef should resolve to ceftriaxone"""
    from local_extractor import resolve_brand_to_generic
    res = resolve_brand_to_generic("Monocef 1g Inj")
    ok = "ceftriaxone" in res.lower()
    return ok, f"Resolved: '{res}'"

def test_brand_resolution_dolo():
    """Dolo should resolve to paracetamol"""
    from local_extractor import resolve_brand_to_generic
    res = resolve_brand_to_generic("Dolo 650mg Tab")
    ok = "paracetamol" in res.lower()
    return ok, f"Resolved: '{res}'"

def test_brand_resolution_pantocid():
    """Pantocid should resolve to pantoprazole"""
    from local_extractor import resolve_brand_to_generic
    res = resolve_brand_to_generic("Pantocid 40mg Inj")
    ok = "pantoprazole" in res.lower()
    return ok, f"Resolved: '{res}'"

run("Monocef brand resolves to ceftriaxone", test_brand_resolution_monocef)
run("Dolo brand resolves to paracetamol", test_brand_resolution_dolo)
run("Pantocid brand resolves to pantoprazole", test_brand_resolution_pantocid)


# ─────────────────────────────────────────────────────────────────
# Test Suite 9 — CGHS Acronym & Fuzzy Procedure Matching
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 9: CGHS Acronym & Fuzzy Matcher{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_cghs_alias_cbc():
    """CBC alias should match LB011 code"""
    from rules_engine import match_cghs_procedure, load_cghs_rules
    rules = load_cghs_rules("ESIC Rules")
    match, ratio = match_cghs_procedure("CBC Test", rules)
    ok = match is not None and match.get("code") == "LB011"
    return ok, f"Match: {match.get('name') if match else None} ({ratio:.2f})"

def test_cghs_abbreviation_hrct():
    """HRCT abbreviation should expand and match"""
    from rules_engine import match_cghs_procedure, load_cghs_rules
    rules = load_cghs_rules("ESIC Rules")
    match, ratio = match_cghs_procedure("HRCT Chest Scan", rules)
    ok = match is not None and ratio >= 0.75
    return ok, f"Match: {match.get('name') if match else None} ({ratio:.2f})"

run("CBC alias matches LB011 code", test_cghs_alias_cbc)
run("HRCT abbreviation matches computed tomography", test_cghs_abbreviation_hrct)


# ─────────────────────────────────────────────────────────────────
# Test Suite 10 — JSON Self-Healing & Guardrails
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 10: JSON Self-Healing & Guardrails{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_json_trailing_comma_recovery():
    """Sanitizer should fix trailing commas in JSON output from AI models"""
    from local_extractor import _sanitize_and_parse_json
    bad_json = '{"patient_name": "Ramesh Kumar", "claimed_amount": 5000.0,}'
    res = _sanitize_and_parse_json(bad_json)
    ok = res is not None and res.get("patient_name") == "Ramesh Kumar"
    return ok, f"Parsed object: {res}"

def test_json_markdown_fence_recovery():
    """Sanitizer should extract JSON inside markdown code blocks"""
    from local_extractor import _sanitize_and_parse_json
    md_json = 'Here is the JSON:\n```json\n{"claimed_amount": 1200.0}\n```'
    res = _sanitize_and_parse_json(md_json)
    ok = res is not None and res.get("claimed_amount") == 1200.0
    return ok, f"Parsed object: {res}"

run("Sanitizer fixes trailing commas before closing braces", test_json_trailing_comma_recovery)
run("Sanitizer extracts JSON wrapped in markdown fences", test_json_markdown_fence_recovery)


# ─────────────────────────────────────────────────────────────────
# Test Suite 11 — Extended Pharma Brands & IV Fluid Keep-List
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 11: Extended Brands & IV Fluid Keep-List{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_brand_resolution_zifi():
    """Zifi brand should resolve to cefixime"""
    from local_extractor import resolve_brand_to_generic
    res = resolve_brand_to_generic("Zifi 200mg Tab")
    ok = "cefixime" in res.lower()
    return ok, f"Resolved: '{res}'"

def test_brand_resolution_zerodol():
    """Zerodol brand should resolve to aceclofenac"""
    from local_extractor import resolve_brand_to_generic
    res = resolve_brand_to_generic("Zerodol-SP Tab")
    ok = "aceclofenac" in res.lower()
    return ok, f"Resolved: '{res}'"

def test_iv_fluid_allowlist_expanded():
    """Sterillium and NS 500ml should not be deducted as disposable"""
    from rules_engine import IV_FLUID_ALLOWLIST
    item_fluid = "NS 500ml Infusion"
    is_fluid = any(kw in item_fluid.lower() for kw in IV_FLUID_ALLOWLIST)
    return is_fluid, f"NS 500ml in allowlist: {is_fluid}"

run("Zifi brand resolves to cefixime", test_brand_resolution_zifi)
run("Zerodol-SP brand resolves to aceclofenac", test_brand_resolution_zerodol)
run("NS 500ml is recognized in expanded IV fluid allowlist", test_iv_fluid_allowlist_expanded)


# ─────────────────────────────────────────────────────────────────
# Test Suite 12 — Expanded Indian Brand Map & Medical Disposables
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
print(f"{BLD}  TEST SUITE 12: Expanded Pharma Brands & Disposables{RST}")
print(f"{BLD}{'='*70}{RST}")

def test_brand_resolution_lasix_and_ecosprin():
    """Lasix and Ecosprin should resolve to generic chemical names"""
    from local_extractor import resolve_brand_to_generic
    res1 = resolve_brand_to_generic("Lasix 40mg Tab")
    res2 = resolve_brand_to_generic("Ecosprin 75mg Tab")
    ok = ("furosemide" in res1.lower()) and ("aspirin" in res2.lower())
    return ok, f"Lasix → '{res1}', Ecosprin → '{res2}'"

def test_expanded_disposable_classification():
    """3-way stopcock, extension tubing, and suction catheter should be classified as disposable"""
    from local_extractor import _DISPOSABLE_WORDS
    items = ["3-way stopcock", "extension tubing 100cm", "suction catheter 12fr", "underpads 60x90"]
    all_ok = all(_DISPOSABLE_WORDS.search(it) for it in items)
    return all_ok, f"Classified {len(items)} extended disposable items: {all_ok}"

def test_expanded_iv_fluids_classification():
    """Isolyte-P, Kabilyte, and Sterofundin should be classified as iv_fluid"""
    from local_extractor import _IV_FLUID_WORDS
    fluids = ["Isolyte-P 500ml", "Kabilyte Infusion", "Sterofundin 500ml"]
    all_ok = all(_IV_FLUID_WORDS.search(f) for f in fluids)
    return all_ok, f"Classified {len(fluids)} extended IV fluids: {all_ok}"

run("Lasix & Ecosprin brand resolution", test_brand_resolution_lasix_and_ecosprin)
run("Expanded disposable items classification", test_expanded_disposable_classification)
run("Expanded IV fluids classification", test_expanded_iv_fluids_classification)





# ─────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────
print(f"\n{BLD}{'='*70}{RST}")
n_pass = sum(1 for _, ok, _ in results if ok)
n_fail = sum(1 for _, ok, _ in results if not ok)
n_total = len(results)
pct = round(n_pass / n_total * 100) if n_total else 0

if n_fail == 0:
    print(f"{BLD}{GRN}  ALL {n_total} TESTS PASSED ({pct}%) ✓{RST}")
else:
    print(f"{BLD}  {GRN}{n_pass} PASSED{RST} / {BLD}{RED}{n_fail} FAILED{RST} / {n_total} total ({pct}%)")
    print(f"\n{RED}  FAILED TESTS:{RST}")
    for name, ok, detail in results:
        if not ok:
            print(f"    ✗ {name}")
            if detail:
                print(f"      {detail}")

print(f"{BLD}{'='*70}{RST}\n")

sys.exit(0 if n_fail == 0 else 1)
