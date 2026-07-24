"""
flask_app.py — ESIC Claim Validator Flask Server
Matches the reference system (ESICValidator.exe) architecture exactly:
  - Server-side Jinja2 rendering
  - Session-based login (no JWT)
  - All routes matching the reference system
  - Job queue with cancel support
  - Admin destroy capability
"""
import os
import sys
import json
import re
import csv
import io
import uuid
import time
import datetime
import sqlite3
import threading
import asyncio
import zipfile as zflib
from pathlib import Path
from functools import wraps

# ── Load .env early (before any os.environ reads) ───────────────────────────────
_ENV_FILE = Path(__file__).parent / ".env"
if _ENV_FILE.exists():
    with open(_ENV_FILE, encoding="utf-8") as _ef:
        for _line in _ef:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                _k = _k.strip()
                _v = _v.strip().strip('"').strip("'")
                if _k and _k not in os.environ:
                    os.environ[_k] = _v

from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, g, jsonify, send_file, abort, Response)


# ── Path setup ──────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
CONFIG_DIR = BASE_DIR / "config"
EXPORTS_DIR = BASE_DIR / "exports"
WEBAPP_DIR = BASE_DIR / "webapp"
TEMPLATES_DIR = WEBAPP_DIR / "templates"
STATIC_DIR = WEBAPP_DIR / "static"

# Ensure directories exist
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

# ── Flask app ───────────────────────────────────────────────────────────────────
app = Flask(
    __name__,
    template_folder=str(TEMPLATES_DIR),
    static_folder=str(STATIC_DIR),
    static_url_path="/static",
)
app.secret_key = os.environ.get("FLASK_SECRET", "esic-validator-secret-key-2025")
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024  # 500MB

# Add enumerate to Jinja2 globals
app.jinja_env.globals["enumerate"] = enumerate


def _migrate_db():
    """Add missing columns to existing SQLite database (safe migrations)."""
    db_path = get_db_path()
    if not Path(db_path).exists():
        return
    try:
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        migrations = [
            ("batches", "batch_seq", "INTEGER"),
            ("batches", "submitted_by", "TEXT"),
            ("claims", "batch_seq", "INTEGER"),
            ("claims", "submitted_by", "TEXT"),
        ]
        for table, col, col_type in migrations:
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
                print(f"Migration: Added {table}.{col}")
            except sqlite3.OperationalError:
                pass  # column already exists
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"DB migration warning: {e}")

# ── In-memory job queue ─────────────────────────────────────────────────────────
# { job_id: { id, kind, status, stage_label, submitted_by, claim_id,
#             zip_filename, started_at, batch_progress, batch_processed, batch_total } }
ACTIVE_JOBS: dict = {}
_jobs_lock = threading.Lock()

# ── Sequential batch numbering ───────────────────────────────────────────────────
_batch_seq_lock = threading.Lock()

# ── IST timezone helper ──────────────────────────────────────────────────────────
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

def now_ist():
    return datetime.datetime.now(IST)

def to_ist(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(IST)

# ── Database helpers ─────────────────────────────────────────────────────────────
def get_db_path():
    candidates = [
        BASE_DIR / "esic_validator.db",
        BASE_DIR.parent / "esic_validator.db",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return str(BASE_DIR / "esic_validator.db")

def db_conn():
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def find_config(filename: str) -> str:
    candidates = [
        CONFIG_DIR / filename,
        BASE_DIR.parent / "config" / filename,
        Path(r"C:\Users\kshit\Downloads\ESICValidator\_internal\bundled_config") / filename,
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return str(CONFIG_DIR / filename)

# ── Jinja2 Filters ───────────────────────────────────────────────────────────────
DOCTOR_REVIEW_PCT = 20.0  # > 20% deduction triggers Doctor's Review

@app.template_filter("ist")
def filter_ist(dt_val):
    if not dt_val:
        return "—"
    try:
        if isinstance(dt_val, str):
            dt_val = dt_val.replace("Z", "+00:00")
            dt_val = datetime.datetime.fromisoformat(dt_val)
        dt_ist = to_ist(dt_val)
        return dt_ist.strftime("%d %b %Y, %H:%M IST")
    except Exception:
        return str(dt_val)

@app.template_filter("duration")
def filter_duration(seconds):
    if seconds is None:
        return "—"
    try:
        s = float(seconds)
        if s < 60:
            return f"{s:.1f}s"
        m = int(s // 60)
        sec = int(s % 60)
        return f"{m}m {sec}s"
    except Exception:
        return str(seconds)

@app.template_filter("verdict_class")
def filter_verdict_class(verdict, claimed=None, deducted=None):
    if not verdict:
        return "verdict-info"
    v = str(verdict).upper()
    if v == "ACCEPTED_WITH_DEDUCTION":
        if claimed and deducted:
            try:
                pct = float(deducted) / float(claimed) * 100
                if pct > DOCTOR_REVIEW_PCT:
                    return "verdict-review"
            except Exception:
                pass
        return "verdict-ok"
    if v == "FULLY_ACCEPTED":
        return "verdict-ok"
    if v in ("NEEDS_INFO_FROM_HOSPITAL", "NEEDS_INFO"):
        return "verdict-info"
    if v == "DOCTORS_REVIEW":
        return "verdict-review"
    return "verdict-info"

@app.template_filter("verdict_label")
def filter_verdict_label(verdict, claimed=None, deducted=None):
    if not verdict:
        return "—"
    v = str(verdict).upper()
    if v == "FULLY_ACCEPTED":
        return "Fully Accepted"
    if v == "ACCEPTED_WITH_DEDUCTION":
        if claimed and deducted:
            try:
                pct = float(deducted) / float(claimed) * 100
                if pct > DOCTOR_REVIEW_PCT:
                    return "Doctor's Review Required"
            except Exception:
                pass
        return "Accepted with Deduction"
    if v in ("NEEDS_INFO_FROM_HOSPITAL", "NEEDS_INFO"):
        return "Need More Information from Hospital"
    if v == "DOCTORS_REVIEW":
        return "Doctor's Review Required"
    # Fallback: humanize
    return verdict.replace("_", " ").title()

@app.context_processor
def inject_globals():
    return {
        "current_user": g.get("user"),
        "current_year": now_ist().year,
        "DOCTOR_REVIEW_PCT": DOCTOR_REVIEW_PCT,
    }

# ── deduction_pct helper available in templates ──────────────────────────────────
@app.context_processor
def inject_helpers():
    def deduction_pct(claimed, deducted):
        try:
            c = float(claimed or 0)
            d = float(deducted or 0)
            if c <= 0:
                return None
            return round(d / c * 100, 1)
        except Exception:
            return None
    return {"deduction_pct": deduction_pct}

# ── Auth helpers ─────────────────────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login", next=request.url))
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        if session["user"].get("role") != "admin":
            abort(403)
        return f(*args, **kwargs)
    return decorated

@app.before_request
def load_user():
    g.user = session.get("user")

def log_audit(username, action, target=None, result="success", details=None):
    try:
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO audit_logs (username, action, target, result, ip_address, details, timestamp) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    username, action, target, result,
                    request.remote_addr or "127.0.0.1",
                    json.dumps(details) if details else None,
                    datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
    except Exception as e:
        print(f"Audit log error: {e}")

def get_system_counts():
    active = sum(1 for j in ACTIVE_JOBS.values() if j.get("status") in ("queued", "running"))
    singles = sum(1 for j in ACTIVE_JOBS.values() if j.get("kind") == "single" and j.get("status") in ("queued", "running"))
    batches = sum(1 for j in ACTIVE_JOBS.values() if j.get("kind") == "batch" and j.get("status") in ("queued", "running"))
    return {"active_count": active, "single_count": singles, "batch_count": batches}

def check_license():
    return True

# ── Routes ───────────────────────────────────────────────────────────────────────

# -- Login / Logout
@app.route("/login", methods=["GET", "POST"])
def login():
    if "user" in session:
        return redirect(url_for("upload_single"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        try:
            with db_conn() as conn:
                row = conn.execute(
                    "SELECT username, role, password FROM users WHERE username=?", (username,)
                ).fetchone()
        except Exception:
            row = None
        if row and row["password"] == password:
            session["user"] = {"username": row["username"], "role": row["role"]}
            log_audit(username, "login", result="success")
            return redirect(url_for("upload_single"))
        else:
            error = "Invalid username or password."
            log_audit(username, "login", result="failure", details={"reason": "bad credentials"})
    return render_template("login.html", error=error)

@app.route("/logout")
def logout():
    user = session.get("user", {})
    session.clear()
    if user:
        log_audit(user.get("username", "unknown"), "logout")
    return redirect(url_for("login"))

# -- Root redirect
@app.route("/")
def index():
    if "user" in session:
        return redirect(url_for("upload_single"))
    return redirect(url_for("login"))

# -- Upload single ZIP
@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload_single():
    user = g.user
    per_page_opts = [10, 25, 50, 100]
    per_page = int(request.args.get("per_page", 10))
    if per_page not in per_page_opts:
        per_page = 10
    page = max(1, int(request.args.get("page", 1)))

    if request.method == "POST":

        zf = request.files.get("zipfile")
        if not zf or not zf.filename:
            flash("Please select a .zip file.", "error")
            return redirect(url_for("upload_single"))
        if not zf.filename.lower().endswith(".zip"):
            flash("Only .zip files are accepted.", "error")
            return redirect(url_for("upload_single"))

        raw = zf.read()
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
            flash(f"Invalid zip file: {e}", "error")
            return redirect(url_for("upload_single"))

        if not files_list:
            flash("No valid PDF/image files found in ZIP.", "error")
            return redirect(url_for("upload_single"))

        # Determine claim ID
        claim_id = None
        m = re.search(r"(\d{6})", zf.filename)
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

        job_id = f"JOB_{now_ist().strftime('%Y%m%d')}_{uuid.uuid4().hex[:6].upper()}"
        with _jobs_lock:
            ACTIVE_JOBS[job_id] = {
                "id": job_id,
                "kind": "single",
                "status": "running",
                "stage_label": "Extracting & validating",
                "submitted_by": user["username"],
                "claim_id": claim_id,
                "zip_filename": zf.filename,
                "started_at": now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
                "batch_progress": {},
                "batch_processed": 0,
                "batch_total": 1,
            }

        # Run in background thread
        def run_job():
            _run_single_in_thread(job_id, claim_id, files_list, user["username"])

        t = threading.Thread(target=run_job, daemon=True)
        t.start()
        log_audit(user["username"], "upload_single", target=claim_id, details={"zip": zf.filename, "job_id": job_id})
        flash(f"Claim {claim_id} submitted for validation. <a href=\"{url_for('running')}\">View progress →</a>", "ok")
        return redirect(url_for("upload_single"))

    # GET: load recent claims
    try:
        with db_conn() as conn:
            total_q = "SELECT COUNT(*) FROM claims"
            if user["role"] != "admin":
                total_q += f" WHERE submitted_by='{user['username']}'"
            total_rows = conn.execute(total_q).fetchone()[0]

            offset = (page - 1) * per_page
            q = "SELECT * FROM claims"
            if user["role"] != "admin":
                q += f" WHERE submitted_by='{user['username']}'"
            q += " ORDER BY submitted_at DESC LIMIT ? OFFSET ?"
            rows = conn.execute(q, (per_page, offset)).fetchall()
            rows = [dict(r) for r in rows]
            n_pages = max(1, (total_rows + per_page - 1) // per_page)
    except Exception as e:
        print(f"DB error in upload_single: {e}")
        rows = []
        total_rows = 0
        n_pages = 1

    return render_template(
        "upload.html",
        system=get_system_counts(),
        recent_rows=rows,
        total_rows=total_rows,
        page=page,
        per_page=per_page,
        per_page_opts=per_page_opts,
        n_pages=n_pages,
    )

# -- Batch upload (multiple ZIPs)
@app.route("/batch", methods=["GET", "POST"])
@login_required
def batch():
    user = g.user
    if request.method == "POST":


        sys_counts = get_system_counts()
        if sys_counts["active_count"] > 0:
            flash("System is busy. Batch submissions require an empty system.", "error")
            return redirect(url_for("batch"))

        zips = request.files.getlist("zipfiles")
        if not zips:
            flash("Please select at least one .zip file.", "error")
            return redirect(url_for("batch"))
        if len(zips) > 100:
            flash("Maximum 100 zip files per batch.", "error")
            return redirect(url_for("batch"))

        # Read all files
        grouped = {}
        for upload in zips:
            if not upload.filename.lower().endswith(".zip"):
                continue
            raw = upload.read()
            m = re.search(r"(\d{6})", upload.filename)
            cid = m.group(1) if m else f"CLAIM-{uuid.uuid4().hex[:6].upper()}"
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
            except Exception:
                continue
            if files_list:
                grouped[cid] = files_list

        if not grouped:
            flash("No valid claim ZIPs found.", "error")
            return redirect(url_for("batch"))

        # Get next sequential batch number
        batch_seq = _next_batch_seq()
        job_id = f"BATCH_{batch_seq:04d}_{uuid.uuid4().hex[:4].upper()}"

        with _jobs_lock:
            ACTIVE_JOBS[job_id] = {
                "id": job_id,
                "kind": "batch",
                "status": "running",
                "stage_label": "Starting",
                "submitted_by": user["username"],
                "claim_id": None,
                "zip_filename": f"{len(grouped)} ZIPs",
                "started_at": now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
                "batch_progress": {cid: "queued" for cid in grouped},
                "batch_processed": 0,
                "batch_total": len(grouped),
                "batch_seq": batch_seq,
            }

        def run_batch():
            _run_batch_in_thread(job_id, grouped, user["username"], batch_seq)

        t = threading.Thread(target=run_batch, daemon=True)
        t.start()
        log_audit(user["username"], "upload_batch", target=f"{len(grouped)} claims", details={"job_id": job_id})
        flash(f"Batch #{batch_seq} submitted ({len(grouped)} claims). <a href=\"{url_for('running')}\">View progress →</a>", "ok")
        return redirect(url_for("batch"))

    # GET: load completed batches
    batches = _load_completed_batches()
    return render_template("batch.html", system=get_system_counts(), batches=batches)

# -- Running jobs (live polling)
@app.route("/running")
@login_required
def running():
    return render_template("running.html")

# -- History
@app.route("/history")
@login_required
def history():
    user = g.user
    filters = {
        "claim_id": request.args.get("claim_id", ""),
        "hospital": request.args.get("hospital", ""),
        "verdict": request.args.get("verdict", ""),
        "since": request.args.get("since", ""),
        "until": request.args.get("until", ""),
        "ded_pct": request.args.get("ded_pct", ""),
    }
    rows = _query_history(user, filters, limit=500)
    return render_template("history.html", rows=rows, filters=filters)

@app.route("/history/delete", methods=["POST"])
@admin_required
def admin_delete_verdicts():
    vids = request.form.getlist("vid")
    if not vids:
        flash("No claims selected.", "error")
        return redirect(url_for("history"))
    deleted = 0
    archive_dir = BASE_DIR / "data" / "output" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    with db_conn() as conn:
        for vid in vids:
            row = conn.execute("SELECT * FROM claims WHERE verification_id=?", (vid,)).fetchone()
            if row:
                archive_file = archive_dir / f"{vid}.json"
                with open(archive_file, "w", encoding="utf-8") as f:
                    json.dump(dict(row), f, indent=2, default=str)
                conn.execute("DELETE FROM claims WHERE verification_id=?", (vid,))
                deleted += 1
    log_audit(g.user["username"], "delete_verdicts", target=f"{deleted} claims", details={"verification_ids": vids})
    flash(f"Deleted {deleted} claim(s).", "ok")
    return redirect(url_for("history"))

# -- Verdict detail
@app.route("/verdicts/<vid>")
@login_required
def verdict_view(vid):
    try:
        with db_conn() as conn:
            row = conn.execute("SELECT * FROM claims WHERE verification_id=?", (vid,)).fetchone()
    except Exception:
        row = None
    if not row:
        abort(404)
    ver = dict(row)
    # Parse stored verdict JSON if available
    verdict_data = {}
    if ver.get("rule_analysis"):
        try:
            verdict_data = json.loads(ver["rule_analysis"]) if isinstance(ver["rule_analysis"], str) else (ver["rule_analysis"] or {})
        except Exception:
            verdict_data = {}

    # Build verdict structure matching reference template expectations
    verdict = _build_verdict_dict(ver, verdict_data)
    return render_template("verdict.html", verdict=verdict, ver=_build_ver_dict(ver))

@app.route("/verdicts/<vid>/csv")
@login_required
def verdict_csv(vid):
    try:
        with db_conn() as conn:
            row = conn.execute("SELECT * FROM claims WHERE verification_id=?", (vid,)).fetchone()
    except Exception:
        row = None
    if not row:
        abort(404)
    ver = dict(row)
    output = io.StringIO()
    w = csv.writer(output)
    
    # 1. Verification Summary Section
    w.writerow(["=== VERIFICATION SUMMARY ==="])
    w.writerow(["Field", "Value"])
    w.writerow(["Verification ID", ver.get("verification_id", "N/A")])
    w.writerow(["Claim ID", ver.get("claim_number", "N/A")])
    w.writerow(["Patient Name", ver.get("patient_name", "Unknown")])
    w.writerow(["Hospital Name", ver.get("hospital_name", "Unknown")])
    w.writerow(["Admission Date", ver.get("admission_date", "Unknown")])
    w.writerow(["Discharge Date", ver.get("discharge_date", "Unknown")])
    w.writerow(["Ward", ver.get("ward", "General")])
    w.writerow(["Primary Diagnosis", ver.get("primary_diagnosis", "Unknown")])
    w.writerow(["Verdict", ver.get("verdict", "N/A")])
    w.writerow(["Claimed Amount (Rs)", ver.get("claimed_amount", 0.0)])
    w.writerow(["Approved Amount (Rs)", ver.get("approved_amount", 0.0)])
    w.writerow(["Deducted Amount (Rs)", ver.get("deducted_amount", 0.0)])
    w.writerow(["Extraction Method", ver.get("extraction_method", "N/A")])
    
    # 2. Action Items & Needs Info Reasons Section
    recs = ver.get("recommendations") or []
    if isinstance(recs, str):
        try: recs = json.loads(recs)
        except Exception: recs = [recs]
    flags = ver.get("flags") or []
    if isinstance(flags, str):
        try: flags = json.loads(flags)
        except Exception: flags = [flags]
    
    all_reasons = (recs if isinstance(recs, list) else []) + (flags if isinstance(flags, list) else [])
    if all_reasons:
        w.writerow([])
        w.writerow(["=== ACTION REQUIRED / REASONS ==="])
        w.writerow(["No.", "Reason / Required Action"])
        for idx, r_msg in enumerate(all_reasons, 1):
            w.writerow([idx, r_msg])

    # 3. Rule Analysis Results Section
    try:
        rule_analysis = json.loads(ver.get("rule_analysis") or "{}") if isinstance(ver.get("rule_analysis"), str) else (ver.get("rule_analysis") or {})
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
    except Exception:
        pass

    # 4. Itemized Line Items & Deductions Section
    try:
        items = json.loads(ver.get("line_items") or "[]") if isinstance(ver.get("line_items"), str) else (ver.get("line_items") or [])
        if items and isinstance(items, list):
            w.writerow([])
            w.writerow(["=== ITEMIZED LINE AUDIT ==="])
            w.writerow(["Line Description", "Claimed (Rs)", "Approved (Rs)", "Deducted (Rs)", "Rule Code", "Deduction Reason / Audit Note"])
            for li in items:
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
    except Exception:
        pass

    csv_bytes = output.getvalue().encode("utf-8-sig")
    log_audit(g.user["username"], "download_csv", target=ver.get("claim_number"))
    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{vid}.csv"'},
    )

@app.route("/verdicts/<vid>/xlsx")
@login_required
def verdict_xlsx(vid):
    """Download single claim Excel."""
    try:
        with db_conn() as conn:
            row = conn.execute("SELECT * FROM claims WHERE verification_id=?", (vid,)).fetchone()
    except Exception:
        row = None
    if not row:
        abort(404)
    # Try to use exports dir
    xlsx_path = EXPORTS_DIR / f"CLAIM_{vid}.xlsx"
    if not xlsx_path.exists():
        abort(404)
    log_audit(g.user["username"], "download_xlsx", target=vid)
    return send_file(str(xlsx_path), as_attachment=True, download_name=f"{vid}.xlsx")

# -- Rules & Rates
@app.route("/rules", methods=["GET"])
@login_required
def rules():
    tab = request.args.get("tab", "esic")
    user = g.user
    is_admin = user["role"] == "admin"

    from rules_engine import load_dynamic_esic_rules, DISPOSABLE_PATTERNS, IV_FLUID_ALLOWLIST, ANTIBIOTIC_PATTERNS
    rules_data = load_dynamic_esic_rules()

    # Convert to reference format
    ref_rules = {
        "stay": {
            "max_days_without_extension": rules_data["hospital_stay"]["max_days_without_extension"],
            "round_up_partial_day_after_hours": rules_data["hospital_stay"].get("round_up_after_hours", 6),
        },
        "bed_charges": {
            "flat_cap_per_day_inr": rules_data["hospital_stay"]["bed_cap_general_per_day"],
            "icu_cap_per_day_inr": rules_data["hospital_stay"].get("icu_bed_cap_no_gst", 4590),
        },
        "doctor_visits": {
            "general_consultation": {
                "rate_per_visit_inr": rules_data["doctor_visit"]["general_consultation_rate"],
                "max_visits_per_day": rules_data["doctor_visit"]["general_max_visits_per_day"],
            },
            "specialist_consultation": {
                "rate_per_visit_inr": rules_data["doctor_visit"]["specialist_rate"],
                "max_visits_total": rules_data["doctor_visit"]["specialist_max_visits_stay"],
            },
        },
        "pharmacy": {
            "antibiotic_wrapper_threshold_inr": rules_data["pharmacy"]["antibiotic_wrapper_threshold"],
            "antibiotic_wrapper_effective_from": rules_data["pharmacy"].get("antibiotic_wrapper_effective_from", "2024-01-01"),
            "disposable_unit_price_keep_above_inr": rules_data["pharmacy"].get("high_value_device_threshold", 2500),
            "blanket_deduction_pct": rules_data["pharmacy"]["blanket_pharmacy_deduction_pct"],
            "nppa_gst_pct": rules_data["pharmacy"].get("nppa_gst_on_ceiling_pct", 12),
        },
        "cghs": {
            "new_rates_effective_from": "2025-01-01",
            "old_sqlite": "cghs_old.sqlite",
            "new_sqlite": "cghs_new.sqlite",
        },
    }

    # Load disposables
    dispos_path = find_config("disposables.json")
    try:
        with open(dispos_path, encoding="utf-8") as f:
            dispos = json.load(f)
    except Exception:
        dispos = {"patterns": DISPOSABLE_PATTERNS, "allowed_iv_fluids": IV_FLUID_ALLOWLIST}

    # Load antibiotics
    antibs_path = find_config("antibiotics.json")
    try:
        with open(antibs_path, encoding="utf-8") as f:
            antibs = json.load(f)
    except Exception:
        antibs = {"patterns": {"from_nppa_list": [], "common_brand_and_iv_antibiotics": ANTIBIOTIC_PATTERNS}}

    # Load hospitals
    hospitals = _load_hospitals()

    # Load service charges
    svc_items = _get_service_charges(rules_data)
    services = {"items": svc_items}

    # Load imaging config
    imaging_path = find_config("cghs_imaging.json")
    try:
        with open(imaging_path, encoding="utf-8") as f:
            imaging = json.load(f)
        imaging["_source"] = "cghs_imaging.json"
    except Exception:
        imaging = {"items": [], "_source": "cghs_imaging.json"}

    # CGHS table data for cghs_old / cghs_new tabs
    cghs = None
    if tab in ("cghs_old", "cghs_new"):
        cghs = _query_cghs_tab(tab, request.args)

    # NPPA versions
    nppa_versions = _load_nppa_versions()

    # API key status
    apikey = _get_apikey_status()

    return render_template(
        "rules.html",
        tab=tab,
        is_admin=is_admin,
        rules=ref_rules,
        dispos=dispos,
        antibs=antibs,
        hospitals=hospitals,
        services=services,
        imaging=imaging,
        cghs=cghs,
        nppa_versions=nppa_versions,
        apikey=apikey,
    )

# -- Rules save endpoints
@app.route("/rules/esic/save", methods=["POST"])
@admin_required
def rules_esic_save():
    esic_path = find_config("esic_rules.json")
    try:
        with open(esic_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    data.setdefault("stay", {})
    data.setdefault("bed_charges", {})
    data.setdefault("doctor_visits", {"general_consultation": {}, "specialist_consultation": {}})
    data.setdefault("pharmacy", {})
    # Map form fields
    _set_int(data["stay"], "max_days_without_extension", request.form.get("max_days_without_extension"))
    _set_int(data["stay"], "round_up_partial_day_after_hours", request.form.get("round_up_partial_day_after_hours"))
    _set_int(data["bed_charges"], "flat_cap_per_day_inr", request.form.get("bed_cap"))
    _set_int(data["bed_charges"], "icu_cap_per_day_inr", request.form.get("icu_cap"))
    _set_int(data["doctor_visits"]["general_consultation"], "rate_per_visit_inr", request.form.get("gp_rate"))
    _set_int(data["doctor_visits"]["general_consultation"], "max_visits_per_day", request.form.get("gp_max"))
    _set_int(data["doctor_visits"]["specialist_consultation"], "rate_per_visit_inr", request.form.get("sp_rate"))
    _set_int(data["doctor_visits"]["specialist_consultation"], "max_visits_total", request.form.get("sp_total"))
    _set_int(data["pharmacy"], "antibiotic_wrapper_threshold_inr", request.form.get("abx_threshold"))
    _set_str(data["pharmacy"], "antibiotic_wrapper_effective_from", request.form.get("abx_effective_from"))
    _set_int(data["pharmacy"], "disposable_unit_price_keep_above_inr", request.form.get("disposable_keep_above"))
    _set_int(data["pharmacy"], "blanket_deduction_pct", request.form.get("blanket_pct"))
    _set_int(data["pharmacy"], "nppa_gst_pct", request.form.get("gst_pct"))
    with open(esic_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    log_audit(g.user["username"], "edit_rules", target="esic_rules")
    flash("ESIC rules saved.", "ok")
    return redirect(url_for("rules", tab="esic"))

@app.route("/rules/disposables/save", methods=["POST"])
@admin_required
def rules_disposables_save():
    patterns = [p.strip() for p in request.form.get("patterns", "").splitlines() if p.strip()]
    iv_list = [p.strip() for p in request.form.get("iv_allowlist", "").splitlines() if p.strip()]
    disp_path = find_config("disposables.json")
    with open(disp_path, "w", encoding="utf-8") as f:
        json.dump({"patterns": patterns, "allowed_iv_fluids": iv_list}, f, indent=2)
    log_audit(g.user["username"], "edit_rules", target="disposables")
    flash("Disposables saved.", "ok")
    return redirect(url_for("rules", tab="esic"))

@app.route("/rules/antibiotics/save", methods=["POST"])
@admin_required
def rules_antibiotics_save():
    nppa = [p.strip() for p in request.form.get("nppa_patterns", "").splitlines() if p.strip()]
    other = [p.strip() for p in request.form.get("other_patterns", "").splitlines() if p.strip()]
    antibs_path = find_config("antibiotics.json")
    with open(antibs_path, "w", encoding="utf-8") as f:
        json.dump({"patterns": {"from_nppa_list": nppa, "common_brand_and_iv_antibiotics": other}}, f, indent=2)
    log_audit(g.user["username"], "edit_rules", target="antibiotics")
    flash("Antibiotic patterns saved.", "ok")
    return redirect(url_for("rules", tab="esic"))

@app.route("/rules/hospitals/save", methods=["POST"])
@admin_required
def rules_hospitals_save():
    row_count = int(request.form.get("row_count", 0))
    hospitals = []
    for i in range(row_count):
        primary = request.form.get(f"primary_{i}", "").strip()
        nabh_val = request.form.get(f"nabh_{i}", "false")
        aliases_raw = request.form.get(f"aliases_{i}", "")
        remove = request.form.get(f"remove_{i}")
        if remove or not primary:
            continue
        aliases = [a.strip() for a in aliases_raw.splitlines() if a.strip()]
        hospitals.append({"primary": primary, "nabh": nabh_val == "true", "aliases": aliases})
    # New row
    new_primary = request.form.get("new_primary", "").strip()
    if new_primary:
        new_nabh = request.form.get("new_nabh", "false") == "true"
        new_aliases = [a.strip() for a in request.form.get("new_aliases", "").splitlines() if a.strip()]
        hospitals.append({"primary": new_primary, "nabh": new_nabh, "aliases": new_aliases})
    # Save to DB
    with db_conn() as conn:
        conn.execute("DELETE FROM hospitals")
        for h in hospitals:
            conn.execute(
                "INSERT INTO hospitals (primary_name, nabh, aliases) VALUES (?, ?, ?)",
                (h["primary"], "Yes (NABH)" if h["nabh"] else "No (Non-NABH)", "\n".join(h.get("aliases", [])))
            )
    log_audit(g.user["username"], "edit_hospitals_list", target=f"{len(hospitals)} hospitals")
    flash(f"Hospital list saved ({len(hospitals)} hospitals).", "ok")
    return redirect(url_for("rules", tab="hospitals"))

# -- Admin: NPPA upload
@app.route("/admin/nppa/upload", methods=["POST"])
@admin_required
def nppa_upload():
    flash("NPPA upload requires the full extraction pipeline. Feature coming soon.", "message")
    return redirect(url_for("rules", tab="npa"))

@app.route("/admin/nppa/<int:version_id>/revert", methods=["POST"])
@admin_required
def nppa_revert(version_id):
    flash("Revert not implemented in this version.", "message")
    return redirect(url_for("rules", tab="npa"))

# -- Admin: Users
@app.route("/admin/users")
@admin_required
def admin_users():
    with db_conn() as conn:
        users = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY username").fetchall()]
    return render_template("admin_users.html", users=users)

@app.route("/admin/change-password", methods=["POST"])
@admin_required
def admin_change_password():
    username = request.form.get("username", "").strip()
    new_pw = request.form.get("new_password", "").strip()
    if len(new_pw) < 6:
        flash("Password must be at least 6 characters.", "error")
        return redirect(url_for("admin_users"))
    with db_conn() as conn:
        conn.execute("UPDATE users SET password=? WHERE username=?", (new_pw, username))
    log_audit(g.user["username"], "change_password", target=username)
    flash(f"Password updated for {username}.", "ok")
    return redirect(url_for("admin_users"))

# -- Admin: Audit log
@app.route("/admin/audit")
@admin_required
def admin_audit():
    filters = {
        "username": request.args.get("username", ""),
        "action": request.args.get("action", ""),
        "since": request.args.get("since", ""),
        "until": request.args.get("until", ""),
    }
    with db_conn() as conn:
        # Get distinct usernames for filter dropdown
        usernames = [r[0] for r in conn.execute("SELECT DISTINCT username FROM audit_logs ORDER BY username").fetchall()]
        actions = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit_logs ORDER BY action").fetchall()]

        q = "SELECT * FROM audit_logs WHERE 1=1"
        params = []
        if filters["username"] and filters["username"] != "- any -":
            q += " AND username=?"
            params.append(filters["username"])
        if filters["action"] and filters["action"] != "- any -":
            q += " AND action=?"
            params.append(filters["action"])
        if filters["since"]:
            q += " AND timestamp >= ?"
            params.append(filters["since"])
        if filters["until"]:
            q += " AND timestamp < ?"
            params.append(filters["until"] + "T23:59:59")
        q += " ORDER BY timestamp DESC LIMIT 500"
        logs = [dict(r) for r in conn.execute(q, params).fetchall()]

    return render_template("audit.html", logs=logs, filters=filters, usernames=usernames, actions=actions)




# -- Admin: API key management
@app.route("/admin/apikey/verify", methods=["POST"])
@admin_required
def admin_apikey_verify():
    pw = request.form.get("password", "")
    with db_conn() as conn:
        row = conn.execute("SELECT password FROM users WHERE username=?", (g.user["username"],)).fetchone()
    if row and row["password"] == pw:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Incorrect password"})

@app.route("/admin/apikey/save", methods=["POST"])
@admin_required
def admin_apikey_save():
    pw = request.form.get("password", "")
    api_key = request.form.get("api_key", "").strip()
    with db_conn() as conn:
        row = conn.execute("SELECT password FROM users WHERE username=?", (g.user["username"],)).fetchone()
    if not (row and row["password"] == pw):
        return jsonify({"ok": False, "error": "Incorrect password"})
    if not api_key:
        return jsonify({"ok": False, "error": "API key cannot be empty"})
    # Save to .env
    env_path = BASE_DIR / ".env"
    try:
        lines = []
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8").splitlines()
        new_lines = [l for l in lines if not l.startswith("GEMINI_API_KEY=")]
        new_lines.append(f"GEMINI_API_KEY={api_key}")
        env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        log_audit(g.user["username"], "update_api_key")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

# ── API Endpoints (called via JavaScript/fetch) ──────────────────────────────────

@app.route("/api/jobs/active")
@login_required
def api_jobs_active():
    jobs_list = list(ACTIVE_JOBS.values())
    return jsonify({"server_time": now_ist().strftime("%Y-%m-%d %H:%M:%S IST"), "jobs": jobs_list})

@app.route("/jobs/<job_id>/cancel", methods=["POST"])
@login_required
def cancel_job(job_id):
    if job_id not in ACTIVE_JOBS:
        abort(404)
    with _jobs_lock:
        ACTIVE_JOBS[job_id]["status"] = "cancel_requested"
    log_audit(g.user["username"], "cancel_job", target=job_id)
    return jsonify({"ok": True})

@app.route("/api/batches/<int:seq>/claims")
@login_required
def api_batch_claims(seq):
    batch_id_pattern = f"BATCH_{seq:04d}_%"
    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM claims WHERE batch_id LIKE ? ORDER BY submitted_at",
                (batch_id_pattern,)
            ).fetchall()
        claims = []
        for r in rows:
            d = dict(r)
            claims.append({
                "verification_id": d.get("verification_id"),
                "claim_id": d.get("claim_number"),
                "hospital_name": d.get("hospital_name"),
                "submitted_at": _fmt_ist_str(d.get("submitted_at")),
                "verdict": d.get("verdict"),
                "claimed": float(d.get("claimed_amount") or 0),
                "approved": float(d.get("approved_amount") or 0),
                "deducted": float(d.get("deducted_amount") or 0),
            })
        return jsonify({"claims": claims})
    except Exception as e:
        return jsonify({"claims": [], "error": str(e)})

@app.route("/api/batches/<int:seq>/xlsx")
@login_required
def batch_xlsx(seq):
    # Try finding the exact batch_id filename from the database first
    try:
        with db_conn() as conn:
            row = conn.execute("SELECT batch_id FROM batches WHERE batch_seq=?", (seq,)).fetchone()
        if row:
            batch_id = row["batch_id"]
            exact_file = EXPORTS_DIR / f"{batch_id}.xlsx"
            if exact_file.exists():
                log_audit(g.user["username"], "download_batch_xlsx", target=f"Batch #{seq}")
                return send_file(str(exact_file), as_attachment=True, download_name=f"ESIC_Batch_{seq}.xlsx")
    except Exception as e:
        print(f"Error resolving batch_id in batch_xlsx: {e}")

    # Fallback to matching sequential glob pattern
    for f in EXPORTS_DIR.glob(f"BATCH_{seq:04d}_*.xlsx"):
        log_audit(g.user["username"], "download_batch_xlsx", target=f"Batch #{seq}")
        return send_file(str(f), as_attachment=True, download_name=f"ESIC_Batch_{seq}.xlsx")
    abort(404)

@app.route("/api/nppa/items")
@login_required
def api_nppa_items():
    q = request.args.get("q", "").strip()
    page = max(1, int(request.args.get("page", 1)))
    per_page = 50
    offset = (page - 1) * per_page
    nppa_db = find_config("nppa_2025_06_03.sqlite")
    try:
        conn = sqlite3.connect(nppa_db)
        conn.row_factory = sqlite3.Row
        base = "FROM nppa_items"
        params = []
        where = ""
        if q:
            where = " WHERE medicine_name LIKE ?"
            params.append(f"%{q}%")
        total = conn.execute(f"SELECT COUNT(*) {base}{where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT sl_no, medicine_name, strength_raw, unit_packaging, ceiling_price_inr, source_page {base}{where} LIMIT ? OFFSET ?",
            params + [per_page, offset]
        ).fetchall()
        items = [dict(r) for r in rows]
        conn.close()
        return jsonify({"items": items, "total": total, "page": page, "per_page": per_page, "list_label": "NPPA 2025-06-03"})
    except Exception as e:
        return jsonify({"items": [], "total": 0, "page": 1, "per_page": per_page, "list_label": "error", "error": str(e)})

# ── Admin Destroy endpoint ───────────────────────────────────────────────────────
@app.route("/admin/destroy", methods=["POST"])
@admin_required
def admin_destroy():
    """Wipe all data: database, exports, uploads. For admin-initiated clean destruction."""
    confirm = request.form.get("confirm_destroy", "")
    if confirm != "DESTROY":
        flash("Destruction not confirmed. Type DESTROY to confirm.", "error")
        return redirect(url_for("admin_users"))
    try:
        from admin_destroy import wipe_all_data
        wipe_all_data()
        session.clear()
        return render_template("placeholder.html", message="System has been wiped. All data deleted.")
    except Exception as e:
        flash(f"Destroy failed: {e}", "error")
        return redirect(url_for("admin_users"))

# ── Helper functions ─────────────────────────────────────────────────────────────

def _next_batch_seq() -> int:
    with _batch_seq_lock:
        with db_conn() as conn:
            row = conn.execute("SELECT MAX(batch_seq) FROM batches").fetchone()
            current = row[0] if (row and row[0] is not None) else 0
            seq = current + 1
            return seq

def _load_completed_batches():
    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM batches WHERE status='completed' AND batch_seq IS NOT NULL ORDER BY started_at DESC LIMIT 100"
            ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            started = d.get("started_at")
            finished = d.get("completed_at")
            duration = None
            try:
                if started and finished:
                    s_dt = datetime.datetime.fromisoformat(str(started).replace("Z", "+00:00")) if "T" in str(started) else datetime.datetime.strptime(str(started), "%Y-%m-%d %H:%M:%S")
                    f_dt = datetime.datetime.fromisoformat(str(finished).replace("Z", "+00:00")) if "T" in str(finished) else datetime.datetime.strptime(str(finished), "%Y-%m-%d %H:%M:%S")
                    duration = (f_dt - s_dt).total_seconds()
            except Exception:
                pass
            result.append({
                "batch_seq": d.get("batch_seq", 0),
                "batch_id": d.get("batch_id"),
                "started_at": started,
                "finished_at": finished,
                "duration_seconds": duration,
                "claims_completed": d.get("processed_claims", 0),
                "batch_total": d.get("total_files", 0),
                "submitted_by": d.get("submitted_by", "—"),
            })
        return result
    except Exception as e:
        print(f"Error loading batches: {e}")
        return []

def _load_hospitals():
    try:
        with db_conn() as conn:
            rows = conn.execute("SELECT primary_name, nabh, aliases FROM hospitals ORDER BY primary_name").fetchall()
        authorized = []
        for r in rows:
            aliases = [a.strip() for a in (r["aliases"] or "").splitlines() if a.strip()]
            nabh_bool = "yes" in (r["nabh"] or "").lower() or r["nabh"] == "True"
            authorized.append({"primary": r["primary_name"], "nabh": nabh_bool, "aliases": aliases})
        return {"authorized": authorized}
    except Exception:
        return {"authorized": []}

def _get_service_charges(rules_data):
    svc = rules_data.get("service_charges", {})
    labels = {
        "ROOM_CHARGES_GENERAL_WARD": ("SC001", "Room Charges (General Ward)", "per day"),
        "ROOM_CHARGES_SEMI_PRIVATE": ("SC002", "Room Charges (Semi-Private)", "per day"),
        "ROOM_CHARGES_PRIVATE": ("SC003", "Room Charges (Private)", "per day"),
        "NURSING_CHARGES": ("SC004", "Nursing Charges", "per day"),
        "DIETITIAN_CHARGES": ("SC005", "Dietitian Charges", "per day"),
        "PHYSIOTHERAPY_SESSION": ("SC006", "Physiotherapy", "per session"),
        "OPD_CONSULTATION": ("SC007", "OPD Consultation", "per visit"),
        "SPECIALIST_CONSULTATION": ("SC008", "Specialist Consultation", "per visit"),
        "EMERGENCY_CONSULTATION": ("SC009", "Emergency Consultation", "per visit"),
    }
    items = []
    for code, rate in svc.items():
        meta = labels.get(code, (code, code, ""))
        items.append({"code": meta[0], "full_name": meta[1], "unit": meta[2], "max_rate_inr": rate})
    return items

def _query_history(user, filters, limit=500):
    try:
        with db_conn() as conn:
            q = "SELECT * FROM claims WHERE 1=1"
            params = []
            if user["role"] != "admin":
                q += " AND submitted_by=?"
                params.append(user["username"])
            if filters.get("claim_id"):
                q += " AND claim_number LIKE ?"
                params.append(f"%{filters['claim_id']}%")
            if filters.get("hospital"):
                q += " AND hospital_name LIKE ?"
                params.append(f"%{filters['hospital']}%")
            if filters.get("verdict"):
                q += " AND verdict=?"
                params.append(filters["verdict"])
            if filters.get("since"):
                q += " AND submitted_at >= ?"
                params.append(filters["since"])
            if filters.get("until"):
                q += " AND submitted_at <= ?"
                params.append(filters["until"] + "T23:59:59")
            q += " ORDER BY submitted_at DESC LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in conn.execute(q, params).fetchall()]

        result = []
        for r in rows:
            claimed = float(r.get("claimed_amount") or 0)
            deducted = float(r.get("deducted_amount") or 0)
            ded_pct = None
            if claimed > 0:
                ded_pct = round(deducted / claimed * 100, 1)
            # Filter by deduction %
            if filters.get("ded_pct") == "lt20" and (ded_pct is None or ded_pct >= 20):
                continue
            if filters.get("ded_pct") == "gt20" and (ded_pct is None or ded_pct <= 20):
                continue
            result.append({
                "verification_id": r.get("verification_id"),
                "claim_id": r.get("claim_number"),
                "hospital_name": r.get("hospital_name"),
                "verdict": r.get("verdict"),
                "submitted_at": r.get("submitted_at"),
                "submitted_by": r.get("submitted_by", "—"),
                "total_claimed": claimed,
                "total_approved": float(r.get("approved_amount") or 0),
                "total_deducted": deducted,
                "duration_seconds": r.get("time_taken_s"),
            })
        return result
    except Exception as e:
        print(f"History query error: {e}")
        return []

def _build_ver_dict(ver):
    return {
        "verification_id": ver.get("verification_id"),
        "claim_id": ver.get("claim_number"),
        "submitted_by": ver.get("submitted_by", "admin"),
        "submitted_at": ver.get("submitted_at"),
        "time_taken_s": ver.get("time_taken_s"),
        "extraction_method": ver.get("extraction_method", ""),
        "extraction_errors": ver.get("extraction_errors", ""),
    }

def _build_verdict_dict(ver, verdict_data):
    claimed = float(ver.get("claimed_amount") or 0)
    approved = float(ver.get("approved_amount") or 0)
    deducted = float(ver.get("deducted_amount") or 0)

    # Parse line_items and rule_analysis
    try:
        line_items = json.loads(ver["line_items"]) if isinstance(ver.get("line_items"), str) else (ver.get("line_items") or [])
    except Exception:
        line_items = []
    try:
        rule_analysis = json.loads(ver["rule_analysis"]) if isinstance(ver.get("rule_analysis"), str) else (ver.get("rule_analysis") or {})
    except Exception:
        rule_analysis = {}
    try:
        docs_raw = json.loads(ver["documents_filenames"]) if isinstance(ver.get("documents_filenames"), str) else (ver.get("documents_filenames") or {})
    except Exception:
        docs_raw = {}

    # Build deductions list
    deductions = []
    for li in line_items:
        if isinstance(li, dict):
            li_claimed = float(li.get("claimed", 0))
            li_approved = float(li.get("approved", 0))
            li_deducted = li_claimed - li_approved
            if li_deducted > 0.01:
                deductions.append({
                    "rule": li.get("rule", "R3"),
                    "description": li.get("description", ""),
                    "amount_claimed": li_claimed,
                    "amount_approved": li_approved,
                    "reason": li.get("reason", ""),
                    "source_pdf": li.get("source_pdf", ""),
                    "source_page": li.get("source_page"),
                })

    # Build rule_results list
    rule_results = []
    for key, rd in rule_analysis.items():
        if isinstance(rd, dict):
            st = rd.get("status", "SKIP").lower()
            rule_results.append({
                "rule": key.replace("_", " "),
                "status": st,
                "detail": rd.get("details") or rd.get("message") or "",
            })

    # Pharmacy summary
    pharmacy_bill_items = [
        li for li in line_items
        if isinstance(li, dict) and li.get("description")
        and not str(li.get("description")).startswith("Blanket 10%")
        and not str(li.get("description")).startswith("Unexplained")
        and li.get("rule") != "R3.iv"
    ]
    pharmacy = {
        "lines_parsed": len(pharmacy_bill_items),
        "subtotal_claimed": claimed,
        "deductions_disposable": sum(
            float(li.get("claimed", 0)) - float(li.get("approved", 0))
            for li in line_items
            if isinstance(li, dict) and li.get("rule") in ("R3.i", "disposable", "DISPOSABLE")
        ),
        "deductions_wrapper_missing": sum(
            float(li.get("claimed", 0)) - float(li.get("approved", 0))
            for li in line_items
            if isinstance(li, dict) and li.get("rule") in ("R3.ii", "wrapper", "WRAPPER")
        ),
        "deductions_nppa_overcap": sum(
            float(li.get("claimed", 0)) - float(li.get("approved", 0))
            for li in line_items
            if isinstance(li, dict) and li.get("rule") in ("R3.iii", "nppa", "NPPA")
        ),
        "blanket_10pct_deduction": sum(
            float(li.get("deducted", 0) or (float(li.get("claimed", 0)) - float(li.get("approved", 0))))
            for li in line_items
            if isinstance(li, dict) and li.get("rule") in ("R3.iv", "blanket", "BLANKET")
        ),
        "subtotal_approved": approved,
        "nppa_meta": {},
    }

    # NABH classification from hospital data
    nabh_classif = None
    try:
        hosp_name = ver.get("hospital_name", "")
        with db_conn() as conn:
            row = conn.execute("SELECT nabh FROM hospitals WHERE primary_name LIKE ?", (f"%{hosp_name}%",)).fetchone()
        if row:
            nabh_bool = "yes" in (row["nabh"] or "").lower()
            nabh_classif = {
                "nabh": nabh_bool,
                "primary": hosp_name,
                "matched_via": "hospital_list",
            }
    except Exception:
        pass

    # Dates
    adm = ver.get("admission_date") or ""
    dis = ver.get("discharge_date") or ""
    stay_days = None
    billed_days = None
    try:
        if adm and dis and adm != "Unknown" and dis != "Unknown":
            adm_dt = datetime.datetime.strptime(adm, "%Y-%m-%d")
            dis_dt = datetime.datetime.strptime(dis, "%Y-%m-%d")
            stay_days = (dis_dt - adm_dt).days
            billed_days = stay_days + 1
    except Exception:
        pass

    # Documents present
    docs_present = {
        "discharge_summary": bool(docs_raw.get("Discharge Card") or docs_raw.get("Discharge Summary")),
        "referral_letter": bool(docs_raw.get("Emergency Referral Letter") or docs_raw.get("Referral Letter")),
        "extension_letter": bool(docs_raw.get("Extension Letter")),
        "extension_letter_has_stamp": False,
        "final_bill": bool(docs_raw.get("Final Bill")),
        "pharmacy_bill": bool(docs_raw.get("Pharmacy Bill")),
        "lab_bill": bool(docs_raw.get("Lab Bill")),
        "prescription": bool(docs_raw.get("Prescription")),
        "wrappers": docs_raw.get("Wrappers", []),
    }

    # Needs info reasons — pull from recommendations (action_items) and flags
    needs_info = []
    if ver.get("verdict") in ("NEEDS_INFO_FROM_HOSPITAL", "NEEDS_INFO", "DOCTORS_REVIEW"):
        # Try recommendations first (holds action_items from batch_processor)
        recommendations = []
        try:
            raw_recs = ver.get("recommendations") or []
            if isinstance(raw_recs, str):
                raw_recs = json.loads(raw_recs)
            recommendations = raw_recs if isinstance(raw_recs, list) else []
        except Exception:
            pass
        for rec in recommendations:
            if isinstance(rec, str):
                needs_info.append({"rule": "Action Required", "reason": rec})
        # Also check flags
        if not needs_info:
            for flag in (ver.get("flags") or []):
                if isinstance(flag, str):
                    needs_info.append({"rule": "Missing", "reason": flag})
        # If still empty, add a generic reason from rule_analysis
        if not needs_info:
            for key, rd in rule_analysis.items():
                if isinstance(rd, dict) and rd.get("status") in ("FAIL", "PENDING", "REVIEW"):
                    detail = rd.get("details") or rd.get("message") or ""
                    if detail:
                        needs_info.append({"rule": key.replace("_", " "), "reason": detail})

    notes = ver.get("summary", "") or ""
    ext_method = ver.get("extraction_method", "")
    ext_errors = ver.get("extraction_errors", "")
    if ext_errors:
        notes += f" Extraction issue: {ext_errors}."
    elif ext_method and ('fallback' in ext_method.lower() or 'regex' in ext_method.lower()):
        notes += " Regex fallback extraction used."

    return {
        "verdict": ver.get("verdict", ""),
        "dates": {
            "admission_iso": adm or None,
            "discharge_iso": dis or None,
            "stay_days_extension_rule": stay_days,
            "billed_calendar_days": billed_days,
            "icu_days": None,
            "general_ward_days": None,
        },
        "hospital": {
            "name": ver.get("hospital_name"),
            "source_pdf": None,
            "nabh_classification": nabh_classif,
        },
    # Build CGHS cap meta from rule_analysis for the verdict display
    cghs_meta = {}
    r4d_items = [li for li in line_items if isinstance(li, dict) and li.get("rule") == "R4.d"]
    if r4d_items:
        matched = sum(1 for li in r4d_items if li.get("deducted", 0) > 0 or "CGHS rate" in li.get("reason", ""))
        cghs_cut = sum(float(li.get("deducted", 0) or 0) for li in r4d_items)
        # Try to figure out which CGHS sheet was used from the rule_analysis
        cghs_sheet = "CGHS"
        r7 = rule_analysis.get("R7_ICU_Charges_Cap", {})
        cghs_meta = {
            "sheet_used": cghs_sheet,
            "route_reason": "based on admission date",
            "column_used": "nabh" if ver.get("is_nabh") else "non_nabh",
            "items_checked": len(r4d_items),
            "items_matched": matched,
            "total_deduction_inr": round(cghs_cut, 2),
        }

    return {
        "verdict": ver.get("verdict", ""),
        "dates": {
            "admission_iso": adm or None,
            "discharge_iso": dis or None,
            "stay_days_extension_rule": stay_days,
            "billed_calendar_days": billed_days,
            "icu_days": None,
            "general_ward_days": None,
        },
        "hospital": {
            "name": ver.get("hospital_name"),
            "source_pdf": None,
            "nabh_classification": nabh_classif,
        },
        "pharmacy": pharmacy,
        "final_bill": {"cghs_meta": cghs_meta},
        "totals": {"claimed": claimed, "approved": approved, "deducted": deducted},
        "documents_present": docs_present,
        "deductions": deductions,
        "rule_results": rule_results,
        "needs_info_reasons": needs_info,
        "extraction_notes": notes,
        "claim_id": ver.get("claim_number"),
    }

def _query_cghs_tab(tab, args):
    from rules_engine import CGHS_NEW_DB_PATH, CGHS_OLD_DB_PATH
    db_path = CGHS_NEW_DB_PATH if tab == "cghs_new" else CGHS_OLD_DB_PATH
    q_str = args.get("q", "").strip()
    page = max(1, int(args.get("page", 1)))
    per_page = 50
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        base = "FROM cghs_items"
        params = []
        where = ""
        if q_str:
            where = " WHERE procedure_name LIKE ? OR cghs_code LIKE ?"
            params = [f"%{q_str}%", f"%{q_str}%"]
        total = conn.execute(f"SELECT COUNT(*) {base}{where}", params).fetchone()[0]
        matched = total
        offset = (page - 1) * per_page
        rows = conn.execute(
            f"SELECT sl_no, cghs_code, procedure_name, rate_nabh_inr, rate_non_nabh_inr, rate_super_specialty_inr, speciality_classification, source_page {base}{where} ORDER BY id ASC LIMIT ? OFFSET ?",
            params + [per_page, offset]
        ).fetchall()
        items = [dict(r) for r in rows]
        conn.close()
        n_pages = max(1, (matched + per_page - 1) // per_page)
        return {"rows": items, "total": total, "matched": matched, "page": page, "n_pages": n_pages, "offset": offset, "q": q_str}
    except Exception as e:
        return {"rows": [], "total": 0, "matched": 0, "page": 1, "n_pages": 1, "offset": 0, "q": q_str, "error": str(e)}

def _load_nppa_versions():
    nppa_db = find_config("nppa_2025_06_03.sqlite")
    versions = []
    try:
        conn = sqlite3.connect(nppa_db)
        conn.row_factory = sqlite3.Row
        # Check if nppa_versions table exists
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        if "nppa_versions" in tables:
            rows = conn.execute("SELECT * FROM nppa_versions ORDER BY effective_from DESC").fetchall()
            versions = [dict(r) for r in rows]
        else:
            # Synthesize from the single NPPA database
            count = conn.execute("SELECT COUNT(*) FROM nppa_items").fetchone()[0]
            versions = [{
                "id": 1,
                "label": "NPPA 2025-06-03",
                "effective_from": "2025-06-03",
                "rows_extracted": count,
                "uploaded_by": "system",
                "uploaded_at": "2025-06-03",
                "is_active": True,
                "superseded_at": None,
            }]
        conn.close()
    except Exception as e:
        print(f"NPPA versions error: {e}")
    return versions

def _get_apikey_status():
    env_path = BASE_DIR / ".env"
    key = None
    try:
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("GEMINI_API_KEY="):
                    key = line.split("=", 1)[1].strip()
    except Exception:
        pass
    if key:
        return {"present": True, "last4": key[-4:], "updated_at": None, "updated_by": None, "error": None}
    return {"present": False, "last4": None, "updated_at": None, "updated_by": None, "error": None}

def _fmt_ist_str(dt_val):
    if not dt_val:
        return "—"
    try:
        if isinstance(dt_val, str):
            dt_val = dt_val.replace("Z", "+00:00")
            dt_val = datetime.datetime.fromisoformat(dt_val)
        dt_ist = to_ist(dt_val)
        return dt_ist.strftime("%d %b %Y, %H:%M IST")
    except Exception:
        return str(dt_val)

def _set_int(d, key, val):
    if val is not None:
        try:
            d[key] = int(val)
        except Exception:
            pass

def _set_str(d, key, val):
    if val is not None:
        d[key] = str(val)

# ── Background job workers ────────────────────────────────────────────────────────

def _run_single_in_thread(job_id: str, claim_id: str, files_list: list, username: str):
    """Run a single claim validation in a background thread."""
    import asyncio
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_async_run_single(job_id, claim_id, files_list, username))
    except Exception as e:
        print(f"Job {job_id} failed: {e}")
        import traceback; traceback.print_exc()
    finally:
        loop.close()

async def _async_run_single(job_id: str, claim_id: str, files_list: list, username: str):
    from batch_processor import process_claims_group, generate_excel_summary
    from database import AsyncSessionLocal
    try:
        n_files = len(files_list)
        ACTIVE_JOBS[job_id]["stage_label"] = f"Step 1/4: OCR & text extraction ({n_files} file{'s' if n_files > 1 else ''})"
        async with AsyncSessionLocal() as db:
            # Update stage before AI analysis starts
            ACTIVE_JOBS[job_id]["stage_label"] = "Step 2/4: AI analysis via Ollama (please wait ~1-5 min)"
            result = await process_claims_group(
                claim_id=claim_id,
                files_list=files_list,
                rule_set="ESIC Rules",
                hospital_name=None,
                priority="Normal",
                db=db,
                batch_id=None,
            )
            ACTIVE_JOBS[job_id]["stage_label"] = "Step 3/4: Saving result to database"
            # Set submitted_by
            try:
                from sqlalchemy import text as sqla_text
                await db.execute(sqla_text(f"UPDATE claims SET submitted_by=:u WHERE verification_id=:v"),
                                 {"u": username, "v": result.get("verification_id")})
            except Exception:
                pass
            await db.commit()
        # Generate xlsx
        ACTIVE_JOBS[job_id]["stage_label"] = "Step 4/4: Generating Excel report"
        xlsx_path = EXPORTS_DIR / f"CLAIM_{result.get('verification_id', claim_id)}.xlsx"
        generate_excel_summary([result], xlsx_path)
        ACTIVE_JOBS[job_id]["status"] = "completed"
        ACTIVE_JOBS[job_id]["stage_label"] = f"Done — Verdict: {result.get('verdict', 'See result')}"
        ACTIVE_JOBS[job_id]["verification_id"] = result.get("verification_id")
    except Exception as e:
        ACTIVE_JOBS[job_id]["status"] = "failed"
        ACTIVE_JOBS[job_id]["stage_label"] = f"Error: {e}"

def _run_batch_in_thread(job_id: str, grouped: dict, username: str, batch_seq: int):
    """Run batch processing in a background thread."""
    import asyncio
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_async_run_batch(job_id, grouped, username, batch_seq))
    except Exception as e:
        print(f"Batch job {job_id} failed: {e}")
        import traceback; traceback.print_exc()
    finally:
        loop.close()

async def _async_run_batch(job_id: str, grouped: dict, username: str, batch_seq: int):
    import asyncio as aio
    from batch_processor import process_claims_group, generate_excel_summary
    from database import AsyncSessionLocal
    results = []
    try:
        sem = aio.Semaphore(4)

        async def process_one(cid, flist):
            async with sem:
                if ACTIVE_JOBS.get(job_id, {}).get("status") == "cancel_requested":
                    return None
                ACTIVE_JOBS[job_id]["batch_progress"][cid] = "running"
                try:
                    async with AsyncSessionLocal() as db:
                        r = await process_claims_group(
                            claim_id=cid, files_list=flist,
                            rule_set="ESIC Rules", hospital_name=None,
                            priority="Normal", db=db, batch_id=job_id,
                        )
                        try:
                            from sqlalchemy import text as sqla_text
                            await db.execute(sqla_text("UPDATE claims SET submitted_by=:u, batch_seq=:s WHERE verification_id=:v"),
                                             {"u": username, "s": batch_seq, "v": r.get("verification_id")})
                        except Exception:
                            pass
                        await db.commit()
                    ACTIVE_JOBS[job_id]["batch_progress"][cid] = r.get("verdict", "done")
                    ACTIVE_JOBS[job_id]["batch_processed"] += 1
                    return r
                except Exception as ex:
                    ACTIVE_JOBS[job_id]["batch_progress"][cid] = f"error: {ex}"
                    ACTIVE_JOBS[job_id]["batch_processed"] += 1
                    return None

        ACTIVE_JOBS[job_id]["stage_label"] = "Processing claims concurrently"
        tasks = [process_one(cid, flist) for cid, flist in grouped.items()]
        batch_results = await aio.gather(*tasks)
        results = [r for r in batch_results if r is not None]

        # Generate Excel
        xlsx_path = EXPORTS_DIR / f"{job_id}.xlsx"
        generate_excel_summary(results, xlsx_path)

        # Save batch record to DB
        approved = sum(r.get("approved_amount", 0) for r in results)
        deducted = sum(r.get("deducted_amount", 0) for r in results)
        success = sum(1 for r in results if "accepted" in str(r.get("verdict", "")).lower())
        with db_conn() as conn:
            try:
                conn.execute(
                    "INSERT INTO batches (batch_id, batch_seq, status, total_files, processed_claims, successful, failed, "
                    "total_approved_amount, total_deducted_amount, rule_set, priority, hospital_name, submitted_by, started_at, completed_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job_id, batch_seq, "completed", len(grouped), len(results),
                     success, len(results) - success, round(approved, 2), round(deducted, 2),
                     "ESIC Rules", "Normal", "Multiple Claims", username,
                     now_ist().isoformat(), now_ist().isoformat())
                )
            except Exception as e:
                print(f"Error saving batch record: {e}")

        ACTIVE_JOBS[job_id]["status"] = "completed"
        ACTIVE_JOBS[job_id]["stage_label"] = "Done"
    except Exception as e:
        ACTIVE_JOBS[job_id]["status"] = "failed"
        ACTIVE_JOBS[job_id]["stage_label"] = f"Error: {e}"
        raise

# ── Application entry point ──────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 60)
    print("  ESIC Claim Validator — Flask Server")
    print("  Starting on http://localhost:5000")
    print("  Default login: admin / admin123")
    print("=" * 60)
    _migrate_db()
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
-