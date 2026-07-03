from pydantic import BaseModel, field_validator
from typing import Optional, List, Dict, Any
from datetime import date
import uuid
import time

class ClaimSubmission(BaseModel):
    claim_number   : str
    hospital_name  : str
    admission_date : date
    discharge_date : date
    claimed_amount : float
    rule_set       : str = "ESIC Rules"
    priority       : str = "Normal"

    @field_validator("discharge_date")
    def discharge_after_admission(cls, v, info):
        if "admission_date" in info.data and v < info.data["admission_date"]:
            raise ValueError("Discharge must be after admission date")
        return v

    @field_validator("claimed_amount")
    def amount_positive(cls, v):
        if v <= 0:
            raise ValueError("Claimed amount must be positive")
        return v


# ── Batch Validation Helper Functions ─────────────────────────────────────────

class BatchValidationResult(BaseModel):
    filename: str
    status: str  # "success", "error", "failed"
    verification_id: Optional[str] = None
    verdict: Optional[str] = None
    approved_amount: float = 0
    deducted_amount: float = 0
    errors: List[str] = []
    warnings: List[str] = []
    summary: Optional[str] = None
    extraction_method: Optional[str] = None
    extraction_pages: Optional[int] = None
    time_taken_s: Optional[float] = None


class BatchSummary(BaseModel):
    total_files: int
    processed: int
    successful: int
    failed: int
    total_approved_amount: float
    total_deducted_amount: float
    rule_set: str
    priority: str
    hospital_name: str


async def validate_batch_claim(
    file_content: bytes,
    filename: str,
    rule_set: str = "ESIC Rules",
    hospital_name: str = None,
    priority: str = "Normal",
    claim_number: str = None
) -> Dict[str, Any]:
    """
    Validate a single claim file as part of batch processing.
    This function extracts text from the file and validates it against ESIC rules.
    """
    from extractor import extract_text_from_pdf
    from rules_engine import apply_esic_rules
    
    t0 = time.time()
    
    try:
        # Extract text from PDF
        try:
            extracted = extract_text_from_pdf(file_content, filename)
        except ValueError as e:
            return {
                "filename": filename,
                "status": "error",
                "errors": [str(e)],
                "verification_id": None,
                "approved_amount": 0,
                "deducted_amount": 0
            }
        
        # Prepare claim metadata
        claim_meta = {
            "claim_number": claim_number or f"BATCH-{uuid.uuid4().hex[:8].upper()}",
            "hospital_name": hospital_name or "Unknown Hospital",
            "admission_date": "",
            "discharge_date": "",
            "claimed_amount": 0,
            "rule_set": rule_set,
        }
        
        # Apply ESIC rules to extracted text
        try:
            # This is a simplified validation - in production, you'd parse line items from extracted text
            validation_result = apply_esic_rules(extracted["text"], claim_meta)
        except Exception as e:
            # Fallback validation with blanket deduction
            validation_result = {
                "verdict": "Accepted with Deduction",
                "approved_amount": 0,
                "deducted_amount": 0,
                "summary": f"Validation error: {str(e)}. Using blanket deduction.",
                "line_items": [],
                "flags": ["Validation error occurred"],
                "recommendations": ["Please review this claim manually"]
            }
        
        # Generate verification ID
        verification_id = (
            f"BATCH-{date.today().strftime('%Y%m%d')}"
            f"-{uuid.uuid4().hex[:6].upper()}"
        )
        
        # Determine status
        status = "success"
        errors = []
        warnings = validation_result.get("flags", [])
        
        if validation_result.get("verdict") == "Rejected":
            status = "failed"
            errors = ["Claim rejected based on validation rules"]
        
        return {
            "filename": filename,
            "status": status,
            "verification_id": verification_id,
            "verdict": validation_result.get("verdict", "Unknown"),
            "approved_amount": validation_result.get("approved_amount", 0),
            "deducted_amount": validation_result.get("deducted_amount", 0),
            "errors": errors,
            "warnings": warnings,
            "summary": validation_result.get("summary", ""),
            "extraction_method": extracted.get("method", "unknown"),
            "extraction_pages": extracted.get("total_pages", 0),
            "time_taken_s": round(time.time() - t0, 1),
            "line_items": validation_result.get("line_items", [])
        }
        
    except Exception as e:
        return {
            "filename": filename,
            "status": "error",
            "errors": [str(e)],
            "verification_id": None,
            "verdict": "Error",
            "approved_amount": 0,
            "deducted_amount": 0,
            "warnings": [],
            "summary": f"Processing error: {str(e)}",
            "time_taken_s": round(time.time() - t0, 1)
        }


async def process_batch_claims(
    files_data: List[tuple],  # list of (file_content, filename)
    rule_set: str = "ESIC Rules",
    hospital_name: str = None,
    priority: str = "Normal"
) -> Dict[str, Any]:
    """
    Process multiple claim files in batch.
    
    Args:
        files_data: List of tuples containing (file_content, filename)
        rule_set: Rules to apply (ESIC Rules, CGHS New, CGHS Old)
        hospital_name: Hospital name to apply to all claims
        priority: Priority level (Normal, High, Urgent)
    
    Returns:
        Dictionary containing batch summary and individual results
    """
    results = []
    
    for file_content, filename in files_data:
        # Validate file type
        if not filename.lower().endswith('.pdf'):
            results.append({
                "filename": filename,
                "status": "error",
                "errors": [f"Unsupported file type: {filename}. Only PDF files are supported."],
                "verification_id": None,
                "approved_amount": 0,
                "deducted_amount": 0
            })
            continue
        
        # Process the claim
        result = await validate_batch_claim(
            file_content=file_content,
            filename=filename,
            rule_set=rule_set,
            hospital_name=hospital_name,
            priority=priority
        )
        results.append(result)
    
    # Calculate batch summary
    success_count = sum(1 for r in results if r.get("status") == "success")
    error_count = sum(1 for r in results if r.get("status") == "error")
    failed_count = sum(1 for r in results if r.get("status") == "failed")
    total_approved = sum(r.get("approved_amount", 0) for r in results)
    total_deducted = sum(r.get("deducted_amount", 0) for r in results)
    
    return {
        "batch_summary": {
            "total_files": len(files_data),
            "processed": len(results),
            "successful": success_count,
            "failed": error_count + failed_count,
            "total_approved_amount": round(total_approved, 2),
            "total_deducted_amount": round(total_deducted, 2),
            "rule_set": rule_set,
            "priority": priority,
            "hospital_name": hospital_name or "Multiple Hospitals"
        },
        "results": results
    }


# ── Helper function to apply rules to extracted text ─────────────────────────

def apply_esic_rules(extracted_text: str, claim_meta: dict) -> dict:
    """
    Apply ESIC validation rules to extracted bill text.
    This is a simplified version - in production, you'd parse actual line items.
    """
    from rules_engine import ESIC_RULES
    
    # Parse claimed amount from metadata or extract from text
    claimed_amount = float(claim_meta.get("claimed_amount", 0))
    
    # If no claimed amount provided, try to extract from text
    if claimed_amount == 0:
        # Simple extraction - look for total amount patterns
        import re
        total_patterns = [
            r'[Tt]otal\s*[Aa]mount\s*:?\s*Rs\.?\s*(\d+(?:\.\d+)?)',
            r'[Gg]rand\s*[Tt]otal\s*:?\s*Rs\.?\s*(\d+(?:\.\d+)?)',
            r'[Bb]ill\s*[Aa]mount\s*:?\s*Rs\.?\s*(\d+(?:\.\d+)?)',
            r'[Nn]et\s*[Pp]ayable\s*:?\s*Rs\.?\s*(\d+(?:\.\d+)?)'
        ]
        for pattern in total_patterns:
            match = re.search(pattern, extracted_text)
            if match:
                claimed_amount = float(match.group(1))
                break
    
    # Apply blanket deduction (10% as per ESIC rules)
    blanket_deduction_percent = ESIC_RULES.get("blanket_pharmacy_deduction", 10)
    approved_amount = claimed_amount * (1 - blanket_deduction_percent / 100)
    deducted_amount = claimed_amount - approved_amount
    
    # Check for disposable items (should be deducted)
    disposables_found = []
    for disposable in ESIC_RULES.get("disposable_patterns", []):
        if disposable.lower() in extracted_text.lower():
            disposables_found.append(disposable)
    
    if disposables_found:
        # Additional deduction for disposables
        extra_deduction = claimed_amount * 0.05  # Assume 5% of claim is disposables
        approved_amount -= extra_deduction
        deducted_amount += extra_deduction
    
    # Generate flags
    flags = []
    if disposables_found:
        flags.append(f"Disposable items found: {', '.join(disposables_found[:3])}")
    
    # Check for high antibiotics
    antibiotic_threshold = ESIC_RULES.get("antibiotic_threshold", 750)
    if antibiotic_threshold in extracted_text:
        flags.append(f"High-value antibiotics detected - manual verification recommended")
    
    # Determine verdict
    if deducted_amount > claimed_amount * 0.3:  # More than 30% deduction
        verdict = "Partially Accepted - High Deduction"
    elif deducted_amount > 0:
        verdict = "Accepted with Deduction"
    else:
        verdict = "Accepted"
    
    return {
        "verdict": verdict,
        "approved_amount": round(approved_amount, 2),
        "deducted_amount": round(deducted_amount, 2),
        "summary": f"Claim validated with {blanket_deduction_percent}% blanket deduction. {len(disposables_found)} disposable items identified.",
        "line_items": [
            {
                "description": "Pharmacy & Consumables",
                "claimed": round(claimed_amount, 2),
                "approved": round(approved_amount, 2),
                "deducted": round(deducted_amount, 2),
                "reason": f"{blanket_deduction_percent}% blanket deduction applied"
            }
        ],
        "flags": flags,
        "recommendations": [
            "Ensure all disposable items are properly documented",
            "Verify antibiotic necessity for high-value items"
        ] if flags else ["Claim processed successfully"]
    }


# ── Validation Functions for Individual Claims ───────────────────────────────

def validate_claim_number(claim_number: str) -> bool:
    """Validate claim number format"""
    if not claim_number or len(claim_number) < 4:
        return False
    return True


def validate_hospital_name(hospital_name: str) -> bool:
    """Validate hospital name"""
    if not hospital_name or len(hospital_name) < 3:
        return False
    return True


def validate_dates(admission_date: date, discharge_date: date) -> tuple[bool, str]:
    """Validate admission and discharge dates"""
    if discharge_date < admission_date:
        return False, "Discharge date must be after admission date"
    
    # Check if stay is too long (more than 30 days without extension)
    stay_days = (discharge_date - admission_date).days
    if stay_days > 30:
        return True, f"Warning: Stay of {stay_days} days may require extension approval"
    
    return True, ""


def calculate_expected_approval(claimed_amount: float, stay_days: int) -> dict:
    """
    Calculate expected approval amount based on ESIC rules
    """
    # Simplified calculation
    max_room_charges = 1500  # Rs per day for general ward
    max_nursing_charges = 500  # Rs per day
    max_consultation = 350  # Rs per day
    
    max_allowable = (max_room_charges + max_nursing_charges + max_consultation) * stay_days
    pharmacy_allowance = claimed_amount * 0.7  # Assume 70% of claim is pharmacy
    
    expected_approval = min(claimed_amount, max_allowable + pharmacy_allowance * 0.9)
    
    return {
        "expected_approval": round(expected_approval, 2),
        "expected_deduction": round(claimed_amount - expected_approval, 2),
        "max_allowable_daily": max_allowable / stay_days if stay_days > 0 else 0
    }