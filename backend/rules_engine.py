ESIC_RULES = {
    "hospital_stay": {
        "max_days_without_extension"  : 3,
        "round_up_after_hours"        : 6,
        "bed_cap_general_per_day"     : 1500,   # Updated to match reference: Rs 1500/day
        "icu_bed_cap_no_gst"          : 4590,   # Updated to match reference: Rs 4590/day
        "hdu_bed_cap_per_day"         : 2295,   # HDU = half of ICU
    },
    "doctor_visit": {
        "general_consultation_rate"   : 350,
        "general_max_visits_per_day"  : 2,
        "specialist_rate"             : 350,
        "specialist_max_visits_stay"  : 1,
    },
    "pharmacy": {
        "antibiotic_wrapper_threshold"     : 750,          # Updated to match reference: Rs 750
        "antibiotic_wrapper_effective_from": "2024-01-01", # Updated to match reference: 2024-01-01
        "blanket_pharmacy_deduction_pct"   : 10,
        "nppa_gst_on_ceiling_pct"          : 12,
        "high_value_device_threshold"      : 2500,         # > Rs 2500 disposable is kept
    },
    "service_charges": {
        "ROOM_CHARGES_GENERAL_WARD" : 2000,
        "ROOM_CHARGES_SEMI_PRIVATE" : 2000,
        "ROOM_CHARGES_PRIVATE"      : 2000,
        "NURSING_CHARGES"           : 500,
        "DIETITIAN_CHARGES"         : 200,
        "PHYSIOTHERAPY_SESSION"     : 300,
        "OPD_CONSULTATION"          : 350,
        "SPECIALIST_CONSULTATION"   : 350,
        "EMERGENCY_CONSULTATION"    : 500,
    }
}

# ── Expanded Disposables List (spec PART 1 Rule 3.i + config.py) ───────────────
# Every item here will be deducted from pharmacy bills unless:
#   (a) its line total exceeds HIGH_VALUE_DEVICE_THRESHOLD (Rs 2500), OR
#   (b) it matches the IV_FLUID_ALLOWLIST
DISPOSABLE_PATTERNS = [
    # Syringes / needles
    "syringe",
    "needle",
    # Cannulas / IV access
    "iv cannula",
    "venflon",
    "cannula",
    "canula",
    "threeway",
    "fixter",
    "fixator",
    # IV administration sets
    "iv set",
    "infusion set",
    "three way",
    "stopcock",
    "extension tubing",
    # Urinary
    "urine bag",
    "urobag",
    "foley catheter",
    "catheter tip",
    "catheter",
    "suction catheter",
    "suction tube",
    "oxygen mask",
    "nebulizer mask",
    "nebulizer kit",
    # Drainage / chest
    "chest tube",
    "chest drain",
    "drain set",
    # NG / feeding tubes
    "nasogastric tube",
    "ng tube",
    "ryle's tube",
    "ryles tube",
    "feeding tube",
    # Wound care / dressings
    "gauze",
    "bandage",
    "spirit",
    "cotton",
    "dressing bag",
    "dressing",
    # PPE / procedure supplies
    "gloves",
    "glove",
    "mask",
    "cap surgical",
    "surgical cap",
    "shoe cover",
    "apron",
    "drawsheet",
    "underpads",
    # Monitoring probes
    "pulse oximeter probe",
    "electrode",
    "bp cuff",
    # Razors / blades
    "razor blade",
    "shaving blade",
    "razor",
    # Colostomy / stoma
    "colostomy bag",
    # Diaper / pad
    "diaper",
    # Additional disposables
    "3-way",
    "tegaderm",
    "spirometer",
    "infusion pump cassette",
    "veneport",
]

# ── IV Fluids Keep-List (spec PART 1 Rule 3.i + config.py) ────────────────────
# Items matching any of these strings must NEVER be deducted, even if
# their name also contains "IV SET" or similar disposable keywords.
# Exception: the "IV SET" line itself, if it appears as a SEPARATE line item.
IV_FLUID_ALLOWLIST = [
    "ringer",
    "ringers lactate",
    "ringer's lactate",
    "ringer lactate",
    "lactated ringer",
    "ringer's solution",
    "hartmann",
    "dns",
    "dextrose normal saline",
    "normal saline",
    "ns 0.9",
    "ns 100ml",
    "ns 500ml",
    "rl 500ml",
    "d5",
    "d5w",
    "d10",
    "d10w",
    "d25",
    "d25w",
    "dextrose",
    "isolyte",
    "isolyte-p",
    "isolyte-m",
    "kabilyte",
    "sterofundin",
    "maintelyte",
    "haemaccel",
    "gelofusine",
    "manitol",
    "mannitol",
    "voluven",
    "albumin",
    "human albumin",
    "sterillium",
]

# ── Antibiotic Patterns (spec PART 1 Rule 3.ii) ───────────────────────────────
# Wrapper check is applied ONLY to items that match one of these patterns
# AND whose line total > Rs 750 AND admission_date >= 2022-01-01.
ANTIBIOTIC_PATTERNS = [
    # Generic keywords
    "antibiotic",
    "cephalosporin",
    "penicillin",
    "carbapenem",
    "fluoroquinolone",
    # Common dose forms (injection = high-cost antibiotic indicator)
    # NOTE: "inj" and "injection" are broad; they help catch IV antibiotics.
    # They are only applied AFTER the line already matches another antibiotic name below.
    # We keep them here for the combined-keyword check in batch_processor.py.
    # Aminoglycosides
    "amikacin",
    "gentamicin",
    "tobramycin",
    # Penicillins
    "amoxicillin",
    "ampicillin",
    "piperacillin",
    "tazobactam",
    "piptaz",
    "piptonal",
    # Cephalosporins
    "ceftriaxone",
    "monocef",
    "cefuroxime",
    "ceftum",
    "zinacef",
    "supacef",
    "cefepime",
    "cefpodoxime",
    "cefoprox",
    "cefoperazone",
    "cefixime",
    "cefadroxil",
    "cefazolin",
    "cefotaxime",
    "ceftazidime",
    # Carbapenems
    "meropenem",
    "imipenem",
    "ertapenem",
    "doripenem",
    # Quinolones / Fluoroquinolones
    "ciprofloxacin",
    "levofloxacin",
    "levoflox",
    "ofloxacin",
    "moxifloxacin",
    # Macrolides
    "azithromycin",
    "clarithromycin",
    "erythromycin",
    # Tetracyclines
    "doxycycline",
    "tetracycline",
    # Nitroimidazoles
    "metronidazole",
    # Sulphonamides
    "cotrimoxazole",
    "trimethoprim",
    # Glycopeptides
    "vancomycin",
    "teicoplanin",
    # Polymyxins
    "polymyxin",
    "colistin",
    # Lincosamides
    "clindamycin",
    # Oxazolidinones
    "linezolid",
    # Sulbactam combos
    "sulbactam",
    "bactum",
    # Others
    "aztreonam",
    "fosfomycin",
    "daptomycin",
    "tigecycline",
    "cefoprox",
    "zobapime",
    "ui"
]


import json

def load_dynamic_esic_rules() -> dict:
    """Loads ESIC rules from esic_rules.json, falling back to ESIC_RULES."""
    import copy
    rules = copy.deepcopy(ESIC_RULES)
    
    config_file = _find_config_file("esic_rules.json")
    if os.path.exists(config_file):
        try:
            with open(config_file, encoding="utf-8") as f:
                data = json.load(f)
                
            # Map esic_rules.json structure back to rules dict
            if "stay" in data:
                s = data["stay"]
                if "max_days_without_extension" in s:
                    rules["hospital_stay"]["max_days_without_extension"] = int(s["max_days_without_extension"])
                if "round_up_partial_day_after_hours" in s:
                    rules["hospital_stay"]["round_up_after_hours"] = int(s["round_up_partial_day_after_hours"])
                    
            if "bed_charges" in data:
                b = data["bed_charges"]
                if "flat_cap_per_day_inr" in b:
                    rules["hospital_stay"]["bed_cap_general_per_day"] = int(b["flat_cap_per_day_inr"])
                if "icu_cap_per_day_inr" in b:
                    rules["hospital_stay"]["icu_bed_cap_no_gst"] = int(b["icu_cap_per_day_inr"])
                    
            if "doctor_visits" in data:
                dv = data["doctor_visits"]
                if "general_consultation" in dv:
                    gc = dv["general_consultation"]
                    if "rate_per_visit_inr" in gc:
                        rules["doctor_visit"]["general_consultation_rate"] = int(gc["rate_per_visit_inr"])
                    if "max_visits_per_day" in gc:
                        rules["doctor_visit"]["general_max_visits_per_day"] = int(gc["max_visits_per_day"])
                if "specialist_consultation" in dv:
                    sc = dv["specialist_consultation"]
                    if "rate_per_visit_inr" in sc:
                        rules["doctor_visit"]["specialist_rate"] = int(sc["rate_per_visit_inr"])
                    if "max_visits_total" in sc:
                        rules["doctor_visit"]["specialist_max_visits_stay"] = int(sc["max_visits_total"])
                        
            if "pharmacy" in data:
                ph = data["pharmacy"]
                if "antibiotic_wrapper_threshold_inr" in ph:
                    rules["pharmacy"]["antibiotic_wrapper_threshold"] = int(ph["antibiotic_wrapper_threshold_inr"])
                if "antibiotic_wrapper_effective_from" in ph:
                    rules["pharmacy"]["antibiotic_wrapper_effective_from"] = str(ph["antibiotic_wrapper_effective_from"])
                if "disposable_unit_price_keep_above_inr" in ph:
                    rules["pharmacy"]["high_value_device_threshold"] = int(ph["disposable_unit_price_keep_above_inr"])
                if "blanket_deduction_pct" in ph:
                    rules["pharmacy"]["blanket_pharmacy_deduction_pct"] = int(ph["blanket_deduction_pct"])
                if "nppa_gst_pct" in ph:
                    rules["pharmacy"]["nppa_gst_on_ceiling_pct"] = int(ph["nppa_gst_pct"])
        except Exception as e:
            print(f"Error loading dynamic ESIC rules: {e}")
            
    return rules

def get_rules_for_set(rule_set: str) -> dict:
    return load_dynamic_esic_rules()


import os
import sqlite3
import re
import difflib

def _find_config_file(filename: str) -> str:
    candidates = [
        os.path.join(os.path.dirname(__file__), "config", filename),
        os.path.join("backend", "config", filename),
        os.path.join("config", filename),
        os.path.join(r"C:\Users\kshit\Downloads\ESICValidator\_internal\bundled_config", filename)
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return os.path.join(os.path.dirname(__file__), "config", filename)

CGHS_NEW_DB_PATH = _find_config_file("cghs_new.sqlite")
CGHS_OLD_DB_PATH = _find_config_file("cghs_old.sqlite")

COMMON_ALIASES = {
    "cbc": "LB011",
    "complete blood count": "LB011",
    "haemogram": "LB011",
    "hemogram": "LB011",
    "urine routine": "LB001",
    "urine exam": "LB001",
    "urine analysis": "LB001",
    "ecg": "CI001",
    "electrocardiogram": "CI001",
    "echo": "RI001",
    "echocardiography": "RI001",
    "usg whole abdomen": "RI020",
    "usg abdomen": "RI020",
    "abdomen usg": "RI020",
    "chest x-ray": "RI034",
    "x-ray chest": "RI034",
    "xray chest": "RI034",
    "chest xray": "RI034",
    "anti hcv": "LB043",
    "hcv": "LB043",
    "australia antigen": "LB042",
    "hbsag": "LB042",
    "bleeding clotting time": "LB019",
    "bleeding & clotting time": "LB019",
    "kidney function tests": "LB122",
    "kidney function test": "LB122",
    "kft": "LB122",
    "renal function tests": "LB122",
    "renal function test": "LB122",
    "rft": "LB122",
    "liver function tests": "LB124",
    "liver function test": "LB124",
    "lft": "LB124"
}

ABBREVIATIONS = {
    "ecg": "electrocardiogram",
    "cbc": "complete blood count",
    "lft": "liver function test",
    "rft": "renal function test",
    "kft": "kidney function test",
    "usg": "ultrasonography",
    "echo": "echocardiography",
    "tmt": "treadmill test",
    "cxr": "chest x-ray",
    "xray": "x-ray",
    "x-ray": "x-ray",
    "mri": "magnetic resonance imaging",
    "ct": "computed tomography",
    "ncct": "non-contrast computed tomography",
    "cect": "contrast enhanced computed tomography",
    "hrct": "high resolution computed tomography",
    "lsc": "laparoscopic",
    "pcnl": "percutaneous nephrolithotomy",
    "turp": "transurethral resection of prostate",
    "tkr": "total knee replacement",
    "thr": "total hip replacement",
    "cabg": "coronary artery bypass graft",
    "ptca": "percutaneous transluminal coronary angioplasty",
    "fnac": "fine needle aspiration cytology",
    "eeg": "electroencephalogram",
    "emg": "electromyography",
    "ncv": "nerve conduction velocity",
    "pft": "pulmonary function test"
}

NOISE_WORDS = ["test", "charges", "fee", "investigation", "routine", "examination", "exam", "rate", "charge", "procedures", "procedure"]

def clean_description(desc: str) -> str:
    desc = desc.lower().strip()
    desc = desc.replace('-', ' ').replace('/', ' ').replace('(', ' ').replace(')', ' ')
    desc = re.sub(r'[^\w\s]', '', desc)
    desc = re.sub(r'\s+', ' ', desc).strip()
    return desc

def get_word_overlap_ratio(sub_phrase: str, full_phrase: str) -> float:
    sub_words = [w for w in sub_phrase.split() if w not in NOISE_WORDS]
    full_words = [w for w in full_phrase.split() if w not in NOISE_WORDS]
    if not sub_words or not full_words:
        return 0.0
    
    matched = 0
    for w in sub_words:
        if re.search(r'\b' + re.escape(w) + r'\b', full_phrase):
            matched += 1
            
    return matched / len(sub_words)

import functools

@functools.lru_cache(maxsize=16)
def load_cghs_rules(rule_set: str) -> list:
    primary_db = CGHS_NEW_DB_PATH if "new" in rule_set.lower() else CGHS_OLD_DB_PATH
    secondary_db = CGHS_OLD_DB_PATH if "new" in rule_set.lower() else CGHS_NEW_DB_PATH
    
    rules_dict = {}
    
    def load_from_db(db_path, is_primary):
        if not os.path.exists(db_path):
            return
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute("""
                SELECT cghs_code, procedure_name, rate_non_nabh_inr, rate_nabh_inr 
                FROM cghs_items 
                WHERE procedure_name IS NOT NULL;
            """)
            for code, name, non_nabh, nabh in cursor.fetchall():
                name_clean = name.strip()
                name_lower = name_clean.lower()
                rate_non = non_nabh or 0.0
                rate_nab = nabh or 0.0
                key = code if (code and code.strip()) else name_lower
                
                if is_primary or key not in rules_dict:
                    rules_dict[key] = {
                        "code": code or "N/A",
                        "name": name_clean,
                        "name_lower": name_lower,
                        "name_cleaned": clean_description(name_lower),
                        "non_nabh": rate_non,
                        "nabh": rate_nab
                    }
            conn.close()
        except Exception as e:
            print(f"Error loading CGHS rules from {db_path}: {e}")

    # Load secondary first, then primary, so primary overwrites/takes precedence
    load_from_db(secondary_db, is_primary=False)
    load_from_db(primary_db, is_primary=True)
    
    return list(rules_dict.values())

def match_cghs_procedure(bill_desc: str, rules: list, threshold: float = 0.8) -> tuple:
    bill_clean = clean_description(bill_desc)
    if not bill_clean:
        return None, 0.0
        
    # Check common aliases first
    for alias, code in COMMON_ALIASES.items():
        if alias in bill_clean:
            for r in rules:
                if r["code"].lower() == code.lower():
                    return r, 1.0
                    
    words = bill_clean.split()
    expanded_words = []
    for w in words:
        if w in ABBREVIATIONS:
            expanded_words.extend(ABBREVIATIONS[w].split())
        else:
            expanded_words.append(w)
    bill_expanded = " ".join(expanded_words)
    
    best_match = None
    best_ratio = 0.0
    
    for r in rules:
        r_name_clean = r.get("name_cleaned") or clean_description(r["name_lower"])
        
        # 1. Exact match (cleaned)
        if bill_clean == r_name_clean or bill_expanded == r_name_clean:
            return r, 1.0
            
        # 2. Word overlap check
        overlap = get_word_overlap_ratio(bill_expanded, r_name_clean)
        if overlap >= 0.75:
            ratio = 0.85 + (overlap * 0.10)
            if ratio > best_ratio:
                best_ratio = ratio
                best_match = r
                
        # 3. Fast C++ Fuzzy matching using RapidFuzz (token sort & set ratio)
        try:
            from rapidfuzz import fuzz
            ratio_fuzzy = max(
                fuzz.ratio(bill_expanded, r_name_clean),
                fuzz.token_sort_ratio(bill_expanded, r_name_clean),
                fuzz.token_set_ratio(bill_expanded, r_name_clean)
            ) / 100.0
        except ImportError:
            ratio_fuzzy = difflib.SequenceMatcher(None, bill_expanded, r_name_clean).ratio()

        if ratio_fuzzy > best_ratio:
            best_ratio = ratio_fuzzy
            best_match = r
            if best_ratio >= 0.95:  # Early exit on near-exact match
                break
            
    if best_ratio >= threshold:
        return best_match, best_ratio
    return None, best_ratio