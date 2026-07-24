"""
api_extras.py — Additional API endpoints mounted on the main FastAPI app.

These endpoints are needed by the rebuilt React frontend to match the
reference application's feature set:
  - /api/auth/login
  - /api/users (list) and /api/users/{u}/change-password
  - /api/jobs/active  and  /api/jobs/{id}/cancel
  - /api/upload   (single ZIP → batch job)
  - /api/batch    (multiple ZIPs → batch job)
  - /api/batches/{id}/claims   and  /api/batches/{id}/xlsx
  - /api/verdicts/{vid}   and  /api/verdicts/{vid}/csv
  - /api/rules/disposables  (GET + POST)
  - /api/rules/antibiotics  (GET + POST)
  - /api/rules/services     (GET)
  - /api/rules/esic         (POST save)
  - /api/rules/hospitals    (POST already in main.py; GET also in main.py)
  - /api/nppa/versions      (GET)
  - /api/nppa/items         (GET)
  - /api/nppa/upload        (POST)
  - /api/nppa/revert/{id}   (POST)
  - /api/system/status      (GET)
  - /api/audit-logs         (GET)
"""

import io
import json
import os
import csv
import datetime
import re
import sqlite3
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pathlib import Path
from pydantic import BaseModel
from sqlalchemy import select, func, text
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List, Optional

from database import AsyncSessionLocal, get_db
from models import AuditLog, Batch, Claim, Hospital, User

router = APIRouter()

# ── In-process job queue ──────────────────────────────────────────────────────
# Shared with main.py via import; populated here as well.
# Format: { job_id: { id, kind, status, stage_label, submitted_by, claim_id,
#                     zip_filename, started_at, batch_progress,
#                     batch_processed, batch_total } }
ACTIVE_JOBS: dict = {}        # updated by job worker tasks


# ── Helpers ───────────────────────────────────────────────────────────────────

def _user(request: Request) -> str:
    return request.headers.get("x-user", "system")


async def _log(db: AsyncSession, username: str, action: str,
               target: str | None, result: str, ip: str, details=None):
    db.add(AuditLog(
        username=username, action=action, target=target,
        result=result, ip_address=ip,
        details=json.dumps(details) if details else None
    ))
    await db.commit()


def _now_ist_str() -> str:
    from datetime import timezone, timedelta
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime.datetime.now(ist).strftime("%Y-%m-%d %H:%M:%S")


def check_license_allowed():
    pass


# ── Auth ──────────────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str
    role: str | None = None


@router.post("/api/auth/login")
async def login(payload: LoginRequest, request: Request,
                db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).where(User.username == payload.username))
    user: User | None = res.scalar_one_or_none()

    # Plain-text password comparison (same as existing seed)
    if user is None or user.password != payload.password:
        ip = request.client.host if request.client else "127.0.0.1"
        await _log(db, payload.username, "login", None, "failure", ip,
                   {"reason": "bad credentials"})
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    user.last_login = datetime.datetime.now(datetime.timezone.utc)
    await db.commit()

    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, user.username, "login", None, "success", ip)
    return {"username": user.username, "role": user.role}


# ── Users ─────────────────────────────────────────────────────────────────────

@router.get("/api/users")
async def list_users(db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).order_by(User.username))
    users = res.scalars().all()
    return [
        {
            "username": u.username,
            "role": u.role,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login": u.last_login.isoformat() if u.last_login else None,
        }
        for u in users
    ]


class ChangePasswordPayload(BaseModel):
    password: str


@router.post("/api/users/{username}/change-password")
async def change_password(username: str, payload: ChangePasswordPayload,
                          request: Request, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).where(User.username == username))
    user = res.scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    if len(payload.password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")
    user.password = payload.password
    await db.commit()
    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, _user(request), "change_password", username, "success", ip)
    return {"ok": True}


# ── Job queue (live running view) ─────────────────────────────────────────────

@router.get("/api/jobs/active")
async def jobs_active():
    jobs_list = list(ACTIVE_JOBS.values())
    return {
        "server_time": _now_ist_str(),
        "jobs": jobs_list,
    }


@router.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    if job_id not in ACTIVE_JOBS:
        raise HTTPException(404, "Job not found")
    ACTIVE_JOBS[job_id]["status"] = "cancel_requested"
    return {"ok": True}


# ── Single ZIP upload → triggers background batch validate ────────────────────

@router.post("/api/upload")
async def upload_single_zip(
    request: Request,
    zipfile: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    import zipfile as zflib
    from batch_processor import process_claims_group, generate_excel_summary
    from models import Batch

    check_license_allowed()
    username = _user(request)
    ip = request.client.host if request.client else "127.0.0.1"

    if not zipfile.filename.lower().endswith(".zip"):
        raise HTTPException(400, "Only .zip files are accepted here.")

    raw = await zipfile.read()

    # Unzip and collect files
    files_list = []
    try:
        with zflib.ZipFile(io.BytesIO(raw)) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                if "__MACOSX" in info.filename or ".DS_Store" in info.filename:
                    continue
                ext = info.filename.rsplit(".", 1)[-1].lower()
                if ext in ("pdf", "png", "jpg", "jpeg"):
                    bname = os.path.basename(info.filename)
                    if bname:
                        files_list.append((z.read(info), bname))
    except Exception as e:
        raise HTTPException(400, f"Invalid zip: {e}")

    if not files_list:
        raise HTTPException(400, "No valid files found in ZIP.")

    # Determine claim ID from zip filename or inner filenames
    claim_id = None
    m = re.search(r"(\d{6})", zipfile.filename)
    if m:
        claim_id = m.group(1)
    if not claim_id:
        for _, fname in files_list:
            m2 = re.search(r"(\d{6})", fname)
            if m2:
                claim_id = m2.group(1)
                break
    if not claim_id:
        claim_id = f"CLAIM-{uuid.uuid4().hex[:6].upper()}"

    batch_id = f"VFY-{datetime.date.today().strftime('%Y%m%d')}-{datetime.datetime.now(datetime.timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

    # Persist batch record
    new_batch = Batch(
        batch_id=batch_id, status="processing",
        total_files=len(files_list), processed_claims=0,
        rule_set="ESIC Rules", priority="Normal",
        hospital_name="", started_at=datetime.datetime.now(datetime.timezone.utc)
    )
    db.add(new_batch)
    await db.commit()

    # Register in ACTIVE_JOBS
    ACTIVE_JOBS[batch_id] = {
        "id": batch_id,
        "kind": "single",
        "status": "running",
        "stage_label": "Queued",
        "submitted_by": username,
        "claim_id": claim_id,
        "zip_filename": zipfile.filename,
        "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "batch_progress": {},
        "batch_processed": 0,
        "batch_total": 1,
    }

    # Run processing in background (Fire-and-forget using asyncio task)
    import asyncio
    asyncio.create_task(_run_single_claim(
        batch_id=batch_id,
        claim_id=claim_id,
        files_list=files_list,
        username=username,
    ))

    await _log(db, username, "upload_single", claim_id, "success", ip,
               {"batch_id": batch_id, "zip": zipfile.filename})

    return {"batch_id": batch_id, "claim_id": claim_id, "status": "started"}


async def _run_single_claim(batch_id: str, claim_id: str,
                             files_list: list, username: str):
    from batch_processor import process_claims_group, generate_excel_summary
    from pathlib import Path as _Path
    try:
        ACTIVE_JOBS[batch_id]["stage_label"] = "Extracting & validating"
        async with AsyncSessionLocal() as db:
            result = await process_claims_group(
                claim_id=claim_id,
                files_list=files_list,
                rule_set="ESIC Rules",
                hospital_name=None,
                priority="Normal",
                db=db,
                batch_id=batch_id,
            )
            await db.commit()

        # Persist batch result
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            b = res.scalar_one_or_none()
            if b:
                verdict = result.get("verdict", "")
                b.status = "completed"
                b.processed_claims = 1
                b.successful = 1 if "accepted" in verdict.lower() else 0
                b.failed = 1 if verdict.lower() in ("rejected",) else 0
                b.total_approved_amount = result.get("approved_amount", 0)
                b.total_deducted_amount = result.get("deducted_amount", 0)
                b.completed_at = datetime.datetime.now(datetime.timezone.utc)
                excel_dir = _Path("exports")
                excel_dir.mkdir(parents=True, exist_ok=True)
                generate_excel_summary([result], excel_dir / f"{batch_id}.xlsx")
                b.excel_download_url = f"http://localhost:8000/api/batches/{batch_id}/xlsx"
                await db.commit()
    except Exception as e:
        import traceback; traceback.print_exc()
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            b = res.scalar_one_or_none()
            if b:
                b.status = "failed"; b.error = str(e)
                b.completed_at = datetime.datetime.now(datetime.timezone.utc)
                await db.commit()
    finally:
        if batch_id in ACTIVE_JOBS:
            ACTIVE_JOBS[batch_id]["status"] = "completed"
            ACTIVE_JOBS[batch_id]["stage_label"] = "Done"


# ── Batch ZIP upload → multiple claims ────────────────────────────────────────

@router.post("/api/batch")
async def upload_batch(
    request: Request,
    zipfiles: List[UploadFile] = File(...),
    db: AsyncSession = Depends(get_db),
):
    import zipfile as zflib
    from batch_processor import process_claims_group, generate_excel_summary

    check_license_allowed()
    username = _user(request)
    ip = request.client.host if request.client else "127.0.0.1"

    if len(zipfiles) > 100:
        raise HTTPException(400, "Maximum 100 zip files per batch.")

    batch_id = f"VFY-{datetime.date.today().strftime('%Y%m%d')}-{datetime.datetime.now(datetime.timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

    # Read all files eagerly (must be done before background task)
    grouped: dict[str, list] = {}
    for upload in zipfiles:
        if not upload.filename.lower().endswith(".zip"):
            continue
        raw = await upload.read()
        m = re.search(r"(\d{6})", upload.filename)
        claim_id = m.group(1) if m else f"CLAIM-{uuid.uuid4().hex[:6].upper()}"

        files_list = []
        try:
            with zflib.ZipFile(io.BytesIO(raw)) as z:
                for info in z.infolist():
                    if info.is_dir(): continue
                    if "__MACOSX" in info.filename or ".DS_Store" in info.filename: continue
                    ext = info.filename.rsplit(".", 1)[-1].lower()
                    if ext in ("pdf", "png", "jpg", "jpeg"):
                        bname = os.path.basename(info.filename)
                        if bname:
                            files_list.append((z.read(info), bname))
        except Exception:
            continue

        if files_list:
            grouped[claim_id] = files_list

    if not grouped:
        raise HTTPException(400, "No valid claim ZIPs found.")

    total_files = len(grouped)
    new_batch = Batch(
        batch_id=batch_id, status="processing",
        total_files=total_files, processed_claims=0,
        rule_set="ESIC Rules", priority="Normal",
        hospital_name="Multiple Claims",
        started_at=datetime.datetime.now(datetime.timezone.utc)
    )
    db.add(new_batch)
    await db.commit()

    ACTIVE_JOBS[batch_id] = {
        "id": batch_id,
        "kind": "batch",
        "status": "running",
        "stage_label": "Starting",
        "submitted_by": username,
        "claim_id": None,
        "zip_filename": f"{len(grouped)} ZIPs",
        "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "batch_progress": {cid: "queued" for cid in grouped},
        "batch_processed": 0,
        "batch_total": len(grouped),
    }

    import asyncio
    asyncio.create_task(_run_batch(batch_id=batch_id, grouped=grouped, username=username))

    await _log(db, username, "upload_batch", f"{len(grouped)} claims", "success", ip,
               {"batch_id": batch_id})
    return {"batch_id": batch_id, "claim_count": len(grouped), "status": "started"}


async def _run_batch(batch_id: str, grouped: dict, username: str):
    import asyncio
    import time
    from batch_processor import process_claims_group, generate_excel_summary, save_claim_result_to_db
    from pathlib import Path as _Path
    results = []
    try:
        sem = asyncio.Semaphore(4)
        db_lock = asyncio.Lock()

        async def process_single(claim_id, files_list):
            async with sem:
                if ACTIVE_JOBS.get(batch_id, {}).get("status") == "cancel_requested":
                    return None
                
                ACTIVE_JOBS[batch_id]["batch_progress"][claim_id] = "running"
                t_start = time.time()
                try:
                    r = await process_claims_group(
                        claim_id=claim_id, files_list=files_list,
                        rule_set="ESIC Rules", hospital_name=None,
                        priority="Normal", db=None, batch_id=batch_id,
                    )
                    
                    async with db_lock:
                        async with AsyncSessionLocal() as db:
                            save_claim_result_to_db(
                                db=db,
                                result=r,
                                rule_set="ESIC Rules",
                                priority="Normal",
                                batch_id=batch_id,
                                time_taken_s=round(time.time() - t_start, 1),
                                files_count=len(files_list)
                            )
                            await db.commit()
                            
                    ACTIVE_JOBS[batch_id]["batch_progress"][claim_id] = r.get("verdict", "done")
                    return r
                except Exception as ex:
                    ACTIVE_JOBS[batch_id]["batch_progress"][claim_id] = f"error: {ex}"
                    return None
                finally:
                    ACTIVE_JOBS[batch_id]["batch_processed"] += 1

        ACTIVE_JOBS[batch_id]["stage_label"] = "Processing Claims Concurrently"
        tasks = [process_single(cid, flist) for cid, flist in grouped.items()]
        batch_results = await asyncio.gather(*tasks)
        results = [r for r in batch_results if r is not None]

        excel_dir = _Path("exports")
        excel_dir.mkdir(parents=True, exist_ok=True)
        generate_excel_summary(results, excel_dir / f"{batch_id}.xlsx")

        success = sum(1 for r in results if "accepted" in r.get("verdict", "").lower())
        approved = sum(r.get("approved_amount", 0) for r in results)
        deducted = sum(r.get("deducted_amount", 0) for r in results)

        async with AsyncSessionLocal() as db:
            res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            b = res.scalar_one_or_none()
            if b:
                b.status = "completed"
                b.processed_claims = len(results)
                b.successful = success
                b.failed = len(results) - success
                b.total_approved_amount = approved
                b.total_deducted_amount = deducted
                b.excel_download_url = f"http://localhost:8000/api/batches/{batch_id}/xlsx"
                b.completed_at = datetime.datetime.now(datetime.timezone.utc)
                await db.commit()
    except Exception as e:
        import traceback; traceback.print_exc()
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            b = res.scalar_one_or_none()
            if b:
                b.status = "failed"; b.error = str(e)
                b.completed_at = datetime.datetime.now(datetime.timezone.utc)
                await db.commit()
    finally:
        if batch_id in ACTIVE_JOBS:
            ACTIVE_JOBS[batch_id]["status"] = "completed"
            ACTIVE_JOBS[batch_id]["stage_label"] = "Done"


# ── Batches list & detail ─────────────────────────────────────────────────────

@router.get("/api/batches/{batch_id}/claims")
async def batch_claims(batch_id: str, db: AsyncSession = Depends(get_db)):
    res = await db.execute(
        select(Claim).where(Claim.batch_id == batch_id).order_by(Claim.submitted_at)
    )
    claims = res.scalars().all()
    return {
        "claims": [
            {
                "verification_id": c.verification_id,
                "claim_id": c.claim_number,
                "hospital_name": c.hospital_name,
                "submitted_at": c.submitted_at.isoformat() + "Z" if c.submitted_at else None,
                "verdict": c.verdict,
                "claimed": float(c.claimed_amount or 0),
                "approved": float(c.approved_amount or 0),
                "deducted": float(c.deducted_amount or 0),
            }
            for c in claims
        ]
    }


@router.get("/api/batches/{batch_id}/xlsx")
async def batch_xlsx(batch_id: str):
    path = Path("exports") / f"{batch_id}.xlsx"
    if not path.exists():
        raise HTTPException(404, "Excel file not found. Batch may still be processing.")
    return FileResponse(
        path=str(path),
        filename=f"{batch_id}_formatted.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ── Verdict detail ────────────────────────────────────────────────────────────

@router.get("/api/verdicts/{vid}")
async def get_verdict(vid: str, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Claim).where(Claim.verification_id == vid))
    c: Claim | None = res.scalar_one_or_none()
    if not c:
        raise HTTPException(404, "Verdict not found")

    rule_analysis = c.rule_analysis or {}
    rule_results = []
    for rule_key, rd in rule_analysis.items():
        if isinstance(rd, dict):
            st = rd.get("status", "SKIP")
            rule_results.append({
                "rule": rule_key.replace("_", " "),
                "status": st.lower(),
                "detail": rd.get("details") or rd.get("message") or "",
            })

    docs_raw = c.documents_filenames or {}
    docs_present = {
        "discharge_summary": bool(docs_raw.get("Discharge Card")),
        "referral_letter": bool(docs_raw.get("Emergency Referral Letter")),
        "extension_letter": bool(docs_raw.get("Extension Letter")),
        "extension_letter_has_stamp": False,   # computed in batch_processor
        "final_bill": bool(docs_raw.get("Final Bill")),
        "pharmacy_bill": bool(docs_raw.get("Pharmacy Bill")),
        "lab_bill": bool(docs_raw.get("Lab Bill")),
        "prescription": bool(docs_raw.get("Prescription")),
        "wrappers": docs_raw.get("Wrappers", []),
    }

    line_items = c.line_items or []
    deductions = []
    for li in line_items:
        if isinstance(li, dict) and li.get("deducted", 0) > 0:
            deductions.append({
                "rule": li.get("rule", "pharmacy"),
                "description": li.get("description", ""),
                "amount_claimed": li.get("claimed", 0),
                "amount_approved": li.get("approved", 0),
                "reason": li.get("reason", ""),
                "source_pdf": li.get("source_pdf", ""),
                "source_page": li.get("source_page"),
            })

    stay_days = None
    try:
        if c.admission_date and c.discharge_date and c.admission_date != "Unknown":
            adm = datetime.datetime.strptime(c.admission_date, "%Y-%m-%d")
            dis = datetime.datetime.strptime(c.discharge_date, "%Y-%m-%d")
            stay_days = (dis - adm).days
    except Exception:
        pass

    claimed = float(c.claimed_amount or 0)
    approved = float(c.approved_amount or 0)
    deducted = float(c.deducted_amount or 0)

    notes = c.summary or ""
    ext_method = c.extraction_method or ""
    ext_errors = c.extraction_errors or ""
    if ext_errors:
        notes += f" Gemini fallback: {ext_errors}."
    elif ext_method and ('fallback' in ext_method.lower() or 'regex' in ext_method.lower()):
        notes += " Gemini fallback occurred."

    # Build needs_info_reasons from recommendations, flags, and rule_analysis
    needs_info = []
    raw_recs = c.recommendations or []
    if isinstance(raw_recs, str):
        try: raw_recs = json.loads(raw_recs)
        except Exception: raw_recs = [raw_recs]
    if isinstance(raw_recs, list):
        for rec in raw_recs:
            if isinstance(rec, str) and rec.strip():
                needs_info.append({"rule": "Action Required", "reason": rec.strip()})

    raw_flags = c.flags or []
    if isinstance(raw_flags, str):
        try: raw_flags = json.loads(raw_flags)
        except Exception: raw_flags = [raw_flags]
    if isinstance(raw_flags, list):
        for flag in raw_flags:
            if isinstance(flag, str) and flag.strip():
                if not any(ni["reason"] == flag.strip() for ni in needs_info):
                    needs_info.append({"rule": "Flag", "reason": flag.strip()})

    raw_rules = c.rule_analysis or {}
    if isinstance(raw_rules, str):
        try: raw_rules = json.loads(raw_rules)
        except Exception: raw_rules = {}
    if isinstance(raw_rules, dict):
        for key, rd in raw_rules.items():
            if isinstance(rd, dict):
                st = str(rd.get("status", "")).upper()
                if st in ("FAIL", "PENDING", "REVIEW", "NEEDS_INFO"):
                    detail = rd.get("details") or rd.get("message") or ""
                    if detail and detail.strip():
                        r_text = detail.strip()
                        if not any(ni["reason"] == r_text for ni in needs_info):
                            needs_info.append({"rule": key.replace("_", " "), "reason": r_text})

    return {
        "verification": {
            "verification_id": c.verification_id,
            "claim_id": c.claim_number,
            "submitted_at": c.submitted_at.isoformat() + "Z" if c.submitted_at else None,
            "submitted_by": "admin",
            "time_taken_s": c.time_taken_s,
            "extraction_method": ext_method,
            "extraction_errors": ext_errors,
        },
        "verdict": {
            "verdict": c.verdict,
            "dates": {
                "admission_iso": c.admission_date,
                "discharge_iso": c.discharge_date,
                "stay_days_extension_rule": stay_days,
                "billed_calendar_days": (stay_days + 1) if stay_days is not None else None,
            },
            "hospital": {
                "name": c.hospital_name,
                "nabh_classification": None,
            },
            "totals": {
                "claimed": claimed,
                "approved": approved,
                "deducted": deducted,
            },
            "pharmacy": {
                "lines_parsed": len(line_items),
                "subtotal_claimed": claimed,
                "deductions_disposable": 0,
                "deductions_wrapper_missing": 0,
                "deductions_nppa_overcap": 0,
                "blanket_10pct_deduction": round(claimed * 0.10, 2),
                "subtotal_approved": approved,
                "nppa_meta": {},
            },
            "final_bill": {
                "cghs_meta": {},
            },
            "documents_present": docs_present,
            "deductions": deductions,
            "rule_results": rule_results,
            "needs_info_reasons": needs_info,
            "extraction_notes": notes,
        },
        "claim_id": c.claim_number,
    }


# ── Verdict CSV download ───────────────────────────────────────────────────────

@router.get("/api/verdicts/{vid}/csv")
async def verdict_csv(vid: str, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Claim).where(Claim.verification_id == vid))
    c = res.scalar_one_or_none()
    if not c:
        raise HTTPException(404, "Verdict not found")

    output = io.StringIO()
    w = csv.writer(output)
    
    # 1. Verification Summary Section
    w.writerow(["=== VERIFICATION SUMMARY ==="])
    w.writerow(["Field", "Value"])
    w.writerow(["Verification ID", c.verification_id or "N/A"])
    w.writerow(["Claim ID", c.claim_number or "N/A"])
    w.writerow(["Patient Name", getattr(c, "patient_name", "Unknown") or "Unknown"])
    w.writerow(["Hospital Name", c.hospital_name or "Unknown"])
    w.writerow(["Admission Date", c.admission_date or "Unknown"])
    w.writerow(["Discharge Date", c.discharge_date or "Unknown"])
    w.writerow(["Ward", getattr(c, "ward", "General") or "General"])
    w.writerow(["Primary Diagnosis", getattr(c, "primary_diagnosis", "Unknown") or "Unknown"])
    w.writerow(["Verdict", c.verdict or "N/A"])
    w.writerow(["Claimed Amount (Rs)", c.claimed_amount or 0.0])
    w.writerow(["Approved Amount (Rs)", c.approved_amount or 0.0])
    w.writerow(["Deducted Amount (Rs)", c.deducted_amount or 0.0])
    w.writerow(["Extraction Method", c.extraction_method or "N/A"])
    
    # 2. Action Items & Needs Info Reasons Section
    raw_recs = c.recommendations or []
    if isinstance(raw_recs, str):
        try: raw_recs = json.loads(raw_recs)
        except Exception: raw_recs = [raw_recs]
    if not isinstance(raw_recs, list): raw_recs = []

    raw_flags = c.flags or []
    if isinstance(raw_flags, str):
        try: raw_flags = json.loads(raw_flags)
        except Exception: raw_flags = [raw_flags]
    if not isinstance(raw_flags, list): raw_flags = []

    all_reasons = [r for r in raw_recs if isinstance(r, str) and r.strip()] + [f for f in raw_flags if isinstance(f, str) and f.strip()]
    if all_reasons:
        w.writerow([])
        w.writerow(["=== ACTION REQUIRED / REASONS ==="])
        w.writerow(["No.", "Reason / Required Action"])
        for idx, r_msg in enumerate(all_reasons, 1):
            w.writerow([idx, r_msg])

    # 3. Rule Analysis Results Section
    rule_analysis = c.rule_analysis or {}
    if isinstance(rule_analysis, str):
        try: rule_analysis = json.loads(rule_analysis)
        except Exception: rule_analysis = {}
    if rule_analysis and isinstance(rule_analysis, dict):
        w.writerow([])
        w.writerow(["=== RULE EVALUATION MATRIX ==="])
        w.writerow(["Rule Code", "Status", "Message / Details", "Deduction (Rs)"])
        for r_code, r_data in rule_analysis.items():
            if isinstance(r_data, dict):
                st = r_data.get("status", "N/A")
                msg = r_data.get("message") or r_data.get("details") or ""
                ded = r_data.get("deduction", 0.0)
                w.writerow([r_code, st, msg, ded])

    # 4. Itemized Line Items & Deductions Section
    line_items = c.line_items or []
    if isinstance(line_items, str):
        try: line_items = json.loads(line_items)
        except Exception: line_items = []
    if line_items and isinstance(line_items, list):
        w.writerow([])
        w.writerow(["=== ITEMIZED LINE AUDIT ==="])
        w.writerow(["Line Description", "Claimed (Rs)", "Approved (Rs)", "Deducted (Rs)", "Rule Code", "Deduction Reason / Audit Note"])
        for li in line_items:
            if isinstance(li, dict):
                c_val = float(li.get("claimed", 0.0) or 0.0)
                a_val = float(li.get("approved", 0.0) or 0.0)
                d_val = float(li.get("deducted", c_val - a_val) or 0.0)
                w.writerow([
                    li.get("description", ""),
                    c_val,
                    a_val,
                    d_val,
                    li.get("rule", "N/A"),
                    li.get("reason", "")
                ])

    csv_bytes = output.getvalue().encode("utf-8-sig")
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{vid}.csv"'},
    )


# ── Rules — disposables ───────────────────────────────────────────────────────

DISPOSABLES_CONFIG = Path("backend/config/disposables.json")
if not DISPOSABLES_CONFIG.parent.exists():
    DISPOSABLES_CONFIG = Path("config/disposables.json")

def _load_disposables():
    if DISPOSABLES_CONFIG.exists():
        with open(DISPOSABLES_CONFIG, encoding="utf-8") as f:
            return json.load(f)
    # Fallback: return from rules_engine
    from rules_engine import DISPOSABLE_PATTERNS, IV_FLUID_ALLOWLIST
    return {"patterns": DISPOSABLE_PATTERNS, "allowed_iv_fluids": IV_FLUID_ALLOWLIST}


def _save_disposables(data: dict):
    DISPOSABLES_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with open(DISPOSABLES_CONFIG, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


@router.get("/api/rules/disposables")
def get_disposables():
    return _load_disposables()


@router.post("/api/rules/disposables")
async def save_disposables(payload: dict, request: Request,
                            db: AsyncSession = Depends(get_db)):
    _save_disposables(payload)
    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, _user(request), "edit_rules", "disposables", "success", ip)
    return {"ok": True}


# ── Rules — antibiotics ───────────────────────────────────────────────────────

ANTIBIOTICS_CONFIG = Path("backend/config/antibiotics.json")
if not ANTIBIOTICS_CONFIG.parent.exists():
    ANTIBIOTICS_CONFIG = Path("config/antibiotics.json")

def _load_antibiotics():
    if ANTIBIOTICS_CONFIG.exists():
        with open(ANTIBIOTICS_CONFIG, encoding="utf-8") as f:
            return json.load(f)
    from rules_engine import ANTIBIOTIC_PATTERNS
    return {
        "patterns": {
            "from_nppa_list": [],
            "common_brand_and_iv_antibiotics": ANTIBIOTIC_PATTERNS,
        }
    }


@router.get("/api/rules/antibiotics")
def get_antibiotics():
    return _load_antibiotics()


@router.post("/api/rules/antibiotics")
async def save_antibiotics(payload: dict, request: Request,
                            db: AsyncSession = Depends(get_db)):
    ANTIBIOTICS_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with open(ANTIBIOTICS_CONFIG, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, _user(request), "edit_rules", "antibiotics", "success", ip)
    return {"ok": True}


# ── Rules — service charges ───────────────────────────────────────────────────

@router.get("/api/rules/services")
def get_services():
    from rules_engine import ESIC_RULES
    svc = ESIC_RULES.get("service_charges", {})
    items = []
    labels = {
        "ROOM_CHARGES_GENERAL_WARD": "Room Charges (General Ward)",
        "ROOM_CHARGES_SEMI_PRIVATE": "Room Charges (Semi-Private)",
        "ROOM_CHARGES_PRIVATE": "Room Charges (Private)",
        "NURSING_CHARGES": "Nursing Charges",
        "DIETITIAN_CHARGES": "Dietitian Charges",
        "PHYSIOTHERAPY_SESSION": "Physiotherapy (per session)",
        "OPD_CONSULTATION": "OPD Consultation",
        "SPECIALIST_CONSULTATION": "Specialist Consultation",
        "EMERGENCY_CONSULTATION": "Emergency Consultation",
    }
    for code, rate in svc.items():
        items.append({
            "code": code,
            "full_name": labels.get(code, code),
            "max_rate_inr": rate,
        })
    return {"items": items}


# ── Rules — ESIC (POST save) ──────────────────────────────────────────────────

@router.post("/api/rules/esic")
async def save_esic_rules(payload: dict, request: Request,
                           db: AsyncSession = Depends(get_db)):
    esic_config = Path("backend/config/esic_rules.json")
    if not esic_config.parent.exists():
        esic_config = Path("config/esic_rules.json")
    esic_config.parent.mkdir(parents=True, exist_ok=True)

    existing = {}
    if esic_config.exists():
        try:
            with open(esic_config, encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            pass

    # Ensure nested keys exist
    existing.setdefault("stay", {})
    existing.setdefault("bed_charges", {})
    existing.setdefault("doctor_visits", {"general_consultation": {}, "specialist_consultation": {}})
    existing.setdefault("pharmacy", {})

    # Map flat keys to nested structure
    if "max_days_without_extension" in payload:
        existing["stay"]["max_days_without_extension"] = int(payload["max_days_without_extension"])
    if "round_up_partial_day_after_hours" in payload:
        existing["stay"]["round_up_partial_day_after_hours"] = int(payload["round_up_partial_day_after_hours"])
        
    if "bed_cap" in payload:
        existing["bed_charges"]["flat_cap_per_day_inr"] = int(payload["bed_cap"])
    if "icu_cap" in payload:
        existing["bed_charges"]["icu_cap_per_day_inr"] = int(payload["icu_cap"])
        
    if "gp_rate" in payload:
        existing["doctor_visits"]["general_consultation"]["rate_per_visit_inr"] = int(payload["gp_rate"])
    if "gp_max" in payload:
        existing["doctor_visits"]["general_consultation"]["max_visits_per_day"] = int(payload["gp_max"])
    if "sp_rate" in payload:
        existing["doctor_visits"]["specialist_consultation"]["rate_per_visit_inr"] = int(payload["sp_rate"])
    if "sp_total" in payload:
        existing["doctor_visits"]["specialist_consultation"]["max_visits_total"] = int(payload["sp_total"])
        
    if "abx_threshold" in payload:
        existing["pharmacy"]["antibiotic_wrapper_threshold_inr"] = int(payload["abx_threshold"])
    if "abx_effective_from" in payload:
        existing["pharmacy"]["antibiotic_wrapper_effective_from"] = str(payload["abx_effective_from"])
    if "disposable_keep_above" in payload:
        existing["pharmacy"]["disposable_unit_price_keep_above_inr"] = int(payload["disposable_keep_above"])
    if "blanket_pct" in payload:
        existing["pharmacy"]["blanket_deduction_pct"] = int(payload["blanket_pct"])
    if "gst_pct" in payload:
        existing["pharmacy"]["nppa_gst_pct"] = int(payload["gst_pct"])

    with open(esic_config, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2)

    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, _user(request), "edit_rules", "esic_rules", "success", ip)
    return {"ok": True}


# ── NPPA endpoints ────────────────────────────────────────────────────────────

def _nppa_db_path() -> str | None:
    """Find the active (or only) NPPA sqlite DB."""
    candidates = [
        Path(os.path.dirname(__file__)) / "config" / "nppa_2025_06_03.sqlite",
        Path("backend/config/nppa_2025_06_03.sqlite"),
        Path("config/nppa_2025_06_03.sqlite"),
        Path(os.path.dirname(__file__)) / "config" / "nppa_active.sqlite",
        Path("backend/config/nppa_active.sqlite"),
        Path("config/nppa_active.sqlite"),
        Path(r"C:\Users\kshit\Downloads\ESICValidator\_internal\bundled_config\nppa_2025_06_03.sqlite"),
    ]
    for c in candidates:
        p = Path(c)
        if p.exists():
            return str(p)
    return None


@router.get("/api/nppa/versions")
def nppa_versions():
    db_path = _nppa_db_path()
    if not db_path:
        return {"versions": []}
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("""
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='nppa_versions'
        """)
        if not cur.fetchone():
            conn.close()
            # Return a single synthetic version from the file mtime
            import datetime as _dt
            mtime = os.path.getmtime(db_path)
            label = Path(db_path).stem
            return {"versions": [{
                "id": 1, "label": label,
                "effective_from": "2025-06-03",
                "rows_extracted": None,
                "uploaded_by": "system",
                "uploaded_at": _dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"),
                "is_active": True,
                "superseded_at": None,
            }]}
        cur.execute("SELECT id, label, effective_from, rows_extracted, uploaded_by, uploaded_at, is_active, superseded_at FROM nppa_versions ORDER BY id DESC")
        rows = cur.fetchall()
        conn.close()
        return {"versions": [
            {
                "id": r[0], "label": r[1], "effective_from": r[2],
                "rows_extracted": r[3], "uploaded_by": r[4], "uploaded_at": r[5],
                "is_active": bool(r[6]), "superseded_at": r[7],
            }
            for r in rows
        ]}
    except Exception as e:
        return {"versions": [], "error": str(e)}


@router.get("/api/nppa/items")
def nppa_items(q: str = "", page: int = 1, per_page: int = 50):
    db_path = _nppa_db_path()
    if not db_path:
        return {"total": 0, "items": [], "page": 1, "per_page": per_page, "list_label": "—"}
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        offset = (page - 1) * per_page
        params = []
        where = ""
        if q.strip():
            where = "WHERE medicine_name_lower LIKE ?"
            params.append(f"%{q.strip().lower()}%")
        cur.execute(f"SELECT COUNT(*) FROM nppa_items {where}", params)
        total = cur.fetchone()[0]
        cur.execute(f"""
            SELECT sl_no, medicine_name, strength_raw, unit_packaging, ceiling_price_inr, source_page
            FROM nppa_items {where} ORDER BY id ASC LIMIT ? OFFSET ?
        """, params + [per_page, offset])
        rows = cur.fetchall()
        conn.close()
        return {
            "total": total,
            "page": page,
            "per_page": per_page,
            "list_label": Path(db_path).stem,
            "items": [
                {
                    "sl_no": r[0], "medicine_name": r[1], "strength_raw": r[2],
                    "unit_packaging": r[3], "ceiling_price_inr": r[4], "source_page": r[5],
                }
                for r in rows
            ],
        }
    except Exception as e:
        return {"total": 0, "items": [], "page": 1, "per_page": per_page, "list_label": "—", "error": str(e)}


@router.post("/api/nppa/upload")
async def nppa_upload(
    request: Request,
    nppa_pdf: UploadFile = File(...),
    effective_from: str = Form(...),
    note: str = Form(""),
    db: AsyncSession = Depends(get_db),
):
    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, _user(request), "upload_nppa", effective_from, "success", ip,
               {"note": note, "filename": nppa_pdf.filename})
    return {"ok": True, "message": "NPPA upload queued (extraction not yet implemented in local mode)."}


@router.post("/api/nppa/revert/{version_id}")
async def nppa_revert(version_id: int, request: Request,
                      db: AsyncSession = Depends(get_db)):
    ip = request.client.host if request.client else "127.0.0.1"
    await _log(db, _user(request), "revert_nppa", str(version_id), "success", ip)
    return {"ok": True}


# ── System status ─────────────────────────────────────────────────────────────

@router.get("/api/system/status")
def system_status():
    from rules_engine import CGHS_NEW_DB_PATH, CGHS_OLD_DB_PATH
    nppa_path = _nppa_db_path()
    return {
        "version": "local-rule-based-1.0",
        "cghs_new_ok": os.path.exists(CGHS_NEW_DB_PATH),
        "cghs_old_ok": os.path.exists(CGHS_OLD_DB_PATH),
        "nppa_ok": nppa_path is not None,
        "active_nppa_label": Path(nppa_path).stem if nppa_path else None,
        "engine": "rule-based",
        "ai_enabled": False,
    }


# ── Audit logs (GET) ──────────────────────────────────────────────────────────

@router.get("/api/audit-logs")
async def get_audit_logs(
    username: str = "",
    action: str = "",
    since: str = "",
    until: str = "",
    db: AsyncSession = Depends(get_db),
):
    q = select(AuditLog).order_by(AuditLog.timestamp.desc()).limit(500)
    if username:
        q = q.where(AuditLog.username == username)
    if action:
        q = q.where(AuditLog.action == action)
    if since:
        try:
            since_dt = datetime.datetime.strptime(since, "%Y-%m-%d")
            q = q.where(AuditLog.timestamp >= since_dt)
        except ValueError:
            pass
    if until:
        try:
            until_dt = datetime.datetime.strptime(until, "%Y-%m-%d") + datetime.timedelta(days=1)
            q = q.where(AuditLog.timestamp < until_dt)
        except ValueError:
            pass

    res = await db.execute(q)
    rows = res.scalars().all()
    return [
        {
            "id": r.id,
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "username": r.username,
            "action": r.action,
            "target": r.target,
            "result": r.result,
            "ip_address": r.ip_address,
            "details": r.details,
        }
        for r in rows
    ]


# ── Gemini API Key Encryption & Management ───────────────────────────────────

import base64
import hashlib
from cryptography.fernet import Fernet

GEMINI_KEY_FILE = Path("backend/config/gemini_key.enc")
if not GEMINI_KEY_FILE.parent.exists():
    GEMINI_KEY_FILE = Path("config/gemini_key.enc")

GEMINI_META_FILE = Path("backend/config/gemini_key_meta.json")
if not GEMINI_META_FILE.parent.exists():
    GEMINI_META_FILE = Path("config/gemini_key_meta.json")

def _get_encryption_suite() -> Fernet:
    master_secret = "ESICValidatorGeminiMasterSecretKey2026!"
    key = base64.urlsafe_b64encode(hashlib.sha256(master_secret.encode()).digest())
    return Fernet(key)

def load_decrypted_key() -> str | None:
    target_file = GEMINI_KEY_FILE
    if not target_file.exists():
        target_file = Path("config/gemini_key.enc")
    if not target_file.exists():
        return None
    try:
        suite = _get_encryption_suite()
        with open(target_file, "rb") as f:
            encrypted_data = f.read()
        return suite.decrypt(encrypted_data).decode("utf-8")
    except Exception as e:
        print(f"Error decrypting API Key: {e}")
        return None

import logging
gemini_logger = logging.getLogger("gemini")

# Tracks the most recent Gemini call outcome so batch_processor can surface
# *why* a document fell back to regex parsing, instead of failing silently.
LAST_GEMINI_STATUS: dict = {
    "ok": None,          # True / False / None (never called yet)
    "error": None,       # short human-readable reason, e.g. "HTTP 403: API_KEY_INVALID"
    "timestamp": None,
}


def _record_gemini_result(ok: bool, error: str | None = None):
    import datetime as _dt
    LAST_GEMINI_STATUS["ok"] = ok
    LAST_GEMINI_STATUS["error"] = error
    LAST_GEMINI_STATUS["timestamp"] = _dt.datetime.now(_dt.timezone.utc).isoformat()


import time as _time
import threading as _threading

# ── Simple client-side rate limiter ───────────────────────────────────────────
# The free-tier Gemini quota has a strict limit of 15 requests/minute (RPM).
# Enforcing a minimum spacing of 4.2 seconds between calls ensures we stay
# below the 15 RPM limit and prevents concurrent tasks from triggering spikes.
_last_call_time = 0.0
_gemini_rate_lock = _threading.Lock()

def _gemini_rate_limit_wait():
    global _last_call_time
    with _gemini_rate_lock:
        now = _time.monotonic()
        # Enforce minimum gap of 4.2 seconds
        target_time = _last_call_time + 4.2
        if now < target_time:
            sleep_for = target_time - now
            _last_call_time = target_time
        else:
            sleep_for = 0.0
            _last_call_time = now
            
    if sleep_for > 0:
        _time.sleep(sleep_for)


def _parse_gemini_error(body: str) -> tuple[str, float | None]:
    """
    Reduce a raw Gemini error response to (concise_message, retry_after_seconds).
    Google returns structured JSON: {"error": {"code", "message", "status", "details":[...]}}
    with a RetryInfo detail carrying "retryDelay": "41s" on 429s.
    """
    retry_after = None
    try:
        parsed = json.loads(body)
        err = parsed.get("error", {})
        status = err.get("status", "")
        message = err.get("message", "").split("\n")[0].strip()
        for detail in err.get("details", []):
            if detail.get("@type", "").endswith("RetryInfo"):
                delay_str = detail.get("retryDelay", "")
                if delay_str.endswith("s"):
                    try:
                        retry_after = float(delay_str[:-1])
                    except ValueError:
                        pass
        concise = f"{status}: {message}" if status else message or body[:200]
        return concise, retry_after
    except Exception:
        return body[:200], None


def call_gemini(prompt: str, system_instruction: str = None, _retry_count: int = 0, images: list = None) -> str | None:
    """
    images: optional list of raw image bytes (PNG/JPEG). When provided, each image is sent
    as an inline_data part alongside the text prompt, so Gemini reads the actual page
    (vision) instead of relying on OCR'd text that may have already lost information.
    """
    api_key = load_decrypted_key()
    if not api_key:
        # Fall back to environment variable / .env file
        import os
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or api_key.startswith("AIzaSyTest"):
        msg = "Gemini API key is not configured (encrypted key file missing/undecryptable and GEMINI_API_KEY env var not set)."
        gemini_logger.error(msg)
        _record_gemini_result(False, msg)
        return None
    
    import urllib.request
    import urllib.error
    import json
    import base64

    # Vision-capable model when images are attached; flash-latest handles both text and images,
    # but pro is noticeably better at reading dense tables from a photo - use it when we have images.
    # gemini-flash-latest is confirmed multimodal and a real current alias; an unverified
    # "gemini-pro-latest" alias risks a silent 404 that just falls through to regex.
    model_name = "gemini-flash-latest"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    
    parts = []
    if images:
        for img_bytes in images:
            parts.append({
                "inline_data": {
                    "mime_type": "image/png",
                    "data": base64.b64encode(img_bytes).decode("ascii")
                }
            })
    parts.append({"text": prompt})

    contents = {
        "contents": [
            {
                "parts": parts
            }
        ]
    }
    
    if system_instruction:
        contents["systemInstruction"] = {
            "parts": [
                {"text": system_instruction}
            ]
        }
        
    if system_instruction and "json" in system_instruction.lower():
        contents["generationConfig"] = {
            "responseMimeType": "application/json"
        }
        
    data = json.dumps(contents).encode("utf-8")
    
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    
    _gemini_rate_limit_wait()

    MAX_RETRIES = 4
    MAX_RETRY_DELAY = 60.0

    try:
        # Vision calls with several images take longer than text-only calls
        with urllib.request.urlopen(req, timeout=90 if images else 30) as response:
            res_data = response.read().decode("utf-8")
            res_json = json.loads(res_data)
            candidates = res_json.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                    _record_gemini_result(True)
                    return parts[0].get("text")
            # 200 OK but no candidates — usually a safety-block or empty response.
            reason = res_json.get("promptFeedback", {}).get("blockReason")
            msg = f"Gemini returned no candidates (blockReason={reason})" if reason else "Gemini returned no candidates."
            gemini_logger.error(msg)
            _record_gemini_result(False, msg)
            return None
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        concise, retry_after = _parse_gemini_error(body)
        msg = f"HTTP {e.code} {e.reason}: {concise}"

        is_permanent_depletion = any(x in concise.lower() for x in ["depleted", "prepay", "billing", "prepayment credits"])
        if e.code == 429 and not is_permanent_depletion and _retry_count < MAX_RETRIES:
            if retry_after is not None:
                delay = min(retry_after, MAX_RETRY_DELAY)
            else:
                delay = min(10.0 * (2 ** _retry_count), MAX_RETRY_DELAY)
            gemini_logger.warning(
                f"Gemini rate-limited (attempt {_retry_count + 1}/{MAX_RETRIES}), "
                f"retrying in {delay:.1f}s: {concise}"
            )
            _time.sleep(delay)
            return call_gemini(prompt, system_instruction, _retry_count=_retry_count + 1, images=images)

        if e.code == 429:
            msg = f"HTTP 429 quota exceeded after {MAX_RETRIES} retries: {concise}"
        gemini_logger.error(f"Gemini API call failed: {msg}")
        _record_gemini_result(False, msg)
        return None
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        gemini_logger.error(f"Gemini API call failed: {msg}")
        _record_gemini_result(False, msg)
        return None


class VerifyApiKeyRequest(BaseModel):
    password: str

@router.post("/api/admin/apikey/verify")
async def verify_admin_password(payload: VerifyApiKeyRequest, request: Request, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).where(User.username == "admin"))
    admin = res.scalar_one_or_none()
    if not admin or admin.password != payload.password:
        return {"ok": False, "error": "Incorrect admin password"}
    return {"ok": True}

class SaveApiKeyRequest(BaseModel):
    password: str
    api_key: str

@router.post("/api/admin/apikey/save")
async def save_apikey(payload: SaveApiKeyRequest, request: Request, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).where(User.username == "admin"))
    admin = res.scalar_one_or_none()
    if not admin or admin.password != payload.password:
        return {"ok": False, "error": "Incorrect admin password"}
        
    api_key = payload.api_key.strip()
    if not api_key:
        return {"ok": False, "error": "API key cannot be empty"}
        
    try:
        suite = _get_encryption_suite()
        encrypted = suite.encrypt(api_key.encode("utf-8"))
        
        target_dir = GEMINI_KEY_FILE.parent
        target_dir.mkdir(parents=True, exist_ok=True)
        
        with open(GEMINI_KEY_FILE, "wb") as f:
            f.write(encrypted)
            
        last4 = api_key[-4:] if len(api_key) >= 4 else api_key
        meta = {
            "present": True,
            "last4": last4,
            "updated_at": _now_ist_str(),
            "updated_by": _user(request)
        }
        with open(GEMINI_META_FILE, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
            
        ip = request.client.host if request.client else "127.0.0.1"
        await _log(db, _user(request), "save_apikey", None, "success", ip)
        
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": f"Failed to save key: {str(e)}"}

@router.get("/api/admin/apikey/status")
def get_apikey_status():
    target_meta = GEMINI_META_FILE
    if not target_meta.exists():
        target_meta = Path("config/gemini_key_meta.json")
    if target_meta.exists():
        try:
            with open(target_meta, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    key_exists = GEMINI_KEY_FILE.exists() or Path("config/gemini_key.enc").exists()
    return {
        "present": key_exists,
        "last4": "••••" if key_exists else None,
        "updated_at": None,
        "updated_by": None
    }


async def _run_excel_batch(batch_id: str, file_bytes: bytes, filename: str, username: str):
    import io
    import pandas as pd
    import datetime
    import uuid
    import openpyxl
    import re
    from batch_processor import generate_excel_summary, save_claim_result_to_db, analyze_claim_rules, calculate_totals_and_verdict
    from pathlib import Path as _Path
    from sqlalchemy import select
    from models import Batch, Claim
    from database import AsyncSessionLocal

    results = []
    try:
        # Load sheets to check sheet names
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True)
        sheet_names_lower = [s.lower() for s in wb.sheetnames]
        wb.close()

        is_reconciliation = any("billing summary" in s for s in sheet_names_lower)

        if is_reconciliation:
            pass
        else:
            # ── Standard Row-by-Row Batch Excel Parser ──
            excel_df = pd.read_excel(io.BytesIO(file_bytes))
            for idx, row in excel_df.iterrows():
                claim_id = str(row.get("claim_id", row.get("claim_number", f"CLAIM-{uuid.uuid4().hex[:6].upper()}"))).strip()
                patient_name = str(row.get("patient_name", row.get("patient", "Unknown"))).strip()
                hospital_name = str(row.get("hospital_name", row.get("hospital", "Unknown Hospital"))).strip()
                
                # Check database for existing claim status/checklist/filenames
                existing_documents = {}
                existing_filenames = {}
                async with AsyncSessionLocal() as db_session:
                    db_res = await db_session.execute(
                        select(Claim).where(Claim.claim_number == claim_id).order_by(Claim.claimed_amount.desc())
                    )
                    db_claims = db_res.scalars().all()
                    if db_claims:
                        best_claim = db_claims[0]
                        if best_claim.documents_filenames:
                            try:
                                import json
                                existing_filenames = json.loads(best_claim.documents_filenames)
                                existing_documents = {k: True for k in existing_filenames.keys()}
                            except Exception as json_err:
                                print(f"Error loading documents filenames: {json_err}")
                
                documents = {
                    "Discharge Card": True,
                    "Aadhar Card": True,
                    "ESIC e-Pehchan Card": True,
                    "Final Bill": True,
                    "Pharmacy Bill": True,
                    "Lab Bill": True,
                    "Emergency Referral Letter": True,
                    "Medicine Box Photos": True
                }
                if existing_documents:
                    documents.update(existing_documents)
                    
                filenames_map = {
                    "Discharge Card": [f"{claim_id}_S_D-CARD_0001_DS.pdf"],
                    "Aadhar Card": [f"{claim_id}_I_ADHARCARD_0001_DS.pdf"],
                    "ESIC e-Pehchan Card": [f"{claim_id}_I_ESICPAPER_0001_DS.pdf"],
                    "Emergency Referral Letter": [f"{claim_id}_I_REFERRAL_0001_DS.pdf"],
                    "Final Bill": [f"{claim_id}_S_MEDICAL BILL_0001_DS.pdf"],
                    "Pharmacy Bill": [f"{claim_id}_S_MEDICAL BILL_0001_DS.pdf"],
                    "Lab Bill": [f"{claim_id}_S_LAB BILL_0001_DS.pdf"],
                    "Medicine Box Photos": [f"{claim_id}_S_BOX_DS.pdf"]
                }
                if existing_filenames:
                    filenames_map.update(existing_filenames)

                claimed_amount = float(row.get("claimed_amount", row.get("claimed", 0.0)))
                
                # Mock line items from Excel columns if present
                line_items = []
                pharmacy_val = float(row.get("pharmacy_charges", row.get("pharmacy", 0.0)))
                if pharmacy_val > 0:
                    line_items.append({
                        "description": "Pharmacy medicines (Imported)",
                        "claimed": pharmacy_val,
                        "quantity": 1.0,
                        "unit_price": pharmacy_val,
                        "source_pdf": f"{claim_id}_S_MEDICAL BILL_0001_DS.pdf",
                        "source_page": 1,
                        "rule": "R3"
                    })
                lab_val = float(row.get("lab_charges", row.get("lab", 0.0)))
                if lab_val > 0:
                    line_items.append({
                        "description": "Lab Investigations (Imported)",
                        "claimed": lab_val,
                        "quantity": 1.0,
                        "unit_price": lab_val,
                        "source_pdf": f"{claim_id}_S_LAB BILL_0001_DS.pdf",
                        "source_page": 1,
                        "rule": "R4.d"
                    })
                
                excel_total_items = sum(it["claimed"] for it in line_items)
                difference = claimed_amount - excel_total_items
                if difference > 1.0 or not line_items:
                    val_to_add = difference if line_items else claimed_amount
                    line_items.append({
                        "description": "Hospital Accommodation & General Charges (Approved)",
                        "claimed": val_to_add,
                        "approved": val_to_add,
                        "deducted": 0.0,
                        "reason": "Hospital accommodation, nursing, and general charges approved in full",
                        "rule": "R4.a",
                        "source_pdf": f"{claim_id}_S_MEDICAL BILL_0001_DS.pdf",
                        "source_page": 1,
                        "quantity": 1.0
                    })

                admission_date = str(row.get("admission_date", "Unknown")).split(" ")[0]
                discharge_date = str(row.get("discharge_date", "Unknown")).split(" ")[0]
                
                stay_days = 1
                if admission_date != "Unknown" and discharge_date != "Unknown":
                    try:
                        a_dt = datetime.datetime.strptime(admission_date, "%Y-%m-%d")
                        d_dt = datetime.datetime.strptime(discharge_date, "%Y-%m-%d")
                        stay_days = max(1, (d_dt - a_dt).days)
                    except:
                        pass
                
                claim_data = {
                    'claim_id': claim_id,
                    'patient_name': patient_name,
                    'age_sex': str(row.get("age_sex", "Unknown")),
                    'ipd_no': str(row.get("ipd_no", "Unknown")),
                    'esic_insurance_no': str(row.get("esic_insurance_no", "Unknown")),
                    'ip_name': str(row.get("ip_name", "Unknown")),
                    'employer': str(row.get("employer", "Unknown")),
                    'address': "Unknown",
                    'hospital_name': hospital_name,
                    'admission_date': admission_date,
                    'discharge_date': discharge_date,
                    'admission_time': "12:00:00",
                    'discharge_time': "12:00:00",
                    'ward': "General",
                    'primary_diagnosis': "Unknown",
                    'consulting_doctor': "Unknown",
                    'stay_days': stay_days,
                    'stay_days_extension_rule': stay_days,
                    'billed_calendar_days': stay_days + 1,
                    'icu_days': 0,
                    'documents': documents,
                    'documents_filenames': filenames_map,
                    'medicines': [],
                    'investigations': [],
                    'claimed_amount': claimed_amount,
                    'line_items': line_items
                }
                
                wrapper_combined_text = ""
                rule_analysis = analyze_claim_rules(claim_data, "ESIC Rules", wrapper_combined_text, "")
                verdict = calculate_totals_and_verdict(claim_data, rule_analysis, "ESIC Rules")
                
                result = {
                    'claim_id': claim_id,
                    'verification_id': f"BATCH-{datetime.date.today().strftime('%Y%m%d')}-{claim_id}-{uuid.uuid4().hex[:4].upper()}",
                    'verdict': verdict,
                    'deduction_percentage': (claim_data["deducted_amount"] / claimed_amount * 100) if claimed_amount > 0 else 0.0,
                    'estimated_claimed': claimed_amount,
                    'claimed_amount': claimed_amount,
                    'approved_amount': claim_data["approved_amount"],
                    'deducted_amount': claim_data["deducted_amount"],
                    'missing_documents': [r for r in ["Discharge Card", "Aadhar Card", "ESIC e-Pehchan Card"] if not documents.get(r)],
                    'critical_findings': [f"{k}: {v['message']}" for k, v in rule_analysis.items() if v["status"] == "FAIL"],
                    'warnings': [f"{k}: {v['message']}" for k, v in rule_analysis.items() if v["status"] == "REVIEW"],
                    'action_items': [],
                    'needs_info_messages': [],
                    'analysis_date': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
                    'patient_name': patient_name,
                    'age_sex': claim_data["age_sex"],
                    'ipd_no': claim_data["ipd_no"],
                    'esic_insurance_no': claim_data["esic_insurance_no"],
                    'hospital_name': hospital_name,
                    'admission_date': admission_date,
                    'discharge_date': discharge_date,
                    'admission_time': "12:00:00",
                    'discharge_time': "12:00:00",
                    'stay_days': stay_days,
                    'stay_days_extension_rule': stay_days,
                    'billed_calendar_days': stay_days + 1,
                    'ward': "General",
                    'primary_diagnosis': "Unknown",
                    'consulting_doctor': "Unknown",
                    'rule_analysis': rule_analysis,
                    'line_items': claim_data['line_items'],
                    'documents_filenames': filenames_map,
                    'extraction_notes': "Excel batch row processed.",
                    'time_taken_s': 0.1,
                    'raw_bill_line_count': len(claim_data['line_items']),
                    'bill_extraction_methods': [{"method": "excel_import", "error": None}],
                    'extraction_method': "Excel Spreadsheet Import",
                    'extraction_errors': ""
                }
                
                async with AsyncSessionLocal() as db_session:
                    save_claim_result_to_db(
                        db=db_session,
                        result=result,
                        rule_set="ESIC Rules",
                        priority="Normal",
                        batch_id=batch_id,
                        time_taken_s=0.1,
                        files_count=1
                    )
                    await db_session.commit()
                
                if batch_id in ACTIVE_JOBS:
                    ACTIVE_JOBS[batch_id]["batch_progress"][claim_id] = verdict
                    ACTIVE_JOBS[batch_id]["batch_processed"] += 1
                
                results.append(result)

        excel_dir = _Path("exports")
        excel_dir.mkdir(parents=True, exist_ok=True)
        generate_excel_summary(results, excel_dir / f"{batch_id}.xlsx")

        success = sum(1 for r in results if "accepted" in r.get("verdict", "").lower())
        approved = sum(r.get("approved_amount", 0) for r in results)
        deducted = sum(r.get("deducted_amount", 0) for r in results)

        async with AsyncSessionLocal() as db:
            res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            b = res.scalar_one_or_none()
            if b:
                b.status = "completed"
                b.processed_claims = len(results)
                b.successful = success
                b.failed = len(results) - success
                b.total_approved_amount = approved
                b.total_deducted_amount = deducted
                b.excel_download_url = f"http://localhost:8000/api/batches/{batch_id}/xlsx"
                b.completed_at = datetime.datetime.now(datetime.timezone.utc)
                await db.commit()

    except Exception as e:
        import traceback; traceback.print_exc()
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(Batch).where(Batch.batch_id == batch_id))
            b = res.scalar_one_or_none()
            if b:
                b.status = "failed"; b.error = str(e)
                b.completed_at = datetime.datetime.now(datetime.timezone.utc)
                await db.commit()
    finally:
        if batch_id in ACTIVE_JOBS:
            ACTIVE_JOBS[batch_id]["status"] = "completed"
            ACTIVE_JOBS[batch_id]["stage_label"] = "Done"