"""Quick end-to-end diagnostic test of the extraction pipeline."""
import sys, os
sys.path.insert(0, '.')
env = open('.env').read()
for line in env.splitlines():
    if '=' in line and not line.startswith('#'):
        k, _, v = line.partition('=')
        os.environ[k.strip()] = v.strip()

from local_extractor import extract_bill_data_local, check_ollama_status
import json

print("=== OLLAMA STATUS ===")
status = check_ollama_status()
print(json.dumps(status, indent=2))

sample_text = """
APOLLO HOSPITAL
Patient Name: Ramesh Kumar
IPD No: IPD/2025/12345
Admission Date: 10-01-2025
Discharge Date: 15-01-2025
Age/Sex: 45/Male
Diagnosis: Appendicitis

Sr  Description                Qty   Rate    Amount
1   Paracetamol Tab 500mg      10    5.00    50.00
2   Ceftriaxone Inj 1gm        5     80.00   400.00
3   Bed Charges General Ward   5     500.00  2500.00
4   Doctor Consultation        3     300.00  900.00
5   Lab Tests CBC              1     450.00  450.00

Grand Total: Rs. 4300.00
"""

print("\n=== EXTRACTION TEST ===")
result = extract_bill_data_local(sample_text, 'test_bill.pdf')
print("Method used:", result.get('extraction_method'))
print("Patient:", result.get('patient_name'))
print("Hospital:", result.get('hospital_name'))
print("Claimed amount:", result.get('claimed_amount'))
print("Line items count:", len(result.get('line_items', [])))
for item in result.get('line_items', []):
    print(f"  - {item['description']}: Rs. {item['claimed']}")
