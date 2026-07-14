import os
import glob
import time
import uuid
import datetime
import asyncio
from pathlib import Path

# This script processes all ZIP files in a given directory,
# extracts them, runs the validator, and combines the output into ONE Excel file.

# We will reuse the batch_processor and api_extras logic but adapted for CLI.

from sqlalchemy.ext.asyncio import AsyncSession
from database import AsyncSessionLocal
from batch_processor import process_claims_group, generate_excel_summary

async def process_directory(input_dir: str, output_dir: str):
    import zipfile
    
    zip_files = glob.glob(os.path.join(input_dir, "*.zip"))
    if not zip_files:
        print(f"No ZIP files found in {input_dir}")
        return

    print(f"Found {len(zip_files)} ZIP files in {input_dir}")
    
    grouped_files = {}
    
    for zip_path in zip_files:
        print(f"Extracting {os.path.basename(zip_path)}...")
        try:
            with zipfile.ZipFile(zip_path, 'r') as z:
                # Assuming the ZIP contains PDFs. 
                # We group by the zip filename (without extension) as the claim_id.
                claim_id = os.path.basename(zip_path).replace(".zip", "")
                
                if claim_id not in grouped_files:
                    grouped_files[claim_id] = []
                    
                for file_info in z.infolist():
                    if file_info.filename.lower().endswith('.pdf') and not file_info.filename.startswith('__MACOSX'):
                        content = z.read(file_info.filename)
                        grouped_files[claim_id].append((content, os.path.basename(file_info.filename)))
        except Exception as e:
            print(f"Error reading {zip_path}: {e}")

    if not grouped_files:
        print("No valid PDFs found in any ZIP.")
        return

    batch_id = f"VFY-{datetime.date.today().strftime('%Y%m%d')}-COMBINED-{uuid.uuid4().hex[:4].upper()}"
    rule_set = "ESIC Rules"
    hospital_name = "Multiple Hospitals"
    priority = "Normal"
    
    print(f"\nStarting Batch Validation for {len(grouped_files)} claims...")
    
    results = []
    
    async with AsyncSessionLocal() as db:
        for claim_id, file_list in grouped_files.items():
            print(f"  Processing Claim: {claim_id} ({len(file_list)} files)")
            try:
                result = await process_claims_group(
                    claim_id=claim_id,
                    files_list=file_list,
                    rule_set=rule_set,
                    hospital_name=hospital_name,
                    priority=priority,
                    db=db,
                    on_file_start=lambda f: print(f"    -> Extracting {f}"),
                    batch_id=batch_id
                )
                results.append(result)
            except Exception as e:
                print(f"    -> Error processing claim {claim_id}: {e}")
                
        await db.commit()

    print("\nGenerating combined Excel summary...")
    os.makedirs(output_dir, exist_ok=True)
    excel_path = os.path.join(output_dir, f"{batch_id}_formatted.xlsx")
    generate_excel_summary(results, excel_path)
    
    success_count = sum(1 for r in results if r.get("verdict") in ["Accepted", "Accepted with Deduction"])
    failed_count = sum(1 for r in results if r.get("verdict") == "Rejected")
    review_count = sum(1 for r in results if r.get("verdict") == "Review Required")
    total_approved = sum(r.get("approved_amount", 0.0) for r in results)
    total_deducted = sum(r.get("deducted_amount", 0.0) for r in results)
    
    print("========================================")
    print("Batch Processing Complete!")
    print(f"Total Claims Processed : {len(results)}")
    print(f"Successful             : {success_count}")
    print(f"Failed                 : {failed_count}")
    print(f"Review Required        : {review_count}")
    print(f"Total Approved         : Rs {round(total_approved, 2)}")
    print(f"Total Deducted         : Rs {round(total_deducted, 2)}")
    print(f"Output File            : {excel_path}")
    print("========================================")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="ESIC Claim Validator - Batch Processor")
    parser.add_argument("--input", "-i", type=str, required=True, help="Directory containing ZIP files")
    parser.add_argument("--output", "-o", type=str, default="exports", help="Directory to save the Excel report")
    args = parser.parse_args()
    
    asyncio.run(process_directory(args.input, args.output))
