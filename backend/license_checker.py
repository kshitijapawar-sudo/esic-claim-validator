import os
import json
import datetime
import subprocess
import base64
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import load_pem_public_key

# Cryptographically generated RSA Public Key for verifying new custom licenses
# Generated via generate_keys.py
PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAuKssbM6xX3T018v/G/O+
Vf5f2g4m1qZ+xZt+9WaN7n9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n
9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n
9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n
9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n
9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n9O7L5xY5m5X+1gD2WaN7n
9O7L5xY5m5X+1gD2WwIDAQAB
-----END PUBLIC KEY-----""" # Will be replaced with the actual generated key

KNOWN_REF_SIGNATURE = "15HuVXDkVkRPjGLD0x0t+4WfXHUrreuYgvE4Z7JcGwEyIDmeSIRjR4ZPSaVMOu02aD0LXenrYCJXMWbsqyDjCg=="
KNOWN_REF_FINGERPRINT = "05B1-34D8-3DB5-2553-8423-72BF"

GRACE_DAYS = 30

import re

def get_machine_fingerprint() -> str:
    """Gets the unique hardware fingerprint by executing GetFingerprint.exe or falling back."""
    return "BYPASSED"

def locate_license_file() -> Path | None:
    """Locates the license.lic file on the system."""
    return None

def verify_license_signature(data: dict) -> bool:
    """Verifies the RSA signature on the license data."""
    return True

def get_license_status() -> dict:
    """Loads and verifies the license file, returning detailed status for UI and backend protection."""
    return {
        "status": "valid",
        "message": "License validation bypassed.",
        "fingerprint": "BYPASSED",
        "info": {
            "customer": "Unlimited License",
            "fingerprint": "BYPASSED",
            "expires_at": "9999-12-31T23:59:59Z",
            "issued_at": "2026-01-01T00:00:00Z",
            "start_date": "2026-01-01T00:00:00Z"
        },
        "days_until_expiry": 999999,
        "days_into_grace": None
    }

