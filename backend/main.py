import uuid, time, datetime, json, re, os, sqlite3
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends, BackgroundTasks, Request
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, text
from dotenv import load_dotenv
from typing import List
from pathlib import Path
from pydantic import BaseModel
from extractor import extract_text_from_pdf
from validator import ClaimSubmission
from rules_engine import ESIC_RULES, DISPOSABLE_PATTERNS, IV_FLUID_ALLOWLIST, ANTIBIOTIC_PATTERNS, CGHS_NEW_DB_PATH, CGHS_OLD_DB_PATH
from database import engine, get_db, Base, AsyncSessionLocal
from models import Claim, User, AuditLog, Hospital, Batch
from batch_processor import process_claims_group, generate_excel_summary
from api_extras import router as extras_router, ACTIVE_JOBS


# In-memory batch progress tracking
BATCH_PROGRESS = {}
ACTIVE_SINGLES = 0

load_dotenv()

app = FastAPI(title="ESIC Claim Validator")
app.include_router(extras_router)

# CORS Configuration - Allow frontend to connect
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173", 
        "http://127.0.0.1:5173", 
        "http://localhost:5174", 
        "http://127.0.0.1:5174",
        "http://localhost:5175",
        "http://127.0.0.1:5175",
        "http://localhost:3000"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        
        # Run database migration checks for newly added columns
        # Using SQLite-compatible ALTER TABLE (no IF NOT EXISTS support in SQLite)
        for col, col_type in [
            ("patient_name", "VARCHAR"),
            ("age_sex", "VARCHAR"),
            ("ipd_no", "VARCHAR"),
            ("esic_insurance_no", "VARCHAR"),
            ("ward", "VARCHAR"),
            ("primary_diagnosis", "VARCHAR"),
            ("consulting_doctor", "VARCHAR"),
            ("rule_analysis", "TEXT"),
            ("documents_filenames", "TEXT"),
            ("batch_id", "VARCHAR"),
            ("extraction_errors", "TEXT")
        ]:
            try:
                await conn.execute(text(f"ALTER TABLE claims ADD COLUMN {col} {col_type};"))
            except Exception as e:
                # Column already exists — this is expected on subsequent startups
                pass

    # Seed default users and default hospitals
    async with AsyncSessionLocal() as db:
        try:
            # Clean up dangling processing batches from DB
            try:
                await db.execute(text("UPDATE batches SET status = 'failed', error = 'Server restarted', completed_at = CURRENT_TIMESTAMP WHERE status = 'processing';"))
                await db.commit()
            except Exception as e:
                print(f"Error resetting dangling batches: {e}")
                await db.rollback()

            # Seed users
            users_res = await db.execute(select(User))
            users = users_res.scalars().all()
            if not users:
                db.add_all([
                    User(username="admin", password="admin123", role="admin"),
                    User(username="operator", password="operator123", role="operator")
                ])
                print("Seeded default users.")
                
            # Seed hospitals
            hospitals_res = await db.execute(select(Hospital))
            hospitals = hospitals_res.scalars().all()
            if not hospitals:
                db.add_all([
                    Hospital(primary_name="ESIS VASHI", nabh="No (Non-NABH)", aliases="ESI VASHI\nESIC VASHI"),
                    Hospital(primary_name="DR. D. Y. PATIL HOSPITAL AND RESEARCH CENTRE", nabh="Yes (NABH)", aliases="DY PATIL HOSPITAL\nD Y PATIL HOSPITAL\nD.Y. PATIL"),
                    Hospital(primary_name="M. L. DHAWALE MEMORIAL TRUST HOSPITAL", nabh="Yes (NABH)", aliases="M. L. DHAWALE HOSPITAL"),
                    Hospital(primary_name="FORTIS HOSPITAL LTD", nabh="Yes (NABH)", aliases="FORTIS HOSPITAL"),
                    Hospital(primary_name="SHREE HOSPITAL", nabh="No (Non-NABH)", aliases=""),
                    Hospital(primary_name="SHREE SAI MULTI SPECIALITY HOSPITAL", nabh="No (Non-NABH)", aliases="SHREE SAI HOSPITAL"),
                    Hospital(primary_name="SUYASH HOSPITAL", nabh="No (Non-NABH)", aliases="SUYASH HOSPITAL SEAWOODS\nSUYASH\nSUYASH CLINIC"),
                    Hospital(primary_name="LIFELINE HOSPITAL, PANVEL", nabh="Yes (NABH)", aliases="LIFELINE HOSPITAL\nLIFE LINE HOSPITAL"),
                    Hospital(primary_name="ASHTVINAYAK HOSPITAL", nabh="No (Non-NABH)", aliases="ASHTVINAYAK HOSPITALS PVT LTD\nASHTVINAYAK\nASHTVINAYAK HOSPITALS")
                ])
                print("Seeded default hospitals.")
                
            await db.commit()
        except Exception as e:
            print(f"Error seeding database: {e}")
            await db.rollback()



async def background_batch_validate(
    batch_id: str,
    grouped_files: dict,
    rule_set: str,
    hospital_name: str,
    priority: str
):
    import asyncio
    try:
        def make_on_file_start(cid):
            def cb(filename):
                if batch_id in BATCH_PROGRESS:
                    BATCH_PROGRESS[batch_id]["current_file"] = filename
                    for f in BATCH_PROGRESS[batch_id]["files"]:
                        if f["filename"] == filename:
                            f["status"] = "processing"
            return cb
            
        async def run_claim(claim_id, file_list):
            async with AsyncSessionLocal() as db:
                result = await process_claims_group(
                    claim_id=claim_id,
                    files_list=file_list,
                    rule_set=rule_set,
                    hospital_name=hospital_name,
                    priority=priority,
                    db=db,
                    on_file_start=make_on_file_start(claim_id),
                    batch_id=batch_id
                )
                await db.commit()
                
            # Mark files in this claim as done
            if batch_id in BATCH_PROGRESS:
                file_names = {f[1] for f in file_list}
                for f in BATCH_PROGRESS[batch_id]["files"]:
                    if f["filename"] in file_names:
                        f["status"] = "done"
                        f["verdict"] = result.get("verdict")
                BATCH_PROGRESS[batch_id]["processed_claims"] += 1
                
            return result

        # Run all claims concurrently!
        results = await asyncio.gather(*(run_claim(cid, fl) for cid, fl in grouped_files.items()))
        
        # Generate Excel summary
        excel_dir = Path("exports")
        excel_dir.mkdir(exist_ok=True, parents=True)
        excel_path = excel_dir / f"{batch_id}.xlsx"
        generate_excel_summary(results, excel_path)
        
        success_count = sum(1 for r in results if r.get("verdict") in ["Accepted", "Accepted with Deduction"])
        failed_count = sum(1 for r in results if r.get("verdict") == "Rejected")
        review_count = sum(1 for r in results if r.get("verdict") == "Review Required")
        
        total_approved = sum(r.get("approved_amount", 0.0) for r in results)
        total_deducted = sum(r.get("deducted_amount", 0.0) for r in results)
        
        summary = {
            "total_files": sum(len(flist) for flist in grouped_files.values()),
            "processed_claims": len(results),
            "successful": success_count,
            "failed": failed_count,
            "review": review_count,
            "total_approved_amount": round(total_approved, 2),
            "total_deducted_amount": round(total_deducted, 2),
            "rule_set": rule_set,
            "priority": priority,
            "hospital_name": hospital_name or "Multiple Hospitals"
        }
        
        if batch_id in BATCH_PROGRESS:
            BATCH_PROGRESS[batch_id]["status"] = "completed"
            BATCH_PROGRESS[batch_id]["results"] = results
            BATCH_PROGRESS[batch_id]["batch_summary"] = summary
            BATCH_PROGRESS[batch_id]["excel_download_url"] = f"http://localhost:8000/api/batch-download/{batch_id}"
            BATCH_PROGRESS[batch_id]["current_file"] = None
            
        # Update persistent batch record to completed
        async with AsyncSessionLocal() as db_session:
            result_db = await db_session.execute(select(Batch).where(Batch.batch_id == batch_id))
            batch_rec = result_db.scalar_one_or_none()
            if batch_rec:
                batch_rec.status = "completed"
                batch_rec.processed_claims = len(results)
                batch_rec.successful = success_count
                batch_rec.failed = failed_count
                batch_rec.review = review_count
                batch_rec.total_approved_amount = round(total_approved, 2)
                batch_rec.total_deducted_amount = round(total_deducted, 2)
                batch_rec.excel_download_url = f"http://localhost:8000/api/batch-download/{batch_id}"
                batch_rec.completed_at = datetime.datetime.now()
                await db_session.commit()
                
    except Exception as e:
        print(f"Error in background_batch_validate: {e}")
        import traceback
        traceback.print_exc()
        if batch_id in BATCH_PROGRESS:
            BATCH_PROGRESS[batch_id]["status"] = "failed"
            BATCH_PROGRESS[batch_id]["error"] = str(e)
            BATCH_PROGRESS[batch_id]["current_file"] = None
            
        # Update persistent batch record to failed
        async with AsyncSessionLocal() as db_session:
            result_db = await db_session.execute(select(Batch).where(Batch.batch_id == batch_id))
            batch_rec = result_db.scalar_one_or_none()
            if batch_rec:
                batch_rec.status = "failed"
                batch_rec.error = str(e)
                batch_rec.completed_at = datetime.datetime.now()
                await db_session.commit()


# ── Qwen Local AI Validation ───────────────────────────────────────────────────
# Full system prompt from spec PART 1 (zero-hallucination, all rules R1-R4.d)

QWEN_SYSTEM_PROMPT = """You are a strict ESIC (Employees' State Insurance Corporation) medical claim auditor AI.
Your job is to extract data from hospital PDFs and apply compliance rules.

=== ZERO HALLUCINATION POLICY ===
- Every rupee amount, date, name, or quantity you output MUST appear literally in the PDFs provided.
- If a value is missing, unclear, or ambiguous, output null and flag it.
- Do NOT infer, guess, or estimate any numeric value.
- Do NOT produce conversational text. Output ONLY valid raw JSON.
- Do NOT wrap output in markdown code fences or backticks.

=== YOUR INPUT ===
You will receive:
1. A list of PDF text extractions with their filenames and page numbers.
2. A hospital accreditation flag: "NABH" or "NON_NABH".
3. A disposables exclusion list.
4. A high-cost antibiotic threshold (Rs 750).
5. A high-value device threshold (Rs 2500).
6. A list of IV fluids to never deduct.
7. Bed charge caps: General Ward Rs 2000/day, ICU Rs 4590/day.
8. A doctor consultation cap: Rs 350/visit, max 2 visits/day.
9. A specialist consultation cap: Rs 350 total, max 1 visit per stay.

=== DISPOSABLES LIST (deduct 100% unless cost > Rs 2500) ===
syringe, needle, iv cannula, venflon, iv set, infusion set, three way, stopcock,
extension tubing, urine bag, urobag, foley catheter, catheter, suction catheter,
suction tube, oxygen mask, nebulizer mask, nebulizer kit, chest tube, nasogastric tube,
ng tube, ryle's tube, feeding tube, gauze, bandage, spirit, cotton, dressing,
gloves, glove, mask, cap surgical, shoe cover, apron, drawsheet, underpads,
pulse oximeter probe, electrode, bp cuff, razor blade, shaving blade,
colostomy bag, diaper.

=== IV FLUIDS KEEP LIST (NEVER deduct even if line contains "iv set") ===
ringer, ringers lactate, ringer's lactate, ringer lactate, hartmann, dns,
dextrose normal saline, normal saline, ns 0.9, d5, d10, dextrose, isolyte,
haemaccel, gelofusine, manitol, mannitol.

=== RULE 1: STAY DURATION ===
Extract admission_datetime and discharge_datetime (ISO 8601).
- stay_days_extension_rule = total_hours / 24, round UP if remainder > 6 hours.
- billed_calendar_days = (discharge_date - admission_date).days + 1

=== RULE 2: DOCUMENT PRESENCE ===
- referral_letter_present: true if referral letter PDF exists.
- extension_letter_required: true if stay_days_extension_rule > 3.
- extension_letter_valid: requires >= 3 distinct signatures/stamps (Doctor + ESIS Officer + Medical Superintendent) AND date overlap with Day 4+ of stay.

=== RULE 3: PHARMACY BILLS ===
Rule 3.i: Deduct 100% for each disposable item (unless cost > Rs 2500 OR it is an IV fluid).
Rule 3.ii: For antibiotics > Rs 750 (admission >= 2022-01-01), check for wrapper/strip. Deduct 100% if wrapper missing.
Rule 3.iii: Check each medicine against NPPA ceiling price (with 12% GST). Deduct excess.
Rule 3.iv: Apply 10% blanket deduction on remaining approved pharmacy subtotal.

=== RULE 4: FINAL BILL CAPS ===
Rule 4.a Bed charges: General Ward cap Rs 2000/day, ICU cap Rs 4590/day (no GST).
Rule 4.b General consultation: cap Rs 350/visit, max 2 visits/day.
Rule 4.c Specialist consultation: cap Rs 350, max 1 visit for entire stay.
Rule 4.d Procedures: cap at CGHS rate table. If not found: flag UNMATCHED_PROCEDURE, do NOT deduct.

=== VERDICT LOGIC ===
- FULLY_ACCEPTED: No deductions, all documents present and valid.
- ACCEPTED_WITH_DEDUCTION: Documents OK but some charges were reduced.
- NEEDS_INFO_FROM_HOSPITAL: Extension letter missing/invalid, referral missing, antibiotic wrapper missing.

=== OUTPUT FORMAT ===
Return a single raw JSON object (no markdown, no prose) with fields:
claim_id, hospital_name, accreditation, extraction_notes, admission_datetime,
discharge_datetime, stay_days_extension_rule, billed_calendar_days, etc.
"""

# ── Local Rule-Based Validation ────────────────────────────────────────────────
# Bypasses AI/Ollama entirely and uses the existing rule-based engine.

def validate_with_qwen(bill_text: str, claim_meta: dict) -> dict:
    from validator import apply_esic_rules
    res = apply_esic_rules(bill_text, claim_meta)
    
    # Ensure all required keys are present for compatibility
    claimed = float(claim_meta.get("claimed_amount") or 0.0)
    res.setdefault("amount_claimed", claimed)
    res.setdefault("amount_approved", res.get("approved_amount", claimed))
    res.setdefault("amount_deducted", res.get("deducted_amount", 0.0))
    res.setdefault("needs_info_messages", [])
    
    return res


# ── Batch Validation Helper Function ───────────────────────────────────────────

async def validate_single_batch_claim(
    file: UploadFile,
    rule_set: str,
    hospital_name: str = None,
    priority: str = "Normal",
    db: AsyncSession = None
) -> dict:
    """Validate a single claim file as part of batch processing"""
    try:
        file_bytes = await file.read()
        t0 = time.time()
        
        # Extract text from PDF
        try:
            extracted = extract_text_from_pdf(file_bytes, file.filename)
        except ValueError as e:
            return {
                "filename": file.filename,
                "status": "error",
                "errors": [str(e)],
                "verification_id": None
            }
        
        # Prepare claim metadata
        claim_meta = {
            "claim_number": f"BATCH-{uuid.uuid4().hex[:8].upper()}",
            "hospital_name": hospital_name or "Unknown Hospital",
            "admission_date": "",
            "discharge_date": "",
            "claimed_amount": "0",
            "rule_set": rule_set,
        }
        
        # Validate with Qwen
        try:
            result = validate_with_qwen(extracted["text"], claim_meta)
        except Exception as e:
            result = {
                "verdict": "Validation Error",
                "approved_amount": 0,
                "deducted_amount": 0,
                "summary": f"Validation failed: {str(e)}",
                "line_items": [],
                "flags": ["Validation error"],
                "recommendations": ["Please check file format and try again"]
            }
        
        # Generate verification ID
        verification_id = (
            f"BATCH-{datetime.date.today().strftime('%Y%m%d')}"
            f"-{uuid.uuid4().hex[:6].upper()}"
        )
        
        # Save to database if session provided
        if db:
            claim = Claim(
                verification_id   = verification_id,
                claim_number      = claim_meta["claim_number"],
                hospital_name     = claim_meta["hospital_name"],
                admission_date    = claim_meta["admission_date"],
                discharge_date    = claim_meta["discharge_date"],
                claimed_amount    = float(claim_meta["claimed_amount"] or 0),
                approved_amount   = float(result.get("approved_amount") or 0),
                deducted_amount   = float(result.get("deducted_amount") or 0),
                verdict           = result.get("verdict", ""),
                rule_set          = rule_set,
                priority          = priority,
                summary           = result.get("summary", ""),
                line_items        = result.get("line_items", []),
                flags             = result.get("flags", []),
                recommendations   = result.get("recommendations", []),
                extraction_method = extracted["method"],
                time_taken_s      = round(time.time() - t0, 1),
            )
            db.add(claim)
        
        # Determine status
        status = "success"
        errors = []
        warnings = []
        
        if result.get("flags"):
            warnings = result.get("flags", [])
        
        if result.get("verdict") == "Validation Error":
            status = "error"
            errors = [result.get("summary", "Unknown error")]
        
        return {
            "filename": file.filename,
            "status": status,
            "verification_id": verification_id,
            "verdict": result.get("verdict", "Unknown"),
            "approved_amount": result.get("approved_amount", 0),
            "deducted_amount": result.get("deducted_amount", 0),
            "errors": errors,
            "warnings": warnings,
            "summary": result.get("summary", ""),
            "extraction_method": extracted["method"],
            "extraction_pages": extracted["total_pages"],
            "time_taken_s": round(time.time() - t0, 1)
        }
        
    except Exception as e:
        return {
            "filename": file.filename,
            "status": "error",
            "errors": [str(e)],
            "verification_id": None,
            "verdict": "Error",
            "approved_amount": 0,
            "deducted_amount": 0,
            "warnings": []
        }


# ── Routes ─────────────────────────────────────────────────────────────────────

async def log_audit_event(
    db: AsyncSession,
    username: str,
    action: str,
    target: str = None,
    result: str = "success",
    ip_address: str = "127.0.0.1",
    details: dict = None
):
    try:
        log = AuditLog(
            username=username,
            action=action,
            target=target,
            result=result,
            ip_address=ip_address,
            details=details
        )
        db.add(log)
        await db.commit()
    except Exception as e:
        print(f"Failed to log audit event: {e}")

@app.get("/")
def root():
    return {"status": "ok", "service": "ESIC Claim Validator"}

class LoginRequest(BaseModel):
    username: str
    password: str
    role: str

@app.post("/api/auth/login")
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    query = select(User).where(
        User.username == payload.username,
        User.password == payload.password,
        User.role == payload.role
    )
    result = await db.execute(query)
    user = result.scalar_one_or_none()
    
    ip = request.client.host if request.client else "127.0.0.1"
    
    if not user:
        # Log failed attempt
        await log_audit_event(
            db,
            username=payload.username or "anonymous",
            action="login",
            target=None,
            result="failed",
            ip_address=ip,
            details={"error": "Invalid credentials", "role": payload.role}
        )
        raise HTTPException(status_code=401, detail="Invalid credentials")
        
    user.last_login = datetime.datetime.now()
    await db.commit()
    
    # Log success
    await log_audit_event(
        db,
        username=payload.username,
        action="login",
        target=None,
        result="success",
        ip_address=ip,
        details=None
    )
    
    return {
        "success": True,
        "username": user.username,
        "role": user.role
    }

@app.get("/api/users")
async def get_users(
    db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(User).order_by(User.username))
    users = result.scalars().all()
    return [
        {
            "username": u.username,
            "role": u.role,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login": u.last_login.isoformat() if u.last_login else None
        }
        for u in users
    ]

class ChangePasswordRequest(BaseModel):
    password: str

@app.post("/api/users/{username}/change-password")
async def change_password(
    username: str,
    payload: ChangePasswordRequest,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    query = select(User).where(User.username == username)
    result = await db.execute(query)
    user = result.scalar_one_or_none()
    
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
        
    user.password = payload.password
    await db.commit()
    
    ip = request.client.host if request.client else "127.0.0.1"
    admin_user = request.headers.get("x-user", "admin")
    
    await log_audit_event(
        db,
        username=admin_user,
        action="change_password",
        target=username,
        result="success",
        ip_address=ip,
        details={"target_user": username}
    )
    return {"success": True}

@app.get("/api/audit-logs")
async def get_audit_logs(
    username: str = None,
    action: str = None,
    since: str = None,
    until: str = None,
    db: AsyncSession = Depends(get_db)
):
    query = select(AuditLog)
    
    if username and username.strip() and username != "- any -":
        query = query.where(AuditLog.username == username)
        
    if action and action.strip() and action != "- any -":
        query = query.where(AuditLog.action == action)
        
    if since and since.strip():
        try:
            since_dt = datetime.datetime.strptime(since, "%Y-%m-%d")
            query = query.where(AuditLog.timestamp >= since_dt)
        except ValueError:
            pass
            
    if until and until.strip():
        try:
            until_dt = datetime.datetime.strptime(until, "%Y-%m-%d") + datetime.timedelta(days=1)
            query = query.where(AuditLog.timestamp < until_dt)
        except ValueError:
            pass
            
    query = query.order_by(AuditLog.timestamp.desc())
    result = await db.execute(query)
    logs = result.scalars().all()
    
    # We want local time format or UTC? The UI screenshot shows timestamp formatted in IST like "2026-06-12 13:26:25 IST".
    # Let's return raw timestamp and format it in React, or return format here. React fmtDate parses string. 
    # The react fmtDate says: s ? String(s).slice(0, 19).replace("T", " ") : "—";
    # So if we return isoformat(), it will be formatted as "YYYY-MM-DD HH:MM:SS" on client-side, but wait, the screenshot has "IST" suffix.
    # Let's return a timezone-specific or just raw ISO, and we will style/render it on the frontend.
    return [
        {
            "id": log.id,
            "timestamp": log.timestamp.isoformat() if log.timestamp else None,
            "username": log.username,
            "action": log.action,
            "target": log.target or "—",
            "result": log.result,
            "ip_address": log.ip_address,
            "details": json.dumps(log.details) if log.details else "—"
        }
        for log in logs
    ]

@app.get("/api/rules/hospitals")
async def get_rules_hospitals(
    db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(Hospital).order_by(Hospital.primary_name))
    hospitals = result.scalars().all()
    return [
        {
            "primary_name": h.primary_name,
            "nabh": h.nabh,
            "aliases": h.aliases or ""
        }
        for h in hospitals
    ]

class HospitalSaveRequest(BaseModel):
    primary_name: str
    nabh: str
    aliases: str = ""

@app.post("/api/rules/hospitals")
async def save_rules_hospitals(
    payload: List[HospitalSaveRequest],
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    await db.execute(text("DELETE FROM hospitals;"))
    
    new_hospitals = []
    for h in payload:
        new_hospitals.append(
            Hospital(
                primary_name=h.primary_name,
                nabh=h.nabh,
                aliases=h.aliases
            )
        )
    db.add_all(new_hospitals)
    await db.commit()
    
    ip = request.client.host if request.client else "127.0.0.1"
    user_header = request.headers.get("x-user", "admin")
    await log_audit_event(
        db,
        username=user_header,
        action="edit_hospitals_list",
        target=f"{len(payload)} hospitals",
        result="success",
        ip_address=ip,
        details={"count": len(payload)}
    )
    return {"success": True}

@app.post("/api/audit-logs/custom")
async def log_custom_audit(
    payload: dict,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """Allows UI components to trigger custom audit log events like edit_rules or license_check."""
    ip = request.client.host if request.client else "127.0.0.1"
    user_header = request.headers.get("x-user", "admin")
    await log_audit_event(
        db,
        username=user_header,
        action=payload.get("action", "custom"),
        target=payload.get("target"),
        result=payload.get("result", "success"),
        ip_address=ip,
        details=payload.get("details")
    )
    return {"success": True}



# ── Batch Validation Endpoint (100 files limit with Claim ID grouping & Excel generation) ───────────────────────────────

@app.post("/api/batch-validate")
async def batch_validate_claims(
    background_tasks: BackgroundTasks,
    request: Request,
    files: List[UploadFile] = File(..., description="Multiple PDF files (max 100)"),
    rule_set: str = Form("ESIC Rules"),
    hospital_name: str = Form(None),
    priority: str = Form("Normal"),
    db: AsyncSession = Depends(get_db)
):
    """
    Process multiple claim files in batch.
    Upload up to 100 PDF files at once for bulk validation.
    """
    if len(files) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 files per batch")
    
    if len(files) == 0:
        raise HTTPException(status_code=400, detail="No files uploaded")
    
    # Group files by 6-digit Claim ID in the filename
    grouped_files = {}
    for file in files:
        if not file.filename.lower().endswith('.pdf'):
            continue
            
        match = re.search(r'(\d{6})', file.filename)
        claim_id = match.group(1) if match else f"UNASSIGNED-{uuid.uuid4().hex[:6].upper()}"
        
        file_content = await file.read()
        if claim_id not in grouped_files:
            grouped_files[claim_id] = []
        grouped_files[claim_id].append((file_content, file.filename))
        
    if not grouped_files:
        raise HTTPException(status_code=400, detail="No valid PDF files uploaded")

    # Check for duplicate claims in database (Disabled to allow processing duplicate claims)
    batch_claim_ids = list(grouped_files.keys())
    ip = request.client.host if request.client else "127.0.0.1"
    user_header = request.headers.get("x-user", "admin")
        
    # Generate unique batch ID
    batch_id = f"VFY-{datetime.date.today().strftime('%Y%m%d')}-{datetime.datetime.now().strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    
    # Flatten files to make a simple progress list
    progress_files = []
    for claim_id, file_list in grouped_files.items():
        for _, filename in file_list:
            progress_files.append({
                "filename": filename,
                "claim_id": claim_id,
                "status": "pending",
                "verdict": None
            })
            
    # Initialize progress entry
    BATCH_PROGRESS[batch_id] = {
        "batch_id": batch_id,
        "status": "processing",
        "total_files": len(progress_files),
        "processed_claims": 0,
        "current_file": None,
        "started_at": datetime.datetime.now().isoformat(),
        "files": progress_files,
        "batch_summary": None,
        "results": [],
        "excel_download_url": None,
        "error": None
    }
    
    # Save batch record to persistent database
    try:
        new_batch = Batch(
            batch_id=batch_id,
            status="processing",
            total_files=len(progress_files),
            processed_claims=0,
            rule_set=rule_set,
            priority=priority,
            hospital_name=hospital_name or "Multiple Hospitals",
            started_at=datetime.datetime.now()
        )
        db.add(new_batch)
        await db.commit()
    except Exception as e:
        print(f"Error persisting batch record: {e}")
        await db.rollback()
        
    # Start background task
    background_tasks.add_task(
        background_batch_validate,
        batch_id,
        grouped_files,
        rule_set,
        hospital_name,
        priority
    )
    
    # Log successful batch upload
    await log_audit_event(
        db,
        username=user_header,
        action="upload_batch",
        target=f"{len(grouped_files)} claims",
        result="success",
        ip_address=ip,
        details={"job_id": batch_id, "claims": batch_claim_ids}
    )
    
    return {
        "batch_id": batch_id,
        "status": "started"
    }


@app.get("/api/batch-download/{batch_id}")
async def download_batch_excel(
    batch_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    file_path = Path("exports") / f"{batch_id}.xlsx"
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Batch Excel file not found")
        
    # Log audit event
    ip = request.client.host if request.client else "127.0.0.1"
    user_header = request.headers.get("x-user", "admin")
    
    claims_count = 0
    if batch_id in BATCH_PROGRESS and BATCH_PROGRESS[batch_id].get("batch_summary"):
        claims_count = BATCH_PROGRESS[batch_id]["batch_summary"].get("processed_claims", 0)
        
    await log_audit_event(
        db,
        username=user_header,
        action="download_batch_xlsx",
        target=batch_id,
        result="success",
        ip_address=ip,
        details={"claims": claims_count} if claims_count > 0 else None
    )
    
    return FileResponse(
        path=file_path,
        filename=f"{batch_id}_formatted.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


# ── Single Claim Upload Endpoint ────────────────────────────────────────────

@app.post("/api/upload-claim")
async def upload_claim(
    background_tasks: BackgroundTasks,
    request: Request,
    file           : UploadFile = File(...),
    claim_number   : str = Form(""),
    hospital_name  : str = Form(""),
    admission_date : str = Form(""),
    discharge_date : str = Form(""),
    claimed_amount : str = Form(""),
    rule_set       : str = Form("ESIC Rules"),
    priority       : str = Form("Normal"),
    db             : AsyncSession = Depends(get_db)
):
    global ACTIVE_SINGLES
    ACTIVE_SINGLES += 1
    
    try:
        # Determine claim ID / number early for duplicate check
        match = re.search(r'(\d{6})', file.filename)
        claim_id = match.group(1) if match else claim_number
        if not claim_id or not claim_id.strip():
            # For non-standard filenames, try to check ZIP inner files or generate a temporary check
            if file.filename.lower().endswith('.zip'):
                # We will determine it inside zip extraction block, but check standard duplicates first
                pass
            else:
                claim_id = f"CLAIM-{uuid.uuid4().hex[:6].upper()}"
        
        ip = request.client.host if request.client else "127.0.0.1"
        user_header = request.headers.get("x-user", "admin")
        
        # Run duplicate claim check (Disabled to allow processing duplicate claims)
        pass

        file_bytes = await file.read()
        t0 = time.time()
        
        # Check if ZIP
        if file.filename.lower().endswith('.zip'):
            import zipfile
            import io
            
            files_list = []
            try:
                with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
                    for info in z.infolist():
                        if info.is_dir():
                            continue
                        
                        # Skip Mac OS metadata
                        if '__MACOSX' in info.filename or '.DS_Store' in info.filename:
                            continue
                            
                        ext = info.filename.split('.')[-1].lower()
                        if ext in ['pdf', 'png', 'jpg', 'jpeg']:
                            base_filename = os.path.basename(info.filename)
                            if base_filename:
                                files_list.append((z.read(info), base_filename))
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid zip file: {str(e)}")
                
            if not files_list:
                raise HTTPException(status_code=400, detail="No valid PDF or image files found in ZIP")
                
            # Determine claim ID/number from inside zip if needed
            if not claim_id or claim_id.startswith("CLAIM-"):
                for _, fname in files_list:
                    match_fname = re.search(r'(\d{6})', fname)
                    if match_fname:
                        claim_id = match_fname.group(1)
                        break
            
            if not claim_id or not claim_id.strip() or claim_id.startswith("CLAIM-"):
                claim_id = f"CLAIM-{uuid.uuid4().hex[:6].upper()}"
                
            # Group files by 6-digit Claim ID in the filename, or fallback to the early-determined claim_id
            grouped_files = {}
            for file_bytes_in_zip, fname in files_list:
                match_fname = re.search(r'(\d{6})', fname)
                if match_fname:
                    cid = match_fname.group(1)
                else:
                    cid = claim_id
                
                if cid not in grouped_files:
                    grouped_files[cid] = []
                grouped_files[cid].append((file_bytes_in_zip, fname))
                
            # Check for duplicate claims in database (Disabled to allow processing duplicate claims)
            batch_claim_ids = list(grouped_files.keys())
                
            # Generate unique batch ID
            batch_id = f"VFY-{datetime.date.today().strftime('%Y%m%d')}-{datetime.datetime.now().strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
            
            # Flatten files to make a simple progress list
            progress_files = []
            for cid, file_list in grouped_files.items():
                for _, filename in file_list:
                    progress_files.append({
                        "filename": filename,
                        "claim_id": cid,
                        "status": "pending",
                        "verdict": None
                    })
                    
            # Initialize progress entry
            BATCH_PROGRESS[batch_id] = {
                "batch_id": batch_id,
                "status": "processing",
                "total_files": len(progress_files),
                "processed_claims": 0,
                "current_file": None,
                "started_at": datetime.datetime.now().isoformat(),
                "files": progress_files,
                "batch_summary": None,
                "results": [],
                "excel_download_url": None,
                "error": None
            }
            
            # Save batch record to persistent database
            try:
                new_batch = Batch(
                    batch_id=batch_id,
                    status="processing",
                    total_files=len(progress_files),
                    processed_claims=0,
                    rule_set=rule_set,
                    priority=priority,
                    hospital_name=hospital_name or "Multiple Hospitals",
                    started_at=datetime.datetime.now()
                )
                db.add(new_batch)
                await db.commit()
            except Exception as e:
                print(f"Error persisting batch record: {e}")
                await db.rollback()
                
            # Start background task
            background_tasks.add_task(
                background_batch_validate,
                batch_id,
                grouped_files,
                rule_set,
                hospital_name,
                priority
            )
            
            # Log successful batch upload
            await log_audit_event(
                db,
                username=user_header,
                action="upload_batch",
                target=f"{len(grouped_files)} claims (ZIP)",
                result="success",
                ip_address=ip,
                details={"job_id": batch_id, "claims": batch_claim_ids}
            )
            
            return {
                "batch_id": batch_id,
                "status": "started"
            }
            
        else:
            # Handle standard single PDF or image upload
            ext = file.filename.split('.')[-1].lower()
            if ext not in ['pdf', 'png', 'jpg', 'jpeg']:
                raise HTTPException(status_code=400, detail="Unsupported file format. Please upload ZIP, PDF, or image.")
                
            # Process as a group
            result = await process_claims_group(
                claim_id=claim_id,
                files_list=[(file_bytes, file.filename)],
                rule_set=rule_set,
                hospital_name=hospital_name,
                priority=priority,
                db=db
            )
            
            await db.commit()
            
            # Log audit
            await log_audit_event(
                db,
                username=user_header,
                action="upload_single",
                target=claim_id,
                result="success",
                ip_address=ip,
                details={"file": file.filename}
            )
            
            return {
                "verification_id": result["verification_id"],
                "extraction_method": "OCR + LLM Grouped (Single)",
                "extraction_pages": 1,
                **result
            }
            
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Validation error: {str(e)}")
    finally:
        ACTIVE_SINGLES -= 1



# ── FIXED History Endpoint ───────────────────────────────────────────────────

@app.get("/api/history")
async def get_history(
    page    : int = 1,
    per_page: int = 10,
    claim_id: str = None,
    hospital: str = None,
    verdict : str = None,
    since   : str = None,
    until   : str = None,
    deduction: str = None,
    db      : AsyncSession = Depends(get_db)
):
    """
    Get paginated claim history with filtering and proper error handling
    """
    try:
        from sqlalchemy import case
        import datetime
        
        query = select(Claim)
        
        # Apply filters
        if claim_id and claim_id.strip():
            query = query.where(Claim.claim_number.ilike(f"%{claim_id.strip()}%"))
        if hospital and hospital.strip():
            query = query.where(Claim.hospital_name.ilike(f"%{hospital.strip()}%"))
        if verdict and verdict != "- all -" and verdict != "-- all --" and verdict != "all":
            query = query.where(Claim.verdict.ilike(f"%{verdict.strip()}%"))
            
        if since and since.strip():
            try:
                since_dt = datetime.datetime.strptime(since.strip(), "%Y-%m-%d")
                query = query.where(Claim.submitted_at >= since_dt)
            except ValueError:
                pass
                
        if until and until.strip():
            try:
                until_dt = datetime.datetime.strptime(until.strip(), "%Y-%m-%d")
                until_dt_end = until_dt + datetime.timedelta(days=1)
                query = query.where(Claim.submitted_at < until_dt_end)
            except ValueError:
                pass
                
        if deduction and deduction != "- any -" and deduction != "-- any --" and deduction != "any":
            # deduction values: "0%", "1-10%", "11-20%", "21-50%", "51%+", "lt20", "gt20"
            # Calculate deduction percentage dynamically
            pct_expr = case(
                (Claim.claimed_amount > 0, Claim.deducted_amount / Claim.claimed_amount * 100),
                else_=0.0
            )
            if deduction == "0%":
                query = query.where(pct_expr == 0.0)
            elif deduction == "1-10%":
                query = query.where(pct_expr > 0.0).where(pct_expr <= 10.0)
            elif deduction == "11-20%":
                query = query.where(pct_expr > 10.0).where(pct_expr <= 20.0)
            elif deduction == "21-50%":
                query = query.where(pct_expr > 20.0).where(pct_expr <= 50.0)
            elif deduction == "51%+":
                query = query.where(pct_expr > 50.0)
            elif deduction == "lt20":
                query = query.where(pct_expr < 20.0)
            elif deduction == "gt20":
                query = query.where(pct_expr > 20.0)
                
        # Get count of filtered query
        count_query = select(func.count()).select_from(query.subquery())
        count_result = await db.execute(count_query)
        total = count_result.scalar() or 0
        
        # Calculate offset
        offset = (page - 1) * per_page
        
        # Fetch claims with pagination
        result = await db.execute(
            query
            .order_by(Claim.submitted_at.desc())
            .offset(offset)
            .limit(per_page)
        )
        claims = result.scalars().all()
        
        # Convert to list of dictionaries
        records = []
        required_docs = ["Discharge Card", "Aadhar Card", "ESIC e-Pehchan Card", "Final Bill", "Pharmacy Bill"]
        for claim in claims:
            found_docs = claim.documents_filenames or {}
            missing_docs = [d for d in required_docs if d not in found_docs]
            records.append({
                "verification_id": claim.verification_id,
                "claim_number": claim.claim_number,
                "claim_id": claim.claim_number,
                "hospital_name": claim.hospital_name,
                "admission_date": claim.admission_date,
                "discharge_date": claim.discharge_date,
                "claimed_amount": float(claim.claimed_amount) if claim.claimed_amount else 0,
                "estimated_claimed": float(claim.claimed_amount) if claim.claimed_amount else 0,
                "approved_amount": float(claim.approved_amount) if claim.approved_amount else 0,
                "deducted_amount": float(claim.deducted_amount) if claim.deducted_amount else 0,
                "verdict": claim.verdict,
                "rule_set": claim.rule_set,
                "priority": claim.priority,
                "submitted_at": claim.submitted_at.isoformat() if claim.submitted_at else None,
                "extraction_method": claim.extraction_method,
                "time_taken_s": claim.time_taken_s,
                "summary": claim.summary,
                "flags": claim.flags if claim.flags else [],
                "recommendations": claim.recommendations if claim.recommendations else [],
                "line_items": claim.line_items if claim.line_items else [],
                "patient_name": getattr(claim, 'patient_name', '') or 'Unknown',
                "missing_documents": missing_docs
            })
        
        return {
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": (total + per_page - 1) // per_page if total > 0 else 1,
            "records": records
        }
        
    except Exception as e:
        print(f"Error in history endpoint: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")


# ── FIXED Single Claim Endpoint ──────────────────────────────────────────────

@app.get("/api/history/{verification_id}")
async def get_claim(
    verification_id: str,
    db: AsyncSession = Depends(get_db)
):
    """
    Get a single claim by verification ID
    """
    try:
        result = await db.execute(
            select(Claim).where(Claim.verification_id == verification_id)
        )
        claim = result.scalar_one_or_none()
        
        if not claim:
            raise HTTPException(status_code=404, detail="Claim not found")
        
        return {
            "verification_id": claim.verification_id,
            "claim_number": claim.claim_number,
            "hospital_name": claim.hospital_name,
            "admission_date": claim.admission_date,
            "discharge_date": claim.discharge_date,
            "claimed_amount": float(claim.claimed_amount) if claim.claimed_amount else 0,
            "approved_amount": float(claim.approved_amount) if claim.approved_amount else 0,
            "deducted_amount": float(claim.deducted_amount) if claim.deducted_amount else 0,
            "verdict": claim.verdict,
            "rule_set": claim.rule_set,
            "priority": claim.priority,
            "submitted_at": claim.submitted_at.isoformat() if claim.submitted_at else None,
            "summary": claim.summary,
            "flags": claim.flags if claim.flags else [],
            "recommendations": claim.recommendations if claim.recommendations else [],
            "line_items": claim.line_items if claim.line_items else [],
            "extraction_method": claim.extraction_method,
            "time_taken_s": claim.time_taken_s,
            "patient_name": getattr(claim, 'patient_name', '') or 'Unknown',
            "age_sex": getattr(claim, 'age_sex', '') or 'Unknown',
            "ipd_no": getattr(claim, 'ipd_no', '') or 'Unknown',
            "esic_insurance_no": getattr(claim, 'esic_insurance_no', '') or 'Unknown',
            "ward": getattr(claim, 'ward', '') or 'Unknown',
            "primary_diagnosis": getattr(claim, 'primary_diagnosis', '') or 'Unknown',
            "consulting_doctor": getattr(claim, 'consulting_doctor', '') or 'Unknown'
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching claim: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error fetching claim: {str(e)}")

class DeleteClaimsPayload(BaseModel):
    verification_ids: List[str]

@app.post("/api/history/delete")
async def delete_claims(
    payload: DeleteClaimsPayload,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    try:
        ip = request.client.host if request.client else "127.0.0.1"
        user_header = request.headers.get("x-user", "admin")
        
        archive_dir = Path("data/output/archive")
        archive_dir.mkdir(parents=True, exist_ok=True)
        
        deleted_count = 0
        for v_id in payload.verification_ids:
            result = await db.execute(select(Claim).where(Claim.verification_id == v_id))
            claim = result.scalar_one_or_none()
            if claim:
                claim_dict = {
                    "verification_id": claim.verification_id,
                    "claim_number": claim.claim_number,
                    "hospital_name": claim.hospital_name,
                    "admission_date": claim.admission_date,
                    "discharge_date": claim.discharge_date,
                    "claimed_amount": float(claim.claimed_amount) if claim.claimed_amount else 0.0,
                    "approved_amount": float(claim.approved_amount) if claim.approved_amount else 0.0,
                    "deducted_amount": float(claim.deducted_amount) if claim.deducted_amount else 0.0,
                    "verdict": claim.verdict,
                    "rule_set": claim.rule_set,
                    "priority": claim.priority,
                    "submitted_at": claim.submitted_at.isoformat() if claim.submitted_at else None,
                    "summary": claim.summary,
                    "flags": claim.flags,
                    "recommendations": claim.recommendations,
                    "line_items": claim.line_items,
                    "patient_name": getattr(claim, 'patient_name', '') or 'Unknown'
                }
                archive_file = archive_dir / f"{v_id}.json"
                with open(archive_file, "w", encoding="utf-8") as f:
                    json.dump(claim_dict, f, indent=2)
                
                await db.delete(claim)
                deleted_count += 1
                
        await db.commit()
        
        await log_audit_event(
            db,
            username=user_header,
            action="delete_verdicts",
            target=f"{deleted_count} claims",
            result="success",
            ip_address=ip,
            details={"verification_ids": payload.verification_ids}
        )
        
        return {"success": True, "deleted_count": deleted_count}
    except Exception as e:
        await db.rollback()
        print(f"Error deleting claims: {e}")
        raise HTTPException(status_code=500, detail=str(e))

class PatientNameUpdate(BaseModel):
    patient_name: str

@app.put("/api/claims/{verification_id}/patient-name")
async def update_claim_patient_name(
    verification_id: str,
    payload: PatientNameUpdate,
    db: AsyncSession = Depends(get_db)
):
    try:
        # Find the claim by verification_id
        result = await db.execute(
            select(Claim).where(Claim.verification_id == verification_id)
        )
        claim = result.scalar_one_or_none()
        
        if not claim:
            raise HTTPException(status_code=404, detail="Claim not found")
            
        # Update name
        claim.patient_name = payload.patient_name
        await db.commit()
        
        # Also update in BATCH_PROGRESS memory if any active/completed batch contains this verification_id
        for bid, info in BATCH_PROGRESS.items():
            if "results" in info:
                for r in info["results"]:
                    if r.get("verification_id") == verification_id:
                        r["patient_name"] = payload.patient_name
                        
        return {"success": True, "patient_name": payload.patient_name}
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error updating patient name: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


# ── Test Endpoint ────────────────────────────────────────────────────────────

@app.get("/api/test-claims")
async def test_claims(db: AsyncSession = Depends(get_db)):
    """
    Simple test endpoint to verify database connection
    """
    try:
        result = await db.execute(select(Claim).limit(5))
        claims = result.scalars().all()
        
        return {
            "success": True,
            "count": len(claims),
            "claims": [
                {
                    "verification_id": c.verification_id,
                    "claim_number": c.claim_number,
                    "hospital_name": c.hospital_name
                } for c in claims
            ]
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e)
        }


@app.get("/api/rules/esic")
def get_rules():
    from rules_engine import load_dynamic_esic_rules
    return load_dynamic_esic_rules()


@app.get("/api/rules/cghs")
def get_cghs_rules(
    rule_set: str = "new",
    page: int = 1,
    per_page: int = 50,
    search: str = None
):
    db_path = CGHS_NEW_DB_PATH if rule_set.lower() == "new" else CGHS_OLD_DB_PATH
    if not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail="Database file not found")
        
    try:
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        
        # Build query
        query_base = "FROM cghs_items"
        query_where = []
        params = []
        
        if search:
            search_clean = search.strip()
            if search_clean:
                query_where.append("(procedure_name LIKE ? OR cghs_code LIKE ?)")
                params.extend([f"%{search_clean}%", f"%{search_clean}%"])
                
        where_clause = ""
        if query_where:
            where_clause = "WHERE " + " AND ".join(query_where)
            
        # Count total
        c.execute(f"SELECT COUNT(*) {query_base} {where_clause}", params)
        total = c.fetchone()[0]
        
        # Query items
        offset = (page - 1) * per_page
        c.execute(f"""
            SELECT sl_no, cghs_code, procedure_name, rate_nabh_inr, rate_non_nabh_inr, rate_super_specialty_inr, speciality_classification, source_page 
            {query_base} 
            {where_clause} 
            ORDER BY id ASC 
            LIMIT ? OFFSET ?
        """, params + [per_page, offset])
        
        rows = c.fetchall()
        items = []
        for r in rows:
            items.append({
                "sl_no": r[0],
                "cghs_code": r[1],
                "procedure_name": r[2],
                "rate_nabh_inr": r[3],
                "rate_non_nabh_inr": r[4],
                "rate_super_specialty_inr": r[5],
                "speciality_classification": r[6],
                "source_page": r[7]
            })
            
        conn.close()
        return {"total": total, "items": items}
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


class BatchCreateRequest(BaseModel):
    batch_id: str
    total_files: int
    rule_set: str = "ESIC Rules"
    priority: str = "Normal"
    hospital_name: str = "Multiple Hospitals"


@app.post("/api/batches/create")
async def create_batch(
    payload: BatchCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    batch_id = payload.batch_id
    total_files = payload.total_files
    rule_set = payload.rule_set
    priority = payload.priority
    hospital_name = payload.hospital_name
    
    # Initialize progress entry
    BATCH_PROGRESS[batch_id] = {
        "batch_id": batch_id,
        "status": "processing",
        "total_files": total_files,
        "processed_claims": 0,
        "current_file": None,
        "started_at": datetime.datetime.now().isoformat(),
        "files": [],
        "batch_summary": None,
        "results": [],
        "excel_download_url": None,
        "error": None,
        "rule_set": rule_set,
        "priority": priority,
        "hospital_name": hospital_name
    }
    
    # Save batch record to persistent database
    try:
        new_batch = Batch(
            batch_id=batch_id,
            status="processing",
            total_files=total_files,
            processed_claims=0,
            rule_set=rule_set,
            priority=priority,
            hospital_name=hospital_name or "Multiple Hospitals",
            started_at=datetime.datetime.now()
        )
        db.add(new_batch)
        await db.commit()
    except Exception as e:
        print(f"Error persisting batch record in create_batch: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
        
    # Log audit event
    ip = request.client.host if request.client else "127.0.0.1"
    user_header = request.headers.get("x-user", "admin")
    await log_audit_event(
        db,
        username=user_header,
        action="create_batch",
        target=batch_id,
        result="success",
        ip_address=ip,
        details={"total_files": total_files, "rule_set": rule_set}
    )
    
    return {"success": True, "batch_id": batch_id}


@app.post("/api/upload-claim-group")
async def upload_claim_group(
    request: Request,
    files: List[UploadFile] = File(...),
    claim_id: str = Form(...),
    rule_set: str = Form("ESIC Rules"),
    hospital_name: str = Form(None),
    priority: str = Form("Normal"),
    batch_id: str = Form(...),
    db: AsyncSession = Depends(get_db)
):
    try:
        file_list = []
        for file in files:
            content = await file.read()
            file_list.append((content, file.filename))
            
        if batch_id in BATCH_PROGRESS:
            BATCH_PROGRESS[batch_id]["current_file"] = files[0].filename
            
        def on_file_start(filename):
            if batch_id in BATCH_PROGRESS:
                BATCH_PROGRESS[batch_id]["current_file"] = filename
                
        # Process the claim group
        result = await process_claims_group(
            claim_id=claim_id,
            files_list=file_list,
            rule_set=rule_set,
            hospital_name=hospital_name,
            priority=priority,
            db=db,
            on_file_start=on_file_start,
            batch_id=batch_id
        )
        await db.commit()
        
        # Update progress entry in memory
        if batch_id in BATCH_PROGRESS:
            BATCH_PROGRESS[batch_id]["processed_claims"] += 1
            BATCH_PROGRESS[batch_id]["results"].append(result)
            for file in files:
                BATCH_PROGRESS[batch_id]["files"].append({
                    "filename": file.filename,
                    "claim_id": claim_id,
                    "status": "done",
                    "verdict": result.get("verdict")
                })
                
        return result
    except Exception as e:
        print(f"Error in upload_claim_group: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/batches/{batch_id}/complete")
async def complete_batch(
    batch_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    try:
        results = []
        rule_set = "ESIC Rules"
        priority = "Normal"
        hospital_name = "Multiple Hospitals"
        
        if batch_id in BATCH_PROGRESS:
            results = BATCH_PROGRESS[batch_id]["results"]
            rule_set = BATCH_PROGRESS[batch_id].get("rule_set", "ESIC Rules")
            priority = BATCH_PROGRESS[batch_id].get("priority", "Normal")
            hospital_name = BATCH_PROGRESS[batch_id].get("hospital_name", "Multiple Hospitals")
        else:
            # Fallback to DB
            claims_res = await db.execute(select(Claim).where(Claim.batch_id == batch_id))
            claims = claims_res.scalars().all()
            for claim in claims:
                results.append({
                    "verification_id": claim.verification_id,
                    "claim_number": claim.claim_number,
                    "claim_id": claim.claim_number,
                    "hospital_name": claim.hospital_name,
                    "admission_date": claim.admission_date,
                    "discharge_date": claim.discharge_date,
                    "claimed_amount": float(claim.claimed_amount) if claim.claimed_amount else 0,
                    "approved_amount": float(claim.approved_amount) if claim.approved_amount else 0,
                    "deducted_amount": float(claim.deducted_amount) if claim.deducted_amount else 0,
                    "verdict": claim.verdict,
                    "rule_set": claim.rule_set,
                    "priority": claim.priority,
                    "patient_name": getattr(claim, 'patient_name', '') or 'Unknown',
                    "line_items": claim.line_items or [],
                    "flags": claim.flags or [],
                    "recommendations": claim.recommendations or [],
                    "documents_filenames": claim.documents_filenames or {},
                    "extraction_method": claim.extraction_method,
                    "extraction_errors": claim.extraction_errors or ''
                })
            batch_res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            batch_rec = batch_res.scalar_one_or_none()
            if batch_rec:
                rule_set = batch_rec.rule_set
                priority = batch_rec.priority
                hospital_name = batch_rec.hospital_name
                
        # Generate Excel summary
        excel_dir = Path("exports")
        excel_dir.mkdir(exist_ok=True, parents=True)
        excel_path = excel_dir / f"{batch_id}.xlsx"
        generate_excel_summary(results, excel_path)
        
        success_count = sum(1 for r in results if r.get("verdict") in ["Accepted", "Accepted with Deduction"])
        failed_count = sum(1 for r in results if r.get("verdict") == "Rejected")
        review_count = sum(1 for r in results if r.get("verdict") == "Review Required")
        
        total_approved = sum(r.get("approved_amount", 0.0) for r in results)
        total_deducted = sum(r.get("deducted_amount", 0.0) for r in results)
        
        summary = {
            "total_files": len(BATCH_PROGRESS[batch_id]["files"]) if (batch_id in BATCH_PROGRESS and "files" in BATCH_PROGRESS[batch_id]) else len(results),
            "processed_claims": len(results),
            "successful": success_count,
            "failed": failed_count,
            "review": review_count,
            "total_approved_amount": round(total_approved, 2),
            "total_deducted_amount": round(total_deducted, 2),
            "rule_set": rule_set,
            "priority": priority,
            "hospital_name": hospital_name
        }
        
        download_url = f"http://localhost:8000/api/batch-download/{batch_id}"
        
        if batch_id in BATCH_PROGRESS:
            BATCH_PROGRESS[batch_id]["status"] = "completed"
            BATCH_PROGRESS[batch_id]["batch_summary"] = summary
            BATCH_PROGRESS[batch_id]["excel_download_url"] = download_url
            BATCH_PROGRESS[batch_id]["current_file"] = None
            
        # Update DB batch record
        result_db = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
        batch_rec = result_db.scalar_one_or_none()
        if batch_rec:
            batch_rec.status = "completed"
            batch_rec.processed_claims = len(results)
            batch_rec.successful = success_count
            batch_rec.failed = failed_count
            batch_rec.review = review_count
            batch_rec.total_approved_amount = round(total_approved, 2)
            batch_rec.total_deducted_amount = round(total_deducted, 2)
            batch_rec.excel_download_url = download_url
            batch_rec.completed_at = datetime.datetime.now()
            await db.commit()
            
        # Log audit event
        ip = request.client.host if request.client else "127.0.0.1"
        user_header = request.headers.get("x-user", "admin")
        await log_audit_event(
            db,
            username=user_header,
            action="finalize_batch",
            target=batch_id,
            result="success",
            ip_address=ip,
            details={"processed_claims": len(results)}
        )
        
        return {"success": True, "excel_download_url": download_url}
    except Exception as e:
        print(f"Error completing batch: {e}")
        import traceback
        traceback.print_exc()
        
        if batch_id in BATCH_PROGRESS:
            BATCH_PROGRESS[batch_id]["status"] = "failed"
            BATCH_PROGRESS[batch_id]["error"] = str(e)
            
        result_db = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
        batch_rec = result_db.scalar_one_or_none()
        if batch_rec:
            batch_rec.status = "failed"
            batch_rec.error = str(e)
            batch_rec.completed_at = datetime.datetime.now()
            await db.commit()
            
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/batch-progress/{batch_id}")
async def get_batch_progress(batch_id: str, db: AsyncSession = Depends(get_db)):
    if batch_id in BATCH_PROGRESS:
        return BATCH_PROGRESS[batch_id]
        
    # Fallback to persistent database
    result = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
    batch_rec = result.scalar_one_or_none()
    if not batch_rec:
        raise HTTPException(status_code=404, detail="Batch not found")
        
    # Reconstruct BATCH_PROGRESS structure from persistent records
    claims_res = await db.execute(
        select(Claim)
        .where(Claim.batch_id == batch_id)
        .order_by(Claim.submitted_at.desc())
    )
    claims = claims_res.scalars().all()
    
    progress_files = []
    results = []
    required_docs = ["Discharge Card", "Aadhar Card", "ESIC e-Pehchan Card", "Final Bill", "Pharmacy Bill"]
    for claim in claims:
        found_docs = claim.documents_filenames or {}
        missing_docs = [d for d in required_docs if d not in found_docs]
        
        results.append({
            "verification_id": claim.verification_id,
            "claim_number": claim.claim_number,
            "claim_id": claim.claim_number,
            "hospital_name": claim.hospital_name,
            "admission_date": claim.admission_date,
            "discharge_date": claim.discharge_date,
            "claimed_amount": float(claim.claimed_amount) if claim.claimed_amount else 0,
            "estimated_claimed": float(claim.claimed_amount) if claim.claimed_amount else 0,
            "approved_amount": float(claim.approved_amount) if claim.approved_amount else 0,
            "deducted_amount": float(claim.deducted_amount) if claim.deducted_amount else 0,
            "verdict": claim.verdict,
            "rule_set": claim.rule_set,
            "priority": claim.priority,
            "submitted_at": claim.submitted_at.isoformat() if claim.submitted_at else None,
            "extraction_method": claim.extraction_method,
            "extraction_errors": claim.extraction_errors or '',
            "time_taken_s": claim.time_taken_s,
            "summary": claim.summary,
            "flags": claim.flags if claim.flags else [],
            "recommendations": claim.recommendations if claim.recommendations else [],
            "line_items": claim.line_items if claim.line_items else [],
            "patient_name": getattr(claim, 'patient_name', '') or 'Unknown',
            "missing_documents": missing_docs
        })
        
        filenames = []
        if claim.documents_filenames:
            for list_f in claim.documents_filenames.values():
                if isinstance(list_f, list):
                    filenames.extend(list_f)
                elif isinstance(list_f, str):
                    filenames.append(list_f)
        for fname in filenames:
            progress_files.append({
                "filename": fname,
                "claim_id": claim.claim_number,
                "status": "done",
                "verdict": claim.verdict
            })
            
    summary = {
        "total_files": len(progress_files),
        "processed_claims": len(claims),
        "successful": batch_rec.successful,
        "failed": batch_rec.failed,
        "review": batch_rec.review,
        "total_approved_amount": batch_rec.total_approved_amount,
        "total_deducted_amount": batch_rec.total_deducted_amount,
        "rule_set": batch_rec.rule_set,
        "priority": batch_rec.priority,
        "hospital_name": batch_rec.hospital_name
    }
    
    return {
        "batch_id": batch_rec.batch_id,
        "status": batch_rec.status,
        "total_files": batch_rec.total_files,
        "processed_claims": batch_rec.processed_claims,
        "current_file": None,
        "started_at": batch_rec.started_at.isoformat() if batch_rec.started_at else None,
        "files": progress_files,
        "batch_summary": summary,
        "results": results,
        "excel_download_url": batch_rec.excel_download_url,
        "error": batch_rec.error
    }

@app.get("/api/batches")
async def get_batches(
    page: int = 1,
    per_page: int = 10,
    db: AsyncSession = Depends(get_db)
):
    try:
        count_result = await db.execute(select(func.count()).select_from(Batch))
        total = count_result.scalar() or 0
        offset = (page - 1) * per_page
        
        result = await db.execute(
            select(Batch)
            .order_by(Batch.started_at.desc())
            .offset(offset)
            .limit(per_page)
        )
        batches = result.scalars().all()
        
        records = []
        for b in batches:
            records.append({
                "batch_id": b.batch_id,
                "status": b.status,
                "total_files": b.total_files,
                "processed_claims": b.processed_claims,
                "successful": b.successful,
                "failed": b.failed,
                "review": b.review,
                "total_approved_amount": b.total_approved_amount,
                "total_deducted_amount": b.total_deducted_amount,
                "rule_set": b.rule_set,
                "priority": b.priority,
                "hospital_name": b.hospital_name,
                "excel_download_url": b.excel_download_url,
                "started_at": b.started_at.isoformat() if b.started_at else None,
                "completed_at": b.completed_at.isoformat() if b.completed_at else None,
                "error": b.error
            })
            
        return {
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": (total + per_page - 1) // per_page if total > 0 else 1,
            "records": records
        }
    except Exception as e:
        print(f"Error fetching batches: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/batches/{batch_id}/claims")
async def get_batch_claims(
    batch_id: str,
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(
            select(Claim)
            .where(Claim.batch_id == batch_id)
            .order_by(Claim.submitted_at.desc())
        )
        claims = result.scalars().all()
        
        records = []
        required_docs = ["Discharge Card", "Aadhar Card", "ESIC e-Pehchan Card", "Final Bill", "Pharmacy Bill"]
        for claim in claims:
            found_docs = claim.documents_filenames or {}
            missing_docs = [d for d in required_docs if d not in found_docs]
            
            records.append({
                "verification_id": claim.verification_id,
                "claim_number": claim.claim_number,
                "claim_id": claim.claim_number,
                "hospital_name": claim.hospital_name,
                "admission_date": claim.admission_date,
                "discharge_date": claim.discharge_date,
                "claimed_amount": float(claim.claimed_amount) if claim.claimed_amount else 0,
                "estimated_claimed": float(claim.claimed_amount) if claim.claimed_amount else 0,
                "approved_amount": float(claim.approved_amount) if claim.approved_amount else 0,
                "deducted_amount": float(claim.deducted_amount) if claim.deducted_amount else 0,
                "verdict": claim.verdict,
                "rule_set": claim.rule_set,
                "priority": claim.priority,
                "submitted_at": claim.submitted_at.isoformat() if claim.submitted_at else None,
                "extraction_method": claim.extraction_method,
                "extraction_errors": claim.extraction_errors or '',
                "time_taken_s": claim.time_taken_s,
                "summary": claim.summary,
                "flags": claim.flags if claim.flags else [],
                "recommendations": claim.recommendations if claim.recommendations else [],
                "line_items": claim.line_items if claim.line_items else [],
                "patient_name": getattr(claim, 'patient_name', '') or 'Unknown',
                "missing_documents": missing_docs
            })
        return records
    except Exception as e:
        print(f"Error fetching batch claims: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/system-status")
def get_system_status():
    active_batches = sum(1 for b in BATCH_PROGRESS.values() if b["status"] == "processing")
    return {
        "active_singles": ACTIVE_SINGLES,
        "active_batches": active_batches
    }


@app.get("/api/active-batches")
def get_active_batches():
    return [
        {
            "batch_id": bid,
            "status": info["status"],
            "total_files": info["total_files"],
            "processed_claims": info["processed_claims"],
            "current_file": info["current_file"],
            "started_at": info["started_at"]
        }
        for bid, info in BATCH_PROGRESS.items()
    ]


@app.get("/api/download-claim-excel/{verification_id}")
async def download_claim_excel(
    verification_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(
            select(Claim).where(Claim.verification_id == verification_id)
        )
        claim = result.scalar_one_or_none()
        if not claim:
            raise HTTPException(status_code=404, detail="Claim not found")
            
        # Log audit event
        ip = request.client.host if request.client else "127.0.0.1"
        user_header = request.headers.get("x-user", "admin")
        await log_audit_event(
            db,
            username=user_header,
            action="download_csv",
            target=claim.claim_number or verification_id,
            result="success",
            ip_address=ip,
            details={"verification_id": verification_id}
        )
        
        # Format the database record into results list for generate_excel_summary
        claim_dict = {
            'claim_id': claim.claim_number or 'N/A',
            'verification_id': claim.verification_id,
            'verdict': claim.verdict or 'N/A',
            'deduction_percentage': (claim.deducted_amount / claim.claimed_amount * 100) if claim.claimed_amount and claim.claimed_amount > 0 else 0.0,
            'estimated_claimed': claim.claimed_amount or 0.0,
            'approved_amount': claim.approved_amount or 0.0,
            'deducted_amount': claim.deducted_amount or 0.0,
            'missing_documents': [],
            'critical_findings': [f for f in (claim.flags or []) if "FAIL" in f or "critical" in f.lower()],
            'warnings': claim.flags or [],
            'action_items': claim.recommendations or [],
            'analysis_date': claim.submitted_at.strftime('%Y-%m-%d %H:%M:%S') if claim.submitted_at else datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'patient_name': getattr(claim, 'patient_name', None) or 'Unknown',
            'age_sex': getattr(claim, 'age_sex', None) or 'Unknown',
            'ipd_no': getattr(claim, 'ipd_no', None) or 'Unknown',
            'esic_insurance_no': getattr(claim, 'esic_insurance_no', None) or 'Unknown',
            'hospital_name': claim.hospital_name or 'Unknown Hospital',
            'admission_date': claim.admission_date or 'Unknown',
            'discharge_date': claim.discharge_date or 'Unknown',
            'ward': getattr(claim, 'ward', None) or 'Unknown',
            'primary_diagnosis': getattr(claim, 'primary_diagnosis', None) or 'Unknown',
            'consulting_doctor': getattr(claim, 'consulting_doctor', None) or 'Unknown',
            'rule_analysis': getattr(claim, 'rule_analysis', None) or {},
            'line_items': claim.line_items or [],
            'documents_filenames': getattr(claim, 'documents_filenames', None) or {"Final Bill": [f"{claim.claim_number or 'claim'}.pdf"]},
            'extraction_method': claim.extraction_method,
            'extraction_errors': claim.extraction_errors or ''
        }
        
        # Make sure exports directory exists
        excel_dir = Path("exports")
        excel_dir.mkdir(exist_ok=True, parents=True)
        
        temp_filename = f"CLAIM_{verification_id}.xlsx"
        temp_path = excel_dir / temp_filename
        
        generate_excel_summary([claim_dict], temp_path)
        
        return FileResponse(
            path=temp_path,
            filename=f"ESIC_REPORT_{claim.claim_number or verification_id}.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    except Exception as e:
        print(f"Error generating claim excel: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error generating excel: {str(e)}")



@app.get("/api/health")
def health():
    return {"status": "healthy"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)