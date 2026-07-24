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

try:
    import orjson
    def fast_json_loads(s):
        if isinstance(s, str):
            s = s.encode('utf-8')
        return orjson.loads(s)
    def fast_json_dumps(obj):
        return orjson.dumps(obj).decode('utf-8')
except ImportError:
    fast_json_loads = json.loads
    fast_json_dumps = json.dumps

logger = logging.getLogger("local_extractor")

# ── Ollama config (from .env or defaults) ─────────────────────────────────────
_OLLAMA_ENABLED = os.environ.get("OLLAMA_ENABLED", "false").lower() in ("true", "1", "yes")
_OLLAMA_URL     = os.environ.get("OLLAMA_URL", "http://localhost:11434")
_OLLAMA_MODEL   = os.environ.get("OLLAMA_MODEL", "ornith:latest")
# Explicit override for custom-built models (e.g. "esic-claim-ai" built FROM a vision
# base like qwen2.5vl). The name-based heuristic below can't recognize a custom model
# name, and depending on the Ollama version, /api/tags may not surface "vision" in
# capabilities/families for locally-created models — so this override is the reliable
# source of truth when you know your Modelfile's FROM line is a vision-capable model.
_OLLAMA_MODEL_IS_VISION = os.environ.get("OLLAMA_MODEL_IS_VISION", "false").lower() in ("true", "1", "yes")
# Lightweight vision model used to transcribe scanned bill page images into clean text
# before passing to the main extraction model. Moondream (~1.7 GB) runs fast even on CPU.
_OLLAMA_VISION_MODEL    = os.environ.get("OLLAMA_VISION_MODEL", "moondream")

# Shared extraction method tracker
LAST_EXTRACTION_STATUS: dict = {"ok": True, "method": "local_algo", "error": None}

def _record_extraction(ok: bool, method: str = "local_algo", error: str = None):
    LAST_EXTRACTION_STATUS["ok"] = ok
    LAST_EXTRACTION_STATUS["method"] = method
    LAST_EXTRACTION_STATUS["error"] = error


# ── Ollama bridge ─────────────────────────────────────────────────────────────

_VISION_CAPABLE_CACHE = {}

def is_model_vision_capable(model_name: str) -> bool:
    if _OLLAMA_MODEL_IS_VISION and model_name == _OLLAMA_MODEL:
        return True

    if model_name in _VISION_CAPABLE_CACHE:
        return _VISION_CAPABLE_CACHE[model_name]

    # Default heuristics based on model name
    is_vision = any(x in model_name.lower() for x in (
        "vision", "llava", "bakllava", "moondream", "minicpm", "cogvlm", "mplug",
        "-vl", "vl:", "qwen2.5vl", "qwen2-vl", "qwenvl", "pixtral", "internvl",
    ))
    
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
                    if "vision" in caps or "vision" in m.get("details", {}).get("families", []):
                        is_vision = True
                    break
    except Exception:
        pass
        
    _VISION_CAPABLE_CACHE[model_name] = is_vision
    return is_vision


_OLLAMA_OFFLINE = False
_OLLAMA_OFFLINE_UNTIL = 0.0

def call_ollama(prompt: str, system_instruction: str = None, model: str = None,
                images: list = None) -> str | None:
    """
    Call a locally running Ollama model.
    images: optional list of base64-encoded PNG/JPEG bytes strings (for vision models).
    Returns the model's response text, or None on failure.

    Routing:
      - With images  -> /api/chat  (Ollama VL models require the chat endpoint;
                         /api/generate returns 400 for image payloads on newer Ollama)
      - Text only    -> /api/generate  (faster, lower overhead)
    """
    global _OLLAMA_OFFLINE, _OLLAMA_OFFLINE_UNTIL
    if not _OLLAMA_ENABLED:
        return None

    now = time.time()
    if _OLLAMA_OFFLINE and now < _OLLAMA_OFFLINE_UNTIL:
        return None

    import urllib.request
    import urllib.error

    model_name = model or _OLLAMA_MODEL

    # Attach images ONLY for vision-capable models
    has_images = bool(images) and is_model_vision_capable(model_name)

    # ── Vision path: /api/chat ────────────────────────────────────────────────
    if has_images:
        url = f"{_OLLAMA_URL}/api/chat"
        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({
            "role": "user",
            "content": prompt,
            "images": images,
        })
        payload = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": 0.0,
                "top_k": 1,
                "top_p": 1.0,
                "repeat_penalty": 1.1,
                "num_predict": 4096,
                "num_ctx": 8192,
                # Use all threads for CPU-only vision inference
                "num_thread": max(1, (os.cpu_count() or 4)),
            },
        }
        # CPU-only 7B VL inference can take 3-5 min; give real headroom
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url, data=data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                _OLLAMA_OFFLINE = False
                # /api/chat response: {"message": {"role": "assistant", "content": "..."}}
                return res.get("message", {}).get("content", "").strip()
        except Exception as e:
            # Don't mark the whole service offline for a slow vision call —
            # text calls should still proceed normally.
            logger.warning(f"Ollama vision call failed ({model_name}): {e}. Falling back to text.")
            return None

    # ── Text-only path: /api/generate ────────────────────────────────────────
    url = f"{_OLLAMA_URL}/api/generate"
    full_prompt = prompt
    if system_instruction:
        full_prompt = f"{system_instruction}\n\n{prompt}"

    payload = {
        "model": model_name,
        "prompt": full_prompt,
        "stream": False,
        "options": {
            "temperature": 0.0,
            "top_k": 1,
            "top_p": 1.0,
            "repeat_penalty": 1.1,
            "num_predict": 4096,
            "num_ctx": 8192,
            "num_thread": max(1, (os.cpu_count() or 4) - 1),
        }
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            _OLLAMA_OFFLINE = False
            return res.get("response", "").strip()
    except Exception as e:
        logger.warning(f"Ollama call failed ({model_name}): {e}. Will retry in 10s.")
        _OLLAMA_OFFLINE = True
        _OLLAMA_OFFLINE_UNTIL = time.time() + 10.0
        return None


def _moondream_transcribe_image(image_b64: str) -> str:
    """
    Use a lightweight vision model (moondream, ~1.7 GB) to transcribe text from a
    scanned bill page image into clean, readable text.

    This is used as a PREPROCESSOR for scanned PDFs: moondream reads the image and
    returns the bill table text; that text is then sent to esic-claim-ai for JSON
    extraction. This avoids sending the heavy 7B VL model images (which times out on
    CPU-only machines) while still getting accurate data from scanned pages.
    """
    if not _OLLAMA_VISION_MODEL or not _OLLAMA_ENABLED:
        return ""

    import urllib.request
    payload = {
        "model": _OLLAMA_VISION_MODEL,
        "messages": [{
            "role": "user",
            "content": (
                "Read all the text visible in this hospital pharmacy bill image. "
                "List every row of the table with its description, quantity, rate, and amount exactly as shown. "
                "Preserve all numbers accurately. Do not skip any row."
            ),
            "images": [image_b64],
        }],
        "stream": False,
        "options": {"temperature": 0.0, "num_predict": 2048},
    }
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{_OLLAMA_URL}/api/chat", data,
            {"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res.get("message", {}).get("content", "").strip()
    except Exception as e:
        logger.warning(f"Moondream transcription failed: {e}")
        return ""


BRAND_TO_GENERIC_MAP = {
    # Antibiotics & Anti-infectives
    "monocef": "ceftriaxone",
    "taxim": "cefotaxime",
    "taxim-o": "cefixime",
    "zifi": "cefixime",
    "ceftum": "cefuroxime",
    "cefakind": "cefuroxime",
    "supacef": "cefuroxime",
    "monocef-o": "cefpodoxime",
    "augmentin": "amoxicillin and clavulanate",
    "moxikind": "amoxicillin",
    "clavam": "amoxicillin and clavulanate",
    "taxim-o-cv": "cefixime and clavulanate",
    "piptaz": "piperacillin and tazobactam",
    "tazact": "piperacillin and tazobactam",
    "meroplan": "meropenem",
    "meronem": "meropenem",
    "azee": "azithromycin",
    "azithral": "azithromycin",
    "ciplox": "ciprofloxacin",
    "oflox": "ofloxacin",
    "oflox-oz": "ofloxacin and ornidazole",
    "metrogyl": "metronidazole",
    "levoflox": "levofloxacin",
    "lcin": "levofloxacin",
    "linid": "linezolid",
    "vanlid": "vancomycin",
    "mikacin": "amikacin",
    "genticyn": "gentamicin",
    "sporidex": "cephalexin",
    "zocon": "fluconazole",
    "forcan": "fluconazole",
    "farobact": "faropenem",
    "bactoclav": "amoxicillin and clavulanate",
    "moxclav": "amoxicillin and clavulanate",
    
    # Analgesics, Anti-inflammatory & Antipyretics
    "dolo": "paracetamol",
    "calpol": "paracetamol",
    "crocin": "paracetamol",
    "macfast": "paracetamol",
    "voveran": "diclofenac",
    "dynapar": "diclofenac",
    "tramazac": "tramadol",
    "zerodol": "aceclofenac",
    "zerodol-sp": "aceclofenac, paracetamol and serratiopeptidase",
    "zerodol-p": "aceclofenac and paracetamol",
    "aceclo-plus": "aceclofenac and paracetamol",
    "combiflam": "ibuprofen and paracetamol",
    "meftal-spas": "mefenamic acid and dicyclomine",
    "ultracet": "tramadol and paracetamol",
    "chymoral": "trypsin and chymotrypsin",
    "flexon": "ibuprofen and paracetamol",
    "nurokind": "methylcobalamin",
    
    # Gastrointestinal, Antacid & Antiemetics
    "pantocid": "pantoprazole",
    "pan": "pantoprazole",
    "pan-d": "pantoprazole and domperidone",
    "gaspaz": "pantoprazole and domperidone",
    "rabekind": "rabeprazole",
    "razo": "rabeprazole",
    "veloz": "rabeprazole",
    "aciloc": "ranitidine",
    "rantac": "ranitidine",
    "ondem": "ondansetron",
    "emeset": "ondansetron",
    "perinorm": "metoclopramide",
    "avomine": "promethazine",
    "stemetil": "prochlorperazine",
    "eldoper": "loperamide",
    "cremaffin": "liquid paraffin and milk of magnesia",
    "gelusil": "antacid compound",
    "norflox-tz": "norfloxacin and tinidazole",
    
    # Vitamins, Supplements, Antidiabetics & Cardiovascular
    "cipcal": "calcium and vitamin d3",
    "shelcal": "calcium and vitamin d3",
    "becosules": "vitamin b complex",
    "neurobion": "vitamin b complex with b12",
    "amdepin": "amlodipine",
    "stamlo": "amlodipine",
    "telma": "telmisartan",
    "telmikind": "telmisartan",
    "ecosprin": "aspirin",
    "clopilet": "clopidogrel",
    "atorva": "atorvastatin",
    "storvas": "atorvastatin",
    "rosuvas": "rosuvastatin",
    "glycomet": "metformin",
    "glimstar": "glimepiride",
    "amaryl": "glimepiride",
    "janumet": "sitagliptin and metformin",
    "galvus": "vildagliptin",
    "lasix": "furosemide",
    "dytor": "torsemide",
    "deriphyllin": "etofylline and theophylline",
    "asthalin": "salbutamol",
    "budecort": "budesonide",
    "duolin": "levosalbutamol and ipratropium",
    "foracort": "budesonide and formoterol",
    "montair-lc": "montelukast and levocetirizine",
    "wysolone": "prednisolone",
    "omnacortil": "prednisolone",
    "dexona": "dexamethasone",
}

def resolve_brand_to_generic(desc: str) -> str:
    """Check if desc contains any known Indian brand name and append/resolve generic name."""
    if not desc:
        return desc
    desc_lower = desc.lower()
    for brand, generic in BRAND_TO_GENERIC_MAP.items():
        if re.search(r'\b' + re.escape(brand) + r'\b', desc_lower):
            if generic not in desc_lower:
                return f"{desc} ({generic})"
    return desc


def _sanitize_and_parse_json(text: str) -> dict | None:
    """Robust JSON parser that handles trailing commas, markdown, unescaped quotes, and truncation."""
    if not text:
        return None
    cleaned = text.strip()
    
    # Strip markdown code block fences
    if "```" in cleaned:
        start = cleaned.find("{")
        end = cleaned.rfind("}") + 1
        if start >= 0 and end > start:
            cleaned = cleaned[start:end]
            
    # Try parsing direct JSON
    try:
        return fast_json_loads(cleaned)
    except Exception:
        pass
        
    # Extract outer JSON structure if embedded in prose
    m = re.search(r'\{[\s\S]*\}', cleaned)
    if m:
        candidate = m.group(0)
        try:
            return fast_json_loads(candidate)
        except Exception:
            # Fix trailing commas before } or ]
            fixed = re.sub(r',\s*([\}\]])', r'\1', candidate)
            try:
                return fast_json_loads(fixed)
            except Exception:
                pass
                
            # Replace single quotes around keys/strings if standard json failed
            fixed_sq = re.sub(r"'([^'\\]*(?:\\.[^'\\]*)*)'", r'"\1"', fixed)
            try:
                return fast_json_loads(fixed_sq)
            except Exception:
                pass
    return None


def _ollama_extract_json(prompt: str, system_instruction: str,
                         images: list = None) -> dict | None:
    """Call Ollama and parse JSON from response using schema guardrails."""
    raw = call_ollama(prompt, system_instruction, images=images)
    if not raw:
        return None
        
    result = _sanitize_and_parse_json(raw)
    if not result:
        logger.warning(f"Ollama JSON parse failed for response: {raw[:200]}...")
    return result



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
    "You are ESIC-Claim-AI, an expert Indian medical claim auditor running 100% offline.\n"
    "You extract structured data from hospital documents and apply strict ESIC compliance rules.\n\n"
    "ZERO HALLUCINATION LAW: Every field you output MUST come from the document text. Never invent.\n\n"
    "KEY ESIC AUDIT RULES:\n"
    "B1. BED CHARGES: General Ward cap=Rs 1500/day. ICU cap=Rs 4590/day. HDU cap=Rs 2295/day.\n"
    "B2. DOCTOR VISITS: General consultation cap=Rs 350/visit (max 2/day). Specialist cap=Rs 350 TOTAL for entire stay.\n"
    "B3. DISPOSABLES (100% deduction): Syringe, needle, IV set, gloves, masks, catheter, sutures, bandage, urine bag, drainage tube.\n"
    "    KEEP if: (a) unit price > Rs 2500, OR (b) item is IV fluid: Normal Saline/NS/RL/DNS/D5/D10/Dextrose/Isolyte/Mannitol/Haemaccel.\n"
    "B4. ANTIBIOTIC WRAPPERS: Antibiotics > Rs 750 (admission >= 2024-01-01) need wrapper photo. If missing -> 100% deduct + flag NEEDS_INFO_FROM_HOSPITAL.\n"
    "    Antibiotics include: Ceftriaxone, Cefixime, Amoxicillin, Azithromycin, Metronidazole, Ciprofloxacin, Meropenem, Vancomycin, Levofloxacin, Clindamycin, Piperacillin.\n"
    "B5. BLANKET DEDUCTION: 10% cut on remaining approved pharmacy subtotal (after disposable/wrapper deductions).\n"
    "B6. NPPA CEILING: Generic medicines capped at NPPA ceiling rate + 12% GST. Excess deducted.\n"
    "B7. CGHS RATES: Procedures matched against CGHS schedule (NABH vs Non-NABH rates). Unmatched -> flag UNMATCHED_PROCEDURE, do NOT deduct.\n\n"
    "OUTPUT RULE: Respond ONLY with a single valid JSON object. No markdown fences. No prose. No explanation.\n"
    "If a value is missing from the document, use null (string fields) or 0.0 (number fields).\n"
)

_DISCHARGE_SYSTEM_PROMPT = _ESIC_SYSTEM_BASE + """
TASK: Extract patient and hospital details from this discharge card or Annexure-V document.

Output EXACTLY this JSON structure:
{
  "patient_name": "Full Name in Title Case or null",
  "admission_date": "YYYY-MM-DD or null",
  "discharge_date": "YYYY-MM-DD or null",
  "age_sex": "45 / Male format or null",
  "ipd_no": "IPD or registration number or null",
  "esic_insurance_no": "10-17 digit ESIC IP number or null",
  "ward": "General or ICU or HDU or Semi-Private or Private",
  "primary_diagnosis": "exact diagnosis text or null",
  "consulting_doctor": "Doctor Name or null",
  "hospital_name": "Full hospital name as printed or null"
}

IMPORTANT:
- patient_name: Title Case only, remove salutations (Mr/Mrs/Dr/Shri/Smt).
- dates: Convert any format (15/06/2024, 15-Jun-2024, June 15 2024) to YYYY-MM-DD.
- ward: Default to General if not explicitly mentioned.
- Do NOT include header labels like 'Patient Name:' in the values.
"""

def _build_bill_system_prompt(is_nabh: bool | None = None) -> str:
    nabh_context = ""
    if is_nabh is True:
        nabh_context = "HOSPITAL: NABH Accredited. Apply NABH CGHS rate caps.\n"
    elif is_nabh is False:
        nabh_context = "HOSPITAL: Non-NABH. Apply Non-NABH (lower) CGHS rate caps.\n"

    return _ESIC_SYSTEM_BASE + nabh_context + """
TASK: Extract ALL line items from this hospital pharmacy or final bill.

Output EXACTLY this JSON structure:
{
  "patient_name": "Full Name or null",
  "hospital_name": "Hospital Name or null",
  "admission_date": "YYYY-MM-DD or null",
  "discharge_date": "YYYY-MM-DD or null",
  "claimed_amount": 5805.00,
  "line_items": [
    {"description": "Ceftriaxone Inj 1gm", "claimed": 800.0, "quantity": 2.0},
    {"description": "Normal Saline 500ml", "claimed": 255.0, "quantity": 3.0},
    {"description": "Syringe 10cc", "claimed": 150.0, "quantity": 5.0},
    {"description": "Paracetamol Tab 500mg", "claimed": 120.0, "quantity": 10.0},
    {"description": "BED CHARGE GENERAL WARD", "claimed": 3600.0, "quantity": 3.0},
    {"description": "Doctor Consultation", "claimed": 700.0, "quantity": 2.0},
    {"description": "IV Infusion Set", "claimed": 180.0, "quantity": 2.0}
  ]
}

CRITICAL LINE ITEM RULES:
1. LIST EVERY charge separately — medicines, injections, disposables, bed charges, consultations, procedures, lab tests. Every single one.
2. Do NOT group or summarize multiple items into one entry.
3. Preserve EXACT item names as they appear printed in the bill.
4. Do NOT include rows for: Total, Subtotal, Grand Total, GST, CGST, SGST, Discount, Advance, Deposit.
5. "claimed" = the total amount for that line (qty × rate). Use float numbers only — no Rs/INR symbols.
6. "quantity" = number of units. Default to 1.0 if not shown.
7. claimed_amount = the grand total from the bill header (not sum of items).
"""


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
        r"(?:patient\s*name|customer\s*name|name\s*of\s*(?:the\s*)?patient|insured\s*person|beneficiary\s*name)\s*[:\-–]?\s*(?:Mrs?\s*\.?\s*|Miss\s*\.?\s*|Ms\s*\.?\s*|Dr\s*\.?\s*|Smt\s*\.?\s*|Shri\s*)?((?:(?!\b(?:IPD|IP|Age|Sex|Gender|Ward|Date|Bill|No|Reg|ESIC|CGHS)\b)[A-Za-z \t\.\']){3,40})",
        r"(?:^|\n)Name\s*[:\-–]\s*((?:(?!\b(?:IPD|IP|Age|Sex|Gender|Ward|Date|Bill|No|Reg|ESIC|CGHS)\b)[A-Za-z \t\.\']){3,40})",
        r"(?:I\.P\.|IP)\s+(?:Name|of)\s*[:\-–]\s*((?:(?!\b(?:IPD|IP|Age|Sex|Gender|Ward|Date|Bill|No|Reg|ESIC|CGHS)\b)[A-Za-z \t\.\']){3,40})",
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
_MIN_ITEM_AMOUNT = 5.0   # minimum Rs amount to consider a line item valid (rejects OCR garbage)


def _parse_amount(s: str) -> float:
    """Parse a string like '1,234.56' or '1234' to float."""
    try:
        return float(str(s).replace(',', '').strip())
    except (ValueError, TypeError):
        return 0.0


def _extract_total_amount(text: str) -> float:
    """
    Find the most likely grand total from bill text.
    Prefers explicit total-label patterns; falls back to largest Rs. amount.
    """
    # Priority 1: Explicit total labels (most reliable)
    explicit_patterns = [
        r'(?:grand\s*total|net\s*(?:payable|amount\s*payable)|total\s*(?:amount|bill|payable)|bill\s*total|amount\s*payable)\s*[:\-–]?\s*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{1,2})?)',
        r'(?:net\s*amount|total\s*charges|final\s*amount)\s*[:\-–]?\s*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{1,2})?)',
        r'(?:^|\n)\s*Total\s*[:\-–]?\s*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{1,2})?)\s*(?:only|/-)?',
        # OCR often prepends junk (table-border artifacts, stray brackets) before the word
        # TOTAL on its own line, e.g. "tee] TOTAL 22218" — match TOTAL as a standalone word
        # anywhere on the line rather than requiring it to start the line. \bTOTAL\b will not
        # match inside "SUBTOTAL" since there's no word boundary between B and T.
        r'\bTOTAL\b\s*[:\-–]?\s*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{1,2})?)\b',
    ]
    # Priority 2: Rs. amounts written in words / suffix
    suffix_patterns = [
        r'(?:Rs\.?|INR|₹)\s*([\d,]{4,}(?:\.\d{1,2})?)\s*(?:only|/-|\b)',
        r'([\d,]{5,}(?:\.\d{1,2})?)\s*/\s*-',  # e.g. 32500/-
    ]

    found_explicit = []
    for pat in explicit_patterns:
        for m in re.finditer(pat, text, re.IGNORECASE | re.MULTILINE):
            v = _parse_amount(m.group(1))
            if v > 100:
                found_explicit.append(v)
    if found_explicit:
        if len(found_explicit) > 1:
            hi, lo = max(found_explicit), min(found_explicit)
            # If totals disagree by >5× the smallest value is almost certainly the real bill
            # total — the larger ones are drug-licence serials / PIN codes / GST numbers
            # that OCR incorrectly wrapped in a "TOTAL" context.
            if hi > lo * 5 and lo > 100:
                return round(lo, 2)
        return round(max(found_explicit), 2)


    found_suffix = []
    for pat in suffix_patterns:
        for m in re.finditer(pat, text, re.IGNORECASE):
            v = _parse_amount(m.group(1))
            if v > 100:
                found_suffix.append(v)
    if found_suffix:
        return round(max(found_suffix), 2)

    return 0.0


# ── Advanced Table Parser ─────────────────────────────────────────────────────

_NUM_MATCH_RE = re.compile(r'\b(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{4,}(?:\.\d{1,2})?)\b')
_CLEAN_SNO_RE = re.compile(r'^[\d\.\-\|\s]+')
_REJECT_ROW_RE = re.compile(
    r'\b(total|subtotal|grand|net\s*payable|balance|tax|gst|cgst|sgst|'
    r'discount|advance|deposit|'
    # Garbage from referral/discharge/pehchan cards:
    r'referral|dispensary|insurance\s*no|employer|registration\s*date|'
    r'date\s*of\s*birth|date\s*of\s*issue|validity|admission\s*date|'
    r'discharge\s*date|patient\s*name|name\s*of\s*patient|'
    r'address|beneficiary|claim\s*id|letterhead|mandatory\s*instructions|'
    r'signature|designation|stamp|insured\s*person)\b',
    re.IGNORECASE
)

# ── Item Category Classifier ─────────────────────────────────────────────────

_DISPOSABLE_WORDS = re.compile(
    r'\b(syringe|needle|iv\s*set|infusion\s*set|gloves?|mask|catheter|'
    r'suture|bandage|cotton|gauze|micropore|adhesive|plaster|urine\s*bag|urobag|'
    r'colostomy|ryles?\s*tube|nasogastric|ng\s*tube|feeding\s*tube|oxygen\s*mask|'
    r'nebulizer\s*(?:mask|kit)|drainage\s*tube|chest\s*(?:tube|drain)|cannula|venflon|veneport|'
    r'tegaderm|sterile|disposable|consumable|extension\s*(?:line|tubing)|stopcock|three\s*way|3-way|'
    r'suction\s*catheter|endotracheal\s*tube|et\s*tube|tracheostomy|scalp\s*vein|arterial\s*line|'
    r'underpads?|drawsheet|adult\s*diaper|alcohol\s*swab|spirit|dressing\s*bag|'
    r'spirometer|infusion\s*pump|10cc|5cc|2cc|20cc|50cc)\b',
    re.IGNORECASE
)
_IV_FLUID_WORDS = re.compile(
    r'\b(normal\s*saline|ns\b|ringer|rl\b|dns\b|d5\b|d5w\b|d10\b|d10w\b|d25\b|d25w\b|'
    r'dextrose|isolyte|isolyte-p|isolyte-m|kabilyte|sterofundin|voluven|'
    r'mannitol|haemaccel|gelofusine|albumin|human\s*albumin)\b',
    re.IGNORECASE
)
_BED_WORDS = re.compile(
    r'\b(bed\s*charge|bed\s*rent|ward\s*charge|room\s*charge|nursing\s*charge|'
    r'icu\s*charge|icu\s*bed|hdu\s*charge|hdu\s*bed|room\s*rent|accommodation|'
    r'ventilator\s*charge|monitor\s*charge|isolation\s*ward)\b',
    re.IGNORECASE
)
_CONSULT_WORDS = re.compile(
    r'\b(consultation|doctor\s*visit|physician|surgeon\s*visit|specialist\s*fee|'
    r'round|opd\s*charge|dr\.?\s*fee|anesthesia\s*fee|anesthetist\s*fee|duty\s*doctor|rmo\s*charge)\b',
    re.IGNORECASE
)
_LAB_WORDS = re.compile(
    r'\b(cbc|cbc\s*with|haemogram|urine\s*r/m|urine\s*re|ecg|x.?ray|mri|ct\s*scan|'
    r'ultrasound|usg|biopsy|culture|sensitivity|blood\s*test|hba1c|lipid|'
    r'thyroid|liver\s*function|kidney\s*function|lft|kft|rft|renal\s*function|'
    r'electrolyte|sodium|potassium|chloride|creatinine|bilirubin|sgot|sgpt|'
    r'troponin|procalcitonin|d-dimer|crp|c-reactive\s*protein|prothrombin|pt\s*inr|coagulation|'
    r'platelets?|haemoglobin|serum|plasma|lab\s*charge|pathology|radiology|imaging|tmt|echo|echocardiography|abg)\b',
    re.IGNORECASE
)
_ANTIBIOTIC_WORDS = re.compile(
    r'\b(ceftriaxone|amoxicillin|azithromycin|metronidazole|ciprofloxacin|'
    r'piperacillin|meropenem|vancomycin|linezolid|cefixime|levofloxacin|'
    r'clindamycin|gentamicin|ampicillin|co-?amoxiclav|doxycycline|cefuroxime|'
    r'cefpodoxime|cefoperazone|ceftazidime|imipenem|ertapenem|colistin|'
    r'rifampicin|isoniazid|ethambutol|pyrazinamide|fluconazole|itraconazole|'
    r'voriconazole|tinidazole|ornidazole|roxithromycin|clarithromycin|teicoplanin|'
    r'tigecycline|cefepime|faropenem|sulbactam|bactum|aztreonam|fosfomycin|daptomycin|tobramycin|'
    r'piptaz|tazact|monocef|taxim|zifi|ceftum|augmentin|clavam)\b',
    re.IGNORECASE
)

def _classify_description(desc: str) -> str:
    """Classify a bill line item description into a category."""
    if _IV_FLUID_WORDS.search(desc):
        return 'iv_fluid'
    if _DISPOSABLE_WORDS.search(desc):
        return 'disposable'
    if _BED_WORDS.search(desc):
        return 'bed_charge'
    if _CONSULT_WORDS.search(desc):
        return 'consultation'
    if _LAB_WORDS.search(desc):
        return 'lab'
    if _ANTIBIOTIC_WORDS.search(desc):
        return 'antibiotic'
    return 'medicine'  # default: pharmacy/medicine item


# ── Advanced Table Parser ─────────────────────────────────────────────────────

_NUM_MATCH_RE = re.compile(r'\b(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d{4,}(?:\.\d{1,2})?)\b')
_CLEAN_SNO_RE = re.compile(r'^[\d\.\-\|\s]+')
_REJECT_ROW_RE = re.compile(
    r'^\s*(?:total|subtotal|grand\s*total|net\s*payable|net\s*amount|balance\s*due|'
    r'tax|gst|cgst|sgst|igst|vat|discount|advance|deposit|paid|balance|'
    # Header/footer garbage
    r'referral|dispensary|employer|registration\s*date|validity|'
    r'date\s*of\s*birth|date\s*of\s*issue|admission\s*date|discharge\s*date|'
    r'patient\s*name|name\s*of\s*patient|address|beneficiary|claim\s*id|'
    r'letterhead|mandatory|signature|designation|stamp|insured\s*person|'
    # Table column headers
    r's\.?\s*no|sr\.?\s*no|sno|item\s*name|description|particulars|'
    r'medicine\s*name|qty|quantity|rate|unit\s*price|amount|total)\b',
    re.IGNORECASE
)


def _is_column_header_line(line: str) -> bool:
    """Return True if this line looks like a table column header row."""
    header_terms = [
        r'\bs\.?\s*no\b', r'\bsr\.?\s*no\b', r'\bitem\b', r'\bdescription\b',
        r'\bparticulars\b', r'\bqty\b', r'\bquantity\b', r'\brate\b',
        r'\bunit\b', r'\bamount\b', r'\btotal\b', r'\bprice\b',
        r'\bmedicine\b.*\bname\b', r'\bname\b.*\bmedicine\b',
    ]
    hits = sum(1 for p in header_terms if re.search(p, line, re.IGNORECASE))
    return hits >= 2  # Line has 2+ column header words → it's a header row



# ── Compiled noise patterns for performance ───────────────────────────────────

# Lines that are pure header/footer/address/contact info — never bill items
_NOISE_LINE_RE = re.compile(
    r'(?:'
    r'phone\s*[-:]|mobile\s*[-:]|mob\s*[-:]|tel\s*[-:]|fax\s*[-:]|'
    r'contact\s*[-:]|ph\s*[-:]|\+91[-\s]?\d{10}|0\d{2}[-\s]\d{7,8}|'
    r'\bopp\b|\bopp\.|\bnear\b|plot\s*no|survey\s*no|'
    r'\bpanvel\b|\bnavi\s*mumbai\b|\bmumbai\b|\bpune\b|\bthane\b|\bnagpur\b|'
    r'\bnashik\b|\baurangabad\b|\bsolapur\b|\bkolhapur\b|\bsatara\b|\bsangli\b|'
    r'\bvashi\b|\bbelapur\b|\bkhopoli\b|\bkharghar\b|\btaloja\b|'
    r'\bpincode\b|pin\s*-\s*\d{6}|'
    r'bus\s*stand|railway\s*station|bus\s*depot|marg\b|'
    r'nagar\b|colony\b|sector\b|building|bldg|'
    r'shop\s*no|gala\s*no|'
    r'\bgstin\b|cin\s*:|pan\s*no|dl\s*no|d\.l\.\s*no|'
    r'drug\s*lic|drug\s*license|license\s*no|lic\s*no|'
    r'reg\s*no\s*[:.]\s*mh|registration\s*no|'
    r'name\s+of\s+(?:the\s+)?patient|patient\s+name|insured\s+person|'
    r'insurance\s*no|ip\s*no\s*:|esic\s*no|policy\s*no|'
    r'authoris|authoriz|signature|seal|stamp|issued\s+by|prepared\s+by|'
    r'checked\s+by|approved\s+by|store\s+keeper|'
    r'medical\s+store|medicals\s+&\s+gen|medical\s+&\s+gen|chemist\b|'
    r'distributor|wholesaler|'
    r'for\s+the\s+period|period\s+from|'
    r'ipd\s*no\b|cr\s*no\b|uhid\b|'
    r'referral|submission|mieoesgbmission|card\s*no|pensioner|'
    r'age[/\s]*sex|sex\b|age\b\s*[:.]|gender|date\s*of\s*referral|referral\s*date|'
    r'proforma|annexure|p-ii|p2_bill|p6_form'
    r')',
    re.IGNORECASE
)

# Patterns for lines that are definitely part of the bill table
_TABLE_HEADER_RE = re.compile(
    r'(?:s\.?\s*no|sr\.?\s*no|sno|item|description|particulars|medicine\s*name|'
    r'product\s*name|drug\s*name).*(?:qty|quantity|rate|price|amount|mrp)',
    re.IGNORECASE
)


def _is_noise_line(line: str) -> bool:
    """Return True if this line is definitely NOT a bill item (address, header, contact, garbled OCR, etc.)."""
    line_lower = line.strip().lower()

    # 1. Regex-based noise detection
    if _NOISE_LINE_RE.search(line):
        return True

    # 2. Lines that start with Indian salutations followed by a name (patient header lines)
    if re.match(r'^\s*(?:mrs?\.?\s+|miss\s+|ms\.?\s+|shri\s+|smt\.?\s+|ku\.?\s+|dr\.?\s+)\w', line, re.IGNORECASE):
        return True

    # 3. Lines that are mostly numbers (ESIC/IPD/registration numbers, not items)
    # e.g. "1234567890123" or "D.L. No. 20/285901, 20C/285902"
    if re.match(r'^\s*[\d/\-.,\s]{10,}\s*$', line):
        return True

    # 4. Lines that have only 1-2 words and a number (bill number lines like "Bill No: 443464")
    if re.match(r'^\s*(?:bill|invoice|receipt|voucher)\s*(?:no|number|#)[\s:.]*[\w/\-]+\s*$', line, re.IGNORECASE):
        return True

    # 5. Short lines that look like dates only
    if re.match(r'^\s*(?:date\s*[:.]?\s*)?\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\s*$', line, re.IGNORECASE):
        return True

    # 6. Referral / Pensioner / Document header / OCR artifact noise lines
    if any(k in line_lower for k in [
        'referral', 'pensioner', 'card no', 'age/sex', 'submission', 'date of adm', 'date of dis',
        'cghs', 'edta', 'mrp.rs', 'for i.m.', 'use organisation', 'alas mrp', 'japon', 'bilbnor',
        'ofireras', 'sift ea'
    ]):
        return True

    # 7. Lines containing unclosed brackets or random OCR noise symbols
    if re.search(r'[\[\]\{\}\\\^\*\?~]{2,}', line) or re.search(r'\b[a-z]\s+[a-z]{1,2}\s*\[', line_lower):
        return True

    # 8. Short 1-4 word lines where all alphabetic words are <=2 chars (garbled OCR: 'a CS', 'ee se -&')
    words = line_lower.split()
    alpha_words = [re.sub(r'[^a-z]', '', w) for w in words]
    if 1 <= len(words) <= 4 and all(len(aw) <= 2 for aw in alpha_words if aw) \
            and not any(k in line_lower for k in ['tab', 'cap', 'inj', 'syp', 'iv', 'ns', 'rl', 'd5', 'bp']):
        return True

    # 9. Drug-license / registration number list lines, e.g. a wrapped continuation of
    # "D.L.No. 20/285901, 20B/285902 ... 20D/285904, 20F/94467, 21/285905, ND2/263020".
    # The label ("D.L.No") is often on the previous OCR'd line, so this continuation line
    # has no keyword to match on — but it's recognizable as 3+ short alphanumeric-prefixed
    # slash/number groups joined by commas, which is never a genuine bill row.
    if len(re.findall(r'\b[A-Za-z0-9]{1,4}\s*/\s*\d{4,7}\b', line)) >= 3:
        return True

    # 10. Place-name + 6-digit PIN code address fragments, e.g. "Panvel - 410206" /
    # OCR'd as "*Parivel 410206". A bare 6-digit integer with no decimal point directly
    # after a place-like word is a postal code, not a currency amount.
    if re.search(r'[A-Za-z]{4,}\W{0,3}\d{6}\b(?!\.\d)', line) and not re.search(r'(rs\.?|inr|\u20b9|total|amount|rate|qty)', line_lower):
        return True

    # 11. OCR-garbled patient/registration header fragments that slipped through keyword check:
    #     e.g. 'Name oftheCo: 2 SEC', 'Saemee Name of IP \K\SBV VI SOM', 'Name tthe Paton PP2ANNQ'
    if re.search(r'\b(name\s*(of|tthe|ofthe|oftheco)|paton|saemee|name\s+of\s+ip|oftheco)\b',
                 line_stripped, re.IGNORECASE):
        return True

    # 12. Lines whose every alphabetic word is <=2 letters: no real medicine/charge name has
    #     only micro-tokens (catches 'ee se -&', 'a CS' that escaped check #8 with 3 words).
    real_alpha_words = [aw for aw in alpha_words if aw]  # non-empty after stripping non-alpha
    if real_alpha_words and all(len(aw) <= 2 for aw in real_alpha_words) \
            and not any(k in line_lower for k in ['iv', 'ns', 'rl', 'd5', 'd10', 'bp']):
        return True

    return False


def _parse_bill_table_page(lines: list, filename: str, page_num: int) -> list:
    """
    Parse a single page's lines for bill items.

    KEY FIX: Uses table boundary detection.
    Only starts extracting line items AFTER finding a column header row
    (containing S.No, Description, Qty, Rate, Amount etc.).
    This prevents hospital letterhead, address, patient name, and phone
    number lines from being mistakenly treated as bill items.
    """
    items = []

    # ── Phase 1: Find where the item table actually starts ────────────────────
    table_start_idx = None
    for i, line in enumerate(lines):
        if _TABLE_HEADER_RE.search(line.strip()):
            table_start_idx = i
            break

    # If no explicit column header found, fall back to scanning the whole page
    # but with very strict noise filtering
    if table_start_idx is None:
        table_start_idx = 0
        strict_mode = True   # no header found → apply stricter filtering
    else:
        strict_mode = False  # header found → we're inside the item table

    # ── Phase 2: Parse only lines inside (or after) the table ─────────────────
    for line in lines[table_start_idx:]:
        line_stripped = line.strip()
        if not line_stripped or len(line_stripped) < 4:
            continue

        # Skip OCR separator artifacts
        if line_stripped.startswith(('---', '===', '***', '___', '...')):
            continue

        # Skip column header rows themselves
        if _is_column_header_line(line_stripped):
            continue

        # Skip known noise lines (address, phone, patient name, etc.)
        if _is_noise_line(line_stripped):
            continue

        # In strict mode (no header found), apply extra filters
        if strict_mode:
            line_lower = line_stripped.lower()
            # Skip any line mentioning a city, address keyword, or contact
            skip_kws = (
                'opp', 'near', 'stand', 'bus', 'station', 'plot', 'road',
                'panvel', 'mumbai', 'thane', 'pune', 'navi', 'vashi',
                'phone', 'mobile', 'tel', 'fax', 'email', 'www.',
                'gstin', 'gst no', 'pan:', 'dl no', 'd.l.', 'lic no',
                'mrs.', 'mr.', 'ms.', 'shri', 'smt.', 'dr.',
                'patient', 'insured', 'insurance', 'esic',
                'ipd', 'ward', 'admission', 'discharge',
                'for the period', 'date:', 'date :', 'bill no',
            )
            if any(kw in line_lower for kw in skip_kws):
                continue

        # ── Find all numeric values on this line ──────────────────────────────
        num_matches = list(_NUM_MATCH_RE.finditer(line_stripped))
        if not num_matches:
            continue

        vals = []
        for m in num_matches:
            try:
                vals.append(float(m.group(1).replace(',', '')))
            except ValueError:
                vals.append(0.0)

        # Filter to significant values (>= minimum item amount threshold)
        sig_matches = [(m, v) for m, v in zip(num_matches, vals) if v >= _MIN_ITEM_AMOUNT]
        if not sig_matches:
            continue

        # The rightmost significant number is the line's total claimed amount
        total_match, total_amount = sig_matches[-1]

        # Reject unrealistic amounts for a single line item.
        # Cap at 99,000 — PIN codes (e.g. 410206) and drug-license serials (e.g. 263020)
        # are the typical false positives that exceed this; legitimate single charges
        # (ICU 4590/day × 20 days = 91,800) stay safely under it.
        if total_amount >= 99_000.0 or total_amount <= 0.1:
            continue

        # Reject date/year false positive amounts (e.g. 2023, 2024, 2025, 2026) when line has date markers
        if 2020.0 <= total_amount <= 2030.0 and re.search(r'\d{1,2}[/\-.]\d{1,2}|date|referral|submission|adm|dis', line_stripped, re.IGNORECASE):
            continue

        # ── Math matching: Qty × Rate = Total ─────────────────────────────────
        qty = 1.0
        desc_end_idx = total_match.start()

        if len(sig_matches) >= 3:
            m3, v3 = sig_matches[-3]   # Qty
            m2, v2 = sig_matches[-2]   # Rate
            m1, v1 = sig_matches[-1]   # Total
            # Verify Qty × Rate ≈ Total (±5% tolerance for OCR rounding)
            if abs((v3 * v2) - v1) <= (v1 * 0.05) + 1.0 and 0.5 <= v3 <= 500:
                qty = v3
                desc_end_idx = m3.start()

        elif len(sig_matches) >= 2:
            m2, v2 = sig_matches[-2]
            # If second-last is a plausible integer quantity (0.5–500)
            if 0.5 <= v2 <= 500 and abs(v2 - round(v2)) < 0.01:
                qty = v2
                desc_end_idx = m2.start()

        desc = line_stripped[:desc_end_idx].strip()

        # ── Clean description ─────────────────────────────────────────────────
        desc = _CLEAN_SNO_RE.sub('', desc).strip()     # Remove leading S.No
        desc = re.sub(r'[\|\t]+', ' ', desc).strip()   # Pipes → spaces
        desc = re.sub(r'\s{2,}', ' ', desc).strip()    # Collapse spaces
        desc = desc.rstrip('|:.,-/').strip()            # Remove trailing punctuation

        # Must be at least 2 characters and not a rejected keyword
        if len(desc) < 2:
            continue
        if _REJECT_ROW_RE.search(desc):
            continue

        # Final check: description should have at least one letter and not be garbled OCR noise
        if not re.search(r'[A-Za-z]', desc):
            continue
        if re.search(r'[\[\]\{\}\\\^\*\?~]{2,}', desc) or len(re.sub(r'[^A-Za-z]', '', desc)) < 2:
            continue
        # Additional OCR noise filters: unmatched brackets, random fragments, or instruction fragments
        if desc.count('(') != desc.count(')') or desc.count('[') != desc.count(']'):
            continue
        if any(k in desc.lower() for k in ['bilbnor', 'japon', 'cghs 4', 'mrp.rs', 'for i.m.', 'edta 1.']):
            continue

        # Classify the item category and resolve Indian pharma brand name to generic name
        desc = resolve_brand_to_generic(desc)
        category = _classify_description(desc)

        items.append({
            "description": desc,
            "claimed": round(total_amount, 2),
            "approved": round(total_amount, 2),
            "deducted": 0.0,
            "reason": "",
            "quantity": round(qty, 3),
            "category": category,
            "source_pdf": filename,
            "source_page": page_num,
        })

    return items



def _extract_line_items_advanced(text: str, filename: str = "") -> list:
    """
    Multi-pass line item extractor for Indian hospital bill formats.
    Splits text into per-page sections, runs table parser on each page.
    Deduplicates items found on multiple pages.
    """
    items = []

    # Split text into per-page sections (produced by smart_extract_text_from_pdf)
    pages = re.split(r'---\s*Page\s*\d+.*?---', text, flags=re.IGNORECASE)

    for page_num, page_text in enumerate(pages, 1):
        page_lines = page_text.split('\n')
        page_items = _parse_bill_table_page(page_lines, filename, page_num)
        items.extend(page_items)

    # Deduplicate: same description + same amount on different pages is one item
    seen = set()
    unique_items = []
    for item in items:
        key = (item['description'].lower().strip()[:60], round(item['claimed'], 1))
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

    Two-stage vision pipeline for scanned pages:
      Stage 1 (moondream) — lightweight VL model transcribes each image to clean text
      Stage 2 (esic-claim-ai) — main model extracts structured JSON from combined text
    This avoids sending images to the heavy 7B model (which times out on CPU machines)
    while still getting accurate data from scanned pages.
    """
    system_prompt = _build_bill_system_prompt(is_nabh)

    # ── Stage 1: Moondream transcription for scanned pages ────────────────────
    moondream_text = ""
    if page_images and _OLLAMA_VISION_MODEL:
        transcriptions = []
        for i, img_bytes in enumerate(page_images[:6]):  # cap at 6 pages
            try:
                img_b64 = base64.b64encode(img_bytes).decode("ascii")
                page_text = _moondream_transcribe_image(img_b64)
                if page_text:
                    transcriptions.append(f"--- Vision Page {i+1} ---\n{page_text}")
                    logger.info(f"Moondream transcribed page {i+1} ({len(page_text)} chars)")
            except Exception as e:
                logger.warning(f"Moondream transcription page {i+1}: {e}")
        if transcriptions:
            moondream_text = "\n".join(transcriptions)

    # ── Stage 2: Build combined prompt for esic-claim-ai ─────────────────────
    # Prefer moondream text (clean, accurate) over raw OCR (garbled for scanned pages).
    if moondream_text:
        combined = (
            f"SCANNED BILL — vision-transcribed text (use this preferentially):\n"
            f"{moondream_text}\n\n"
            f"OCR text (use only if vision text is incomplete):\n"
            f"{text[:4000]}"
        )
    else:
        combined = text

    truncated = combined[:14000] if len(combined) > 14000 else combined
    prompt = f"Bill text:\n{truncated}"

    # No longer send images to esic-claim-ai (7B VL times out on CPU);
    # moondream already handled the image content above.
    return _ollama_extract_json(prompt, system_prompt, images=None)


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

    # --- Step 1: Ollama LLM pass (your trained model) — tried FIRST when enabled,
    # since it is far more reliable on messy/OCR'd bills than the raw regex table
    # parser below. Previously the regex algorithm ran first and returned immediately
    # on ANY non-empty (but possibly garbled) result, so Ollama was almost never
    # actually consulted even with OLLAMA_ENABLED=true. ---
    if _OLLAMA_ENABLED:
        try:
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
                    for df in ("admission_date", "discharge_date"):
                        if ollama_result.get(df):
                            ollama_result[df] = normalize_date(str(ollama_result[df]))
                    _record_extraction(True, "ollama")
                    return ollama_result
        except Exception as e:
            logger.warning(f"Ollama bill extraction failed ({filename}): {e}")

    # --- Step 2: Ultra-fast local regex/table algorithm (~0.02s) ---
    # Used directly when Ollama is disabled, or as a fallback when Ollama returned
    # nothing usable. Guard against runaway/garbled totals: if the itemized sum is
    # implausibly large (e.g. OCR noise picked up as an "amount"), don't trust it —
    # treat it the same as a failed extraction so it doesn't silently produce a
    # wildly wrong claimed_amount.
    try:
        algo_result = _algo_extract_bill(text, filename)
        if algo_result and algo_result.get("line_items") and len(algo_result["line_items"]) >= 1:
            if algo_result.get("claimed_amount", 0.0) <= 2_000_000:
                _record_extraction(True, "local_algo")
                return algo_result
            else:
                logger.warning(
                    f"Local algo produced an implausible claimed_amount "
                    f"({algo_result.get('claimed_amount')}) for {filename}; discarding."
                )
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

    # Extract line items using advanced parser
    items = _extract_line_items_advanced(text, filename)
    result["line_items"] = items

    # Extract total claimed amount
    extracted_total = _extract_total_amount(text)
    item_total = round(sum(it.get("claimed", 0.0) for it in items if isinstance(it.get("claimed"), (int, float))), 2)

    # Sanity check total claimed amount against itemized total
    if item_total > 0:
        if extracted_total == 0.0 or extracted_total > (item_total * 2.5):
            result["claimed_amount"] = item_total
        else:
            result["claimed_amount"] = extracted_total
    else:
        result["claimed_amount"] = extracted_total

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
            
            # Robust model matching (handles tag variations like :latest)
            def _is_model_present(target, available):
                t_norm = target.lower().strip()
                t_base = t_norm.split(":")[0]
                for a in available:
                    a_norm = a.lower().strip()
                    if t_norm == a_norm or t_base == a_norm.split(":")[0]:
                        return True
                return False

            if not _is_model_present(_OLLAMA_MODEL, models) and models:
                status["error"] = (
                    f"Model '{_OLLAMA_MODEL}' not found. "
                    f"Available: {', '.join(models[:5])}"
                )
    except Exception as e:
        status["error"] = f"Cannot reach Ollama at {_OLLAMA_URL}: {e}"

    return status