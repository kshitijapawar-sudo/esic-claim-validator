from sqlalchemy import Column, String, Float, DateTime, JSON, Text, Integer
from sqlalchemy.sql import func
from database import Base

class Claim(Base):
    __tablename__ = "claims"

    verification_id   = Column(String, primary_key=True)
    claim_number      = Column(String)
    hospital_name     = Column(String)
    admission_date    = Column(String)
    discharge_date    = Column(String)
    claimed_amount    = Column(Float)
    approved_amount   = Column(Float)
    deducted_amount   = Column(Float)
    verdict           = Column(String)
    rule_set          = Column(String)
    priority          = Column(String)
    summary           = Column(Text)
    line_items        = Column(JSON)
    flags             = Column(JSON)
    recommendations   = Column(JSON)
    extraction_method = Column(String)
    extraction_errors = Column(Text, nullable=True)  # Gemini failure reason(s) when fallback occurred
    submitted_at      = Column(DateTime, server_default=func.now())
    time_taken_s      = Column(Float)
    
    # Newly added fields for single claim reports
    patient_name      = Column(String)
    age_sex           = Column(String)
    ipd_no            = Column(String)
    esic_insurance_no = Column(String)
    ward              = Column(String)
    primary_diagnosis = Column(String)
    consulting_doctor = Column(String)
    rule_analysis     = Column(JSON)
    documents_filenames = Column(JSON)
    batch_id          = Column(String, nullable=True)
    batch_seq         = Column(Integer, nullable=True)   # Sequential batch number
    submitted_by      = Column(String, nullable=True)    # Username who submitted

class User(Base):
    __tablename__ = "users"

    username   = Column(String, primary_key=True)
    password   = Column(String, nullable=False)
    role       = Column(String, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    last_login = Column(DateTime, nullable=True)

class AuditLog(Base):
    __tablename__ = "audit_logs"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    timestamp  = Column(DateTime, server_default=func.now())
    username   = Column(String, nullable=False)
    action     = Column(String, nullable=False)
    target     = Column(String, nullable=True)
    result     = Column(String, nullable=False)
    ip_address = Column(String, nullable=False)
    details    = Column(JSON, nullable=True)

class Hospital(Base):
    __tablename__ = "hospitals"

    primary_name = Column(String, primary_key=True)
    nabh         = Column(String, nullable=False)  # "Yes (NABH)" or "No (Non-NABH)"
    aliases      = Column(Text, nullable=True)     # Newline separated aliases

class Batch(Base):
    __tablename__ = "batches"

    batch_id              = Column(String, primary_key=True)
    batch_seq             = Column(Integer, nullable=True)          # Sequential batch number (1, 2, 3...)
    submitted_by          = Column(String, nullable=True)           # Username who submitted
    status                = Column(String, nullable=False, default="processing") # "processing", "completed", "failed"
    total_files           = Column(Integer, default=0)
    processed_claims      = Column(Integer, default=0)
    successful            = Column(Integer, default=0)
    failed                = Column(Integer, default=0)
    review                = Column(Integer, default=0)
    total_approved_amount = Column(Float, default=0.0)
    total_deducted_amount = Column(Float, default=0.0)
    rule_set              = Column(String, nullable=True)
    priority              = Column(String, nullable=True)
    hospital_name         = Column(String, nullable=True)
    excel_download_url    = Column(String, nullable=True)
    started_at            = Column(DateTime, server_default=func.now())
    completed_at          = Column(DateTime, nullable=True)
    error                 = Column(String, nullable=True)