"""
admin_destroy.py — Secure data wipe for ESIC Claim Validator.
Called by flask_app.py /admin/destroy endpoint.
Matches the reference system's uninstall_and_wipe.cmd logic.
"""
import os
import shutil
import sqlite3
import time
from pathlib import Path

BASE_DIR = Path(__file__).parent

def wipe_all_data():
    """
    Delete all claims, batches, audit logs, and output files.
    Does NOT delete the application itself (use uninstall_and_wipe.cmd for that).
    """
    errors = []

    # 1. Wipe database tables
    db_path = BASE_DIR / "esic_validator.db"
    alt_db = BASE_DIR.parent / "esic_validator.db"
    db_to_wipe = db_path if db_path.exists() else alt_db

    if db_to_wipe.exists():
        try:
            conn = sqlite3.connect(str(db_to_wipe))
            cursor = conn.cursor()
            tables_to_wipe = ["claims", "batches", "audit_logs"]
            for tbl in tables_to_wipe:
                try:
                    cursor.execute(f"DELETE FROM {tbl}")
                    print(f"  Wiped table: {tbl}")
                except Exception as e:
                    errors.append(f"Could not wipe {tbl}: {e}")
            conn.commit()
            conn.close()
            print(f"Database wiped: {db_to_wipe}")
        except Exception as e:
            errors.append(f"Database wipe failed: {e}")
    else:
        errors.append(f"Database not found at {db_to_wipe}")

    # 2. Delete all export files (XLSX)
    exports_dir = BASE_DIR / "exports"
    if exports_dir.exists():
        deleted = 0
        for f in exports_dir.glob("*.xlsx"):
            try:
                f.unlink()
                deleted += 1
            except Exception as e:
                errors.append(f"Could not delete {f.name}: {e}")
        print(f"Deleted {deleted} export files from {exports_dir}")

    # 3. Delete archived claim JSON files
    archive_dir = BASE_DIR / "data" / "output" / "archive"
    if archive_dir.exists():
        deleted = 0
        for f in archive_dir.glob("*.json"):
            try:
                f.unlink()
                deleted += 1
            except Exception as e:
                errors.append(f"Could not delete archive {f.name}: {e}")
        print(f"Deleted {deleted} archive files from {archive_dir}")

    if errors:
        raise RuntimeError("Partial wipe with errors:\n" + "\n".join(errors))

    print("System wipe complete.")


def full_uninstall():
    """
    Full uninstall: wipe data AND remove the application directory.
    Used by uninstall_and_wipe.cmd.
    """
    wipe_all_data()
    # Remove the entire backend directory (self-destruct)
    app_dir = BASE_DIR.parent
    print(f"Removing application directory: {app_dir}")
    time.sleep(1)
    try:
        shutil.rmtree(str(app_dir), ignore_errors=True)
    except Exception as e:
        print(f"Could not remove app dir: {e}")


if __name__ == "__main__":
    import sys
    if "--full-uninstall" in sys.argv:
        print("Running full uninstall...")
        full_uninstall()
    else:
        print("Running data wipe only...")
        wipe_all_data()
