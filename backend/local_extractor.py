"""
local_extractor.py — Pure-Python + Ollama local AI extractor.

Replaces all Gemini API calls with:
  1. A fast, tuned Python/regex algorithm optimized for Indian hospital bills
  2. Optional Ollama LLM fallback (ornith, qwen2.5, mistral, llama3, etc.)

No internet required. No API keys needed.
"""

import re
import os
import json
import time
import base64
import logging

logger = logging.getLogger("local_extractor")

# ── Ollama config (from .env or defaults) ─────────────────────────────────────
_OLLAMA_ENABLED = os.environ.get("OLLAMA_ENABLED", "false").lower() in ("true", "1", "yes")
_OLLAMA_URL     = os.environ.get("OLLAMA_URL", "http://localhost:11434")
_OLLAMA_MODEL   = os.environ.get("OLLAMA_MODEL", "ornith:latest")

# Shared extraction method tracker
LAST_EXTRACTION_STATUS: dict = {"ok": True, "method": "local_algo", "error": None}

def _record_extraction(ok: bool, method: str = "local_algo", error: str = None):
    LAST_EXTRACTION_STATUS["ok"] = ok
    LAST_EXTRACTION_STATUS["method"] = method
    LAST_EXTRACTION_STATUS["error"] = error


# ── Ollama bridge ─────────────────────────────────────────────────────────────

_VISION_CAPABLE_CACHE = {}

def is_model_vision_capable(model_name: str) -> bool:
    if model_name in _VISION_CAPABLE_CACHE:
        return _VISION_CAPABLE_CACHE[model_name]
    
    # Default heuristics based on model name
    is_vision = any(x in model_name.lower() for x in ("vision", "llava", "bakllava", "moondream", "minicpm", "cogvlm", "mplug"))
    
    try:
        import urllib.request
        import urllib.error
        req = urllib.request.Request(
            f"{_OLLAMA_URL}/api/tags",
            headers={"Content-Type": "application/json"},
            method="GET"
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for m in data.get("models", []):
                if m.get("name") == model_name or m.get("model") == model_name:
                    caps = m.get("capabilities", [])
                    is_vision = "vision" in caps or "vision" in m.get("details", {}).get("families", [])
                    break
    except Exception:
        pass
        
    _VISION_CAPABLE_CACHE[model_name] = is_vision
    return is_vision


def call_ollama(prompt: str, system_instruction: str = None, model: str = None,
                images: list = None) -> str | None:
    """
    Call a locally running Ollama model.
    images: optional list of base64-encoded PNG/JPEG bytes strings (for vision models).
    Returns the model's response text, or None on failure.
    """
    if not _OLLAMA_ENABLED:
        return None

    import urllib.request
    import urllib.error

    model_name = model or _OLLAMA_MODEL
    url = f"{_OLLAMA_URL}/api/generate"

    full_prompt = prompt
    if system_instruction:
        full_prompt = f"{system_instruction}\n\n{prompt}"

    payload = {
        "model": model_name,
        "prompt": full_prompt,
        "stream": False,
        "options": {
            "temperature": 0.0,   # deterministic output
            "num_predict": 4096,
        }
    }

    # Attach images ONLY for vision-capable models
    if images and is_model_vision_capable(model_name):
        payload["images"] = images

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        timeout = 300
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res.get("response", "").strip()
    except Exception as e:
        logger.warning(f"Ollama call failed ({model_name}): {e}")
        return None


def _ollama_extract_json(prompt: str, system_instruction: str,
                         images: list = None) -> dict | None:
    """Call Ollama and parse JSON from response."""
    raw = call_ollama(prompt, system_instruction, images=images)
    if not raw:
        return None
    # Strip markdown fences if any
    cleaned = raw.strip()
    if "```" in cleaned:
        start = cleaned.find("{")
        end = cleaned.rfind("}") + 1
        if start >= 0 and end > start:
            cleaned = cleaned[start:end]
    try:
        return json.loads(cleaned)
    except Exception as e:
        logger.warning(f"Ollama JSON parse failed: {e}")
        # Try to find JSON block
        m = re.search(r'\{[\s\S]+\}', cleaned)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return None


# ── Date normalization ─────────────────────────────────────────────────────────

MONTH_MAP = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
    "january": "01", "february": "02", "march": "03", "april": "04",
    "june": "06", "july": "07", "august": "08", "september": "09",
    "october": "10", "november": "11", "december": "12",
}

def normalize_date(raw: str) -> str:
    """Normalize various date formats to YYYY-MM-DD."""
    if not raw:
        return "Unknown"
    raw = raw.strip().replace("–", "-").replace("—", "-")

    # Try YYYY-MM-DD or YYYY/MM/DD
    m = re.match(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', raw)
    if m:
        return f"{m.group(1)}-{m.group(2).zfill(2)}-{m.group(3).zfill(2)}"

    # Try DD-MM-YYYY or DD/MM/YYYY or DD.MM.YYYY
    m = re.match(r'(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})', raw)
    if m:
        return f"{m.group(3)}-{m.group(2).zfill(2)}-{m.group(1).zfill(2)}"

    # Try DD-Mon-YYYY (e.g. 15-Jan-2024 or 15 Jan 2024)
    m = re.match(r'(\d{1,2})[\s\-/]+([A-Za-z]+)[\s\-/]+(\d{4})', raw)
    if m:
        mon = MONTH_MAP.get(m.group(2).lower()[:3])
        if mon:
            return f"{m.group(3)}-{mon}-{m.group(1).zfill(2)}"

    # Try Mon DD, YYYY
    m = re.match(r'([A-Za-z]+)\s+(\d{1,2})[,\s]+(\d{4})', raw)
    if m:
        mon = MONTH_MAP.get(m.group(1).lower()[:3])
        if mon:
            return f"{m.group(3)}-{mon}-{m.group(2).zfill(2)}"

    return "Unknown"


def fallback_extract_dates(text: str) -> tuple:
    """Extract admission and discharge dates from OCR text."""
    adm_date = "Unknown"
    dis_date = "Unknown"

    date_pat = r'(\d{1,2}[\s/\-\.]+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s/\-\.]+\d{4}|\d{1,2}[/\-.\s]\d{1,2}[/\-.\s]\d{4}|\d{4}[/\-]\d{1,2}[/\-]\d{1,2})'

    adm_patterns = [
        rf'(?:date\s+of\s+admission|admission\s+date|admitted\s+on|adm\.?\s+date|dt\s+of\s+adm)[:\s\-–]+{date_pat}',
        rf'(?:D\.O\.A|DOA)[:\s\-–]+{date_pat}',
        rf'(?:from|admitted)[:\s]+{date_pat}',
    ]
    dis_patterns = [
        rf'(?:date\s+of\s+discharge|discharge\s+date|discharged\s+on|dis(?:charge)?\.?\s+date|dt\s+of\s+dis)[:\s\-–]+{date_pat}',
        rf'(?:D\.O\.D|DOD)[:\s\-–]+{date_pat}',
        rf'(?:to|discharged)[:\s]+{date_pat}',
    ]

    for pat in adm_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            adm_date = normalize_date(m.group(1))
            if adm_date != "Unknown":
                break

    for pat in dis_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            dis_date = normalize_date(m.group(1))
            if dis_date != "Unknown":
                break

    # Last resort: find all dates in first 2000 chars
    if adm_date == "Unknown" or dis_date == "Unknown":
        all_dates = re.findall(date_pat, text[:3000], re.IGNORECASE)
        normalized = [normalize_date(d) for d in all_dates]
        valid_dates = [d for d in normalized if d != "Unknown"]
        if len(valid_dates) >= 2 and adm_date == "Unknown" and dis_date == "Unknown":
            adm_date = valid_dates[0]
            dis_date = valid_dates[1]
        elif len(valid_dates) >= 1:
            if adm_date == "Unknown":
                adm_date = valid_dates[0]
            if dis_date == "Unknown" and len(valid_dates) > 1:
                dis_date = valid_dates[1]

    return adm_date, dis_date


# ── Patient Name Cleaner ──────────────────────────────────────────────────────

_SALUTATION_RE = re.compile(
    r'^\s*(?:Mrs?\s*\.?\s*|Miss\s*\.?\s*|Ms\s*\.?\s*|Dr\s*\.?\s*|Prof\s*\.?\s*|'
    r'Shri\s+|Smt\s*\.?\s*|Ku\s*\.?\s*|Er\s*\.?\s*|Adv\s*\.?\s*)(\s+|$)',
    re.IGNORECASE
)

def clean_patient_name(name: str) -> str:
    if not name or name.strip().lower() in ('unknown', 'n/a', ''):
        return 'Unknown'
    name_lower = name.lower()
    reject_terms = ('bill amount', 'amount', 'claimed', 'approved', 'deducted',
                    'charges', 'total', 'net payable', 'final bill', 'cghs', 'esic',
                    'date', 'address', 'hospital', 'doctor', 'ward', 'age',
                    'insurance', 'registration', 'ipd', 'opd')
    if any(t in name_lower for t in reject_terms):
        return 'Unknown'
    name = re.sub(
        r'^(?:name\s+of\s+the\s+patient|name\s+of\s+the|of\s+the|patient\s*name|'
        r'insured\s*person|beneficiary\s*name|name)\s*[:\-–]?\s*', '', name, flags=re.IGNORECASE
    )
    name = _SALUTATION_RE.sub('', name).strip()
    name = re.sub(r'^[^A-Za-z]+', '', name)
    name = re.sub(r'[^A-Za-z\s\'\.]+$', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    if len(name) < 2:
        return 'Unknown'
    return name.title()


# ── NABH-Aware Ollama Prompts ─────────────────────────────────────────────────

_ESIC_SYSTEM_BASE = (
    "You are an ESIC (Employees' State Insurance Corporation) medical claim auditor AI "
    "running fully locally. Your task is to extract structured data from Indian hospital "
    "documents for claim validation.\n\n"
    "CRITICAL RULES:\n"
    "- Output ONLY a valid JSON object. No markdown fences, no prose, no extra text.\n"
    "- Every value you output MUST come from the document text. Never guess or invent data.\n"
    "- If a value is not found, output null for that field.\n"
    "- Preserve exact spellings for medicine/procedure names.\n"
)

_DISCHARGE_SYSTEM_PROMPT = _ESIC_SYSTEM_BASE + (
    "\nExtract patient details from this hospital discharge card / Annexure-V document.\n"
    "Required JSON fields:\n"
    "- patient_name: clean name in Title Case, no salutations (null if not found)\n"
    "- admission_date: YYYY-MM-DD format (null if not found)\n"
    "- discharge_date: YYYY-MM-DD format (null if not found)\n"
    "- age_sex: e.g. '45 / Male' (null if not found)\n"
    "- ipd_no: IPD or registration number (null if not found)\n"
    "- esic_insurance_no: ESIC IP number, 10-17 digits (null if not found)\n"
    "- ward: one of General, ICU, HDU, Semi-Private, Private (default General)\n"
    "- primary_diagnosis: primary medical condition (null if not found)\n"
    "- consulting_doctor: doctor name (null if not found)\n"
    "- hospital_name: full hospital name as printed (null if not found)\n"
)

def _build_bill_system_prompt(is_nabh: bool | None = None) -> str:
    nabh_context = ""
    if is_nabh is True:
        nabh_context = (
            "\nHOSPITAL ACCREDITATION: NABH Accredited\n"
            "Apply NABH rate caps from CGHS schedule when flagging over-billed items.\n"
        )
    elif is_nabh is False:
        nabh_context = (
            "\nHOSPITAL ACCREDITATION: Non-NABH\n"
            "Apply Non-NABH (lower) rate caps from CGHS schedule when flagging over-billed items.\n"
        )

    return _ESIC_SYSTEM_BASE + nabh_context + (
        "\nExtract ALL line items from this hospital pharmacy/final bill for ESIC claim validation.\n"
        "Required JSON fields:\n"
        "- patient_name: clean name (null if not found)\n"
        "- hospital_name: hospital name (null if not found)\n"
        "- admission_date: YYYY-MM-DD (null if not found)\n"
        "- discharge_date: YYYY-MM-DD (null if not found)\n"
        "- claimed_amount: total bill amount as float (0.0 if not found)\n"
        "- line_items: list of objects, one per charge line:\n"
        "    { description: string, claimed: float, quantity: float (default 1.0) }\n\n"
        "RULES FOR LINE ITEMS:\n"
        "- List EVERY individual charge (each drug, disposable, bed charge, consultation, procedure)\n"
        "- Do NOT summarize or group items — list each line separately\n"
        "- Preserve exact item names as printed on the bill\n"
        "- Do NOT include subtotals, totals, or GST rows as line items\n"
        "- Amount values are numbers only (no Rs, INR, or currency symbols)\n"
        "- If a line has qty × unit_price × total, use the total as 'claimed'\n"
    )


# ── Patient Details Extractor ─────────────────────────────────────────────────

def extract_patient_details_local(text: str, is_nabh: bool | None = None) -> dict | None:
    """
    Extract patient details from discharge card / Annexure-V text.
    Returns dict or None. Tries Ollama first if enabled, else regex.
    is_nabh: pass hospital NABH status to give Ollama context.
    """
    # Try Ollama if enabled
    if _OLLAMA_ENABLED:
        system_prompt = _DISCHARGE_SYSTEM_PROMPT
        if is_nabh is not None:
            nabh_str = "NABH Accredited" if is_nabh else "Non-NABH"
            system_prompt += f"\nNote: This hospital is {nabh_str}.\n"

        result = _ollama_extract_json(f"Document text:\n{text[:4000]}", system_prompt)
        if result and result.get("patient_name") and result["patient_name"] != "Unknown":
            # Normalize date fields
            for df in ("admission_date", "discharge_date"):
                if result.get(df) and result[df] != "Unknown":
                    result[df] = normalize_date(str(result[df]))
            _record_extraction(True, "ollama")
            return result

    # Pure regex fallback
    return _regex_patient_details(text)


def _regex_patient_details(text: str) -> dict:
    """Extract patient details using regex patterns for Indian hospital formats."""
    details = {}

    # Patient Name
    name_patterns = [
        r"(?:patient\s*name|name\s*of\s*(?:the\s*)?patient|insured\s*person|beneficiary\s*name)\s*[:\-–]?\s*(?:Mrs?\s*\.?\s*|Miss\s*\.?\s*|Ms\s*\.?\s*|Dr\s*\.?\s*|Smt\s*\.?\s*|Shri\s*)?([A-Za-z][A-Za-z \t\.\']{3,40})",
        r"(?:^|\n)Name\s*[:\-–]\s*([A-Za-z][A-Za-z \t\.\']{3,40})",
        r"(?:I\.P\.|IP)\s+(?:Name|of)\s*[:\-–]\s*([A-Za-z][A-Za-z \t\.\']{3,40})",
    ]
    for pat in name_patterns:
        m = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if m:
            candidate = clean_patient_name(m.group(1).strip())
            if candidate != 'Unknown':
                details['patient_name'] = candidate
                break
    details.setdefault('patient_name', 'Unknown')

    # Dates
    adm, dis = fallback_extract_dates(text)
    details['admission_date'] = adm
    details['discharge_date'] = dis

    # Age / Sex
    age_sex_patterns = [
        r'(?:age|age[/\s]sex|sex)\s*[:\-\/]?\s*(\d{1,3})\s*[\/\-\|\s]+\s*(male|female|m|f)\b',
        r'(\d{1,3})\s*(?:years?|yrs?)?\s*[\/\|]\s*(male|female|m|f)\b',
        r'(?:age)\s*[:\-]?\s*(\d{1,3})\s*(?:years?|yrs?)',
    ]
    for pat in age_sex_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            if len(m.groups()) >= 2:
                details['age_sex'] = f"{m.group(1)} / {m.group(2).title()}"
            else:
                details['age_sex'] = f"{m.group(1)} / Unknown"
            break
    details.setdefault('age_sex', 'Unknown')

    # IPD No
    ipd_patterns = [
        r'(?:IPD\s*(?:No|Number|#)?|I\.P\.D\.?\s*No\.?|Inpatient\s*(?:No|Number))\s*[:\-]?\s*([A-Z0-9\/\-]{4,20})',
        r'(?:Reg\.?\s*(?:No|Number)|Registration\s*(?:No|Number))\s*[:\-]?\s*([A-Z0-9\/\-]{4,20})',
        r'(?:CR\s*No|Case\s*No)\s*[:\-]?\s*([A-Z0-9\/\-]{4,20})',
    ]
    for pat in ipd_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            details['ipd_no'] = m.group(1).strip()
            break
    details.setdefault('ipd_no', 'Unknown')

    # ESIC Insurance No (10-17 digit number)
    esic_patterns = [
        r'(?:ESIC\s*(?:Insurance|IP|Insured\s*Person)\s*(?:No|Number)?|IP\s*No\.?|Insurance\s*No\.?)\s*[:\-]?\s*(\d{10,17})',
        r'(?:Policy\s*No|Member\s*No|ESIC\s*No)\s*[:\-]?\s*(\d{10,17})',
    ]
    for pat in esic_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            details['esic_insurance_no'] = m.group(1).strip()
            break
    details.setdefault('esic_insurance_no', 'Unknown')

    # Ward Type
    ward_map = {
        'icu': 'ICU', 'intensive care': 'ICU', 'hdu': 'HDU', 'high dependency': 'HDU',
        'semi-private': 'Semi-Private', 'semi private': 'Semi-Private',
        'private': 'Private', 'general ward': 'General', 'general': 'General',
    }
    details['ward'] = 'General'
    for kw, ward_type in ward_map.items():
        if kw in text.lower():
            details['ward'] = ward_type
            break

    # Primary Diagnosis
    diag_patterns = [
        r'(?:diagnosis|primary\s+diagnosis|final\s+diagnosis|clinical\s+diagnosis|impression)\s*[:\-]?\s*([^\n\r]{5,150})',
        r'(?:Dx|DX|DIAGNOSIS)\s*[:\-]\s*([^\n\r]{5,150})',
    ]
    for pat in diag_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            diag = m.group(1).strip()
            diag = re.sub(r'\s{2,}', ' ', diag).strip()
            if 5 <= len(diag) <= 200:
                details['primary_diagnosis'] = diag
                break
    details.setdefault('primary_diagnosis', 'Unknown')

    # Consulting Doctor
    doc_patterns = [
        r"(?:consulting\s+(?:physician|doctor|surgeon)|treated\s+by|under\s+(?:care\s+of|dr\.?)|attending\s+(?:physician|doctor))\s*[:\-]?\s*(?:Dr\.?\s*)?([A-Za-z \t\.]{5,50})",
        r"(?:Dr\.\s*)([A-Za-z][A-Za-z \t\.]{4,40})",
    ]
    for pat in doc_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            doc = re.sub(r'\s{2,}', ' ', m.group(1).strip()).strip()
            if 4 <= len(doc) <= 80:
                details['consulting_doctor'] = doc.title()
                break
    details.setdefault('consulting_doctor', 'Unknown')

    # Hospital Name (first ~25 lines)
    lines = text.split('\n')
    hospital_name = 'Unknown Hospital'
    hosp_kw = r'\b(hospital|clinic|healthcare|medical\s+cent(?:er|re)|nursing\s+home|superspeciality|multispeciality)\b'
    for line in lines[:25]:
        line_clean = line.strip()
        if not line_clean or len(line_clean) < 5:
            continue
        if re.search(hosp_kw, line_clean, re.IGNORECASE):
            reject = {'patient', 'doctor', 'physician', 'date', 'bill', 'invoice',
                      'receipt', 'address', 'referred', 'admission', 'discharge',
                      'registration', 'claim', 'insurance', 'ipd', 'opd'}
            words_lower = set(line_clean.lower().split())
            if not words_lower & reject:
                cleaned = re.sub(r'[*:|#]', '', line_clean)
                cleaned = re.sub(r'\s+', ' ', cleaned).strip()
                if 5 < len(cleaned) < 100:
                    hospital_name = cleaned
                    break
    details['hospital_name'] = hospital_name

    return details


# ── Bill Line Item Extractor ──────────────────────────────────────────────────

_AMT_PAT = r'[\d,]+(?:\.\d{1,2})?'
_MIN_ITEM_AMOUNT = 0.5


def _parse_amount(s: str) -> float:
    """Parse a string like '1,234.56' or '1234' to float."""
    try:
        return float(str(s).replace(',', '').strip())
    except (ValueError, TypeError):
        return 0.0


def _extract_total_amount(text: str) -> float:
    """Find the most likely grand total from bill text."""
    total_patterns = [
        r'(?:grand\s*total|net\s*(?:payable|amount|amount\s*payable)|total\s*(?:amount|bill|payable)|bill\s*total)\s*[:\-–]?\s*(?:Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)',
        r'(?:^|\n)\s*Total\s*[:\-–]?\s*(?:Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)',
        r'(?:Rs\.?|INR)\s*([\d,]{5,}(?:\.\d{1,2})?)(?:\s*only|\s*/-)?',
    ]
    found = []
    for pat in total_patterns:
        for m in re.finditer(pat, text, re.IGNORECASE | re.MULTILINE):
            v = _parse_amount(m.group(1))
            if v > 100:
                found.append(v)
    if found:
        return round(max(found), 2)
    return 0.0


# ── Advanced Table Parser ─────────────────────────────────────────────────────

_SKIP_LINE_RE = re.compile(
    r'^\s*(?:'
    r'sr\.?\s*no|s\.?\s*no|sl\.?\s*no|item\s*(?:name|desc)|qty|quantity|'
    r'unit\s*(?:price|rate)|amount|particulars|description|detail|'
    r'total|grand\s*total|net\s*(?:payable|amount)|sub\s*total|subtotal|'
    r'discount|gst|cgst|sgst|igst|tax|vat|'
    r'bill\s*(?:no|number|date)|invoice|receipt|voucher|'
    r'patient\s*(?:name|copy)|hospital|pharmacy|'
    r'page\s*\d|ocr|digital|pymupdf|---'
    r')\s*:?\s*$',
    re.IGNORECASE
)

def _parse_bill_table_page(lines: list, filename: str, page_num: int) -> list:
    """
    Parse a single page's lines for bill items.
    Handles Indian pharmacy/final bill formats mathematically:
    - Description | Qty | Unit Rate | Amount
    - Description | Amount
    """
    items = []

    # Metadata and header keywords that mean this line is not a bill item row
    metadata_keywords = [
        'date:', 'date of', 'admission', 'discharge', 'bill no', 'invoice', 
        'patient', 'hospital name', 'doctor', 'ipd', 'opd', 'address', 
        'phone', 'email', 'receipt', 'period', 'reg. no', 'page ',
        'summary', 'receipt no', 'bill to', 'age/sex', 'gender'
    ]

    for line in lines:
        line_stripped = line.strip()
        if not line_stripped or len(line_stripped) < 4:
            continue

        # Skip metadata header/footer rows
        line_lower = line_stripped.lower()
        if any(kw in line_lower for kw in metadata_keywords):
            continue

        # Skip pure OCR artifacts
        if re.match(r'^[\-=_\*\s]{4,}$', line_stripped):
            continue

        # Find all numeric matches with their start/end positions
        num_matches = list(re.finditer(
            r'\b(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{4,}(?:\.\d{1,2})?)\b',
            line_stripped
        ))
        if not num_matches:
            continue

        vals = []
        for m in num_matches:
            try:
                vals.append(float(m.group(1).replace(',', '')))
            except ValueError:
                vals.append(0.0)

        # Filter significant values for total amount candidate
        sig_matches = [(m, v) for m, v in zip(num_matches, vals) if v >= _MIN_ITEM_AMOUNT]
        if not sig_matches:
            continue

        # The last significant match is the total claimed amount
        total_match, total_amount = sig_matches[-1]

        # Determine quantity and description ending position
        qty = 1.0
        desc_end_idx = total_match.start()

        # Try math matching for Qty x Rate = Total (requires at least 3 numbers)
        if len(sig_matches) >= 3:
            m3, v3 = sig_matches[-3]  # Qty candidate
            m2, v2 = sig_matches[-2]  # Rate candidate
            m1, v1 = sig_matches[-1]  # Total
            
            # Verify if v3 * v2 equals v1 (with 2% tolerance to handle rounding)
            if abs((v3 * v2) - v1) <= (v1 * 0.02) + 0.1:
                qty = v3
                desc_end_idx = m3.start()
                
        elif len(sig_matches) >= 2:
            m2, v2 = sig_matches[-2]  # Qty candidate (stay duration, etc.)
            m1, v1 = sig_matches[-1]  # Total
            
            # If v2 is a small integer (1-31 stay days)
            if v2 < 100 and v2 == int(v2):
                qty = v2
                desc_end_idx = m2.start()

        desc = line_stripped[:desc_end_idx].strip()

        # Clean up description
        desc = re.sub(r'^[\d\.\-\|\s]+', '', desc).strip()  # Remove leading S.No
        desc = re.sub(r'\s{2,}', ' ', desc).strip()
        desc = re.sub(r'[|:]+$', '', desc).strip()

        if len(desc) < 2:
            continue

        # Filter total/header rows by content
        if re.search(
            r'\b(total|subtotal|grand|net\s*payable|balance|tax|gst|cgst|sgst|'
            r'discount|advance|deposit)\b',
            desc, re.IGNORECASE
        ):
            continue

        items.append({
            "description": desc,
            "claimed": round(total_amount, 2),
            "approved": round(total_amount, 2),
            "deducted": 0.0,
            "reason": "",
            "quantity": qty,
            "source_pdf": filename,
            "source_page": page_num,
        })

    return items


def _extract_line_items_advanced(text: str, filename: str = "") -> list:
    """
    Multi-pass line item extractor for Indian hospital bill formats.
    Splits text into per-page sections, runs table parser on each.
    """
    items = []

    # Split text into per-page sections
    pages = re.split(r'---\s*Page\s*\d+.*?---', text, flags=re.IGNORECASE)

    for page_num, page_text in enumerate(pages, 1):
        page_lines = page_text.split('\n')
        page_items = _parse_bill_table_page(page_lines, filename, page_num)
        items.extend(page_items)

    # Deduplicate by (description, amount)
    seen = set()
    unique_items = []
    for item in items:
        key = (item['description'].lower().strip(), item['claimed'])
        if key not in seen:
            seen.add(key)
            unique_items.append(item)

    return unique_items


# ── Ollama Bill Extraction ─────────────────────────────────────────────────────

def _ollama_extract_bill(text: str, filename: str = "",
                         is_nabh: bool | None = None,
                         page_images: list = None) -> dict | None:
    """
    Use Ollama to extract bill data from text (and optionally images).
    page_images: list of raw PNG/JPEG bytes for vision-capable models.
    """
    system_prompt = _build_bill_system_prompt(is_nabh)

    # Encode images only for vision-capable Ollama models
    images_b64 = None
    if page_images and is_model_vision_capable(_OLLAMA_MODEL):
        try:
            images_b64 = [
                base64.b64encode(img_bytes).decode("ascii")
                for img_bytes in page_images[:3]  # cap at 3 pages
            ]
        except Exception as e:
            logger.warning(f"Image encoding failed: {e}")
            images_b64 = None

    # Limit text to avoid overwhelming local models
    truncated_text = text[:6000] if len(text) > 6000 else text
    prompt = f"Bill text:\n{truncated_text}"

    return _ollama_extract_json(prompt, system_prompt, images=images_b64)


# ── Main Bill Data Extractor ──────────────────────────────────────────────────

def extract_bill_data_local(
    text: str,
    filename: str = "",
    page_images: list = None,
    is_nabh: bool | None = None,
) -> dict:
    """
    Local replacement for extract_bill_data_with_gemini / extract_bill_data_with_gemini_vision.

    Priority:
    1. Ollama (if enabled and available) — for complex bills, supports vision if model is multimodal
    2. Advanced Python algorithm — fast, deterministic
    3. Simple regex fallback
    """
    result = {
        "patient_name": "Unknown",
        "hospital_name": "Unknown Hospital",
        "admission_date": "Unknown",
        "discharge_date": "Unknown",
        "claimed_amount": 0.0,
        "line_items": [],
        "extraction_method": "local_algo",
        "extraction_error": None,
    }

    # --- Try Ollama first (if enabled) ---
    if _OLLAMA_ENABLED:
        ollama_result = _ollama_extract_bill(text, filename,
                                             is_nabh=is_nabh,
                                             page_images=page_images)
        if ollama_result and ollama_result.get("line_items"):
            items = ollama_result.get("line_items", [])
            # Validate and normalize items
            valid_items = []
            for it in items:
                if isinstance(it, dict) and it.get("description") and it.get("claimed", 0) > 0:
                    it.setdefault("approved", it["claimed"])
                    it.setdefault("deducted", 0.0)
                    it.setdefault("reason", "")
                    it.setdefault("quantity", 1.0)
                    it.setdefault("source_pdf", filename)
                    it.setdefault("source_page", 1)
                    valid_items.append(it)
            if valid_items:
                ollama_result["line_items"] = valid_items
                ollama_result["extraction_method"] = "ollama"
                ollama_result["extraction_error"] = None
                # Normalize dates
                for df in ("admission_date", "discharge_date"):
                    if ollama_result.get(df):
                        ollama_result[df] = normalize_date(str(ollama_result[df]))
                _record_extraction(True, "ollama")
                return ollama_result

    # --- Python algorithm ---
    try:
        algo_result = _algo_extract_bill(text, filename)
        if algo_result.get("line_items"):
            _record_extraction(True, "local_algo")
            return algo_result
    except Exception as e:
        logger.warning(f"Local algo extraction failed: {e}")
        result["extraction_error"] = str(e)

    # --- Simple regex fallback ---
    result["extraction_method"] = "regex_fallback"
    _record_extraction(False, "regex_fallback", "No items extracted by local algorithm")
    return result


def _algo_extract_bill(text: str, filename: str = "") -> dict:
    """
    Core Python algorithm for bill extraction.
    Optimized for Indian hospital bill formats (handwritten OCR and digital PDFs).
    """
    result = {
        "patient_name": "Unknown",
        "hospital_name": "Unknown Hospital",
        "admission_date": "Unknown",
        "discharge_date": "Unknown",
        "claimed_amount": 0.0,
        "line_items": [],
        "extraction_method": "local_algo",
        "extraction_error": None,
    }

    # Extract patient details from bill header
    patient_info = _regex_patient_details(text)
    result["patient_name"] = patient_info.get("patient_name", "Unknown")
    result["hospital_name"] = patient_info.get("hospital_name", "Unknown Hospital")
    result["admission_date"] = patient_info.get("admission_date", "Unknown")
    result["discharge_date"] = patient_info.get("discharge_date", "Unknown")

    # Extract total claimed amount
    result["claimed_amount"] = _extract_total_amount(text)

    # Extract line items using advanced parser
    items = _extract_line_items_advanced(text, filename)

    result["line_items"] = items
    return result


# ── Public API (mirrors old api_extras / batch_processor signatures) ──────────

def extract_patient_details_with_local(text: str,
                                        is_nabh: bool | None = None) -> dict | None:
    """Public alias for backwards compatibility."""
    return extract_patient_details_local(text, is_nabh=is_nabh)


def get_extraction_status() -> dict:
    """Return current extraction status."""
    return dict(LAST_EXTRACTION_STATUS)


def check_ollama_status() -> dict:
    """Check if Ollama is reachable and return status info."""
    import urllib.request
    import urllib.error

    status = {
        "enabled": _OLLAMA_ENABLED,
        "url": _OLLAMA_URL,
        "model": _OLLAMA_MODEL,
        "reachable": False,
        "models_available": [],
        "error": None,
    }

    if not _OLLAMA_ENABLED:
        status["error"] = "Ollama is disabled (OLLAMA_ENABLED=false in .env)"
        return status

    try:
        req = urllib.request.Request(
            f"{_OLLAMA_URL}/api/tags",
            headers={"Content-Type": "application/json"},
            method="GET"
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name", "") for m in data.get("models", [])]
            status["reachable"] = True
            status["models_available"] = models
            if _OLLAMA_MODEL not in models and models:
                status["error"] = (
                    f"Model '{_OLLAMA_MODEL}' not found. "
                    f"Available: {', '.join(models[:5])}"
                )
    except Exception as e:
        status["error"] = f"Cannot reach Ollama at {_OLLAMA_URL}: {e}"

    return status
