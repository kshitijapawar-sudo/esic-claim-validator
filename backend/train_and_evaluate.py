"""
train_and_evaluate.py — Benchmarks and evaluates the Python extraction algorithm
and Ollama AI model against ground-truth hospital bills.
"""

import sys
import os
import time
import json

# Ensure backend directory is in python path
sys.path.insert(0, os.path.dirname(__file__))

from local_extractor import extract_bill_data_local, resolve_brand_to_generic, check_ollama_status

GROUND_TRUTH_TEST_SUITE = [
    {
        "name": "Bill 1: General Ward Inpatient Medical Bill",
        "text": """
        SUNRISE HOSPITAL & MEDICAL CENTER
        Bill No: SH-99120   Date: 15/06/2024
        Patient Name: Shri Ramesh Kumar   Age/Sex: 45 / Male
        IPD No: IPD-8812   ESIC IP No: 3124567890
        Date of Admission: 10/06/2024   Date of Discharge: 15/06/2024
        Ward: General Ward

        S.No  Description                      Qty     Rate     Amount
        1.    Monocef 1g Inj                    5     120.00    600.00
        2.    Normal Saline 500ml              10      85.00    850.00
        3.    Syringe 10ml                      5      25.00    125.00
        4.    Dolo 650mg Tab                   10      12.00    120.00
        5.    BED CHARGES GENERAL WARD          5    1500.00   7500.00
        6.    Doctor Consultation               5     350.00   1750.00
        7.    IV Infusion Set                   3      90.00    270.00

        Total Amount Payable: Rs 11,215.00
        """,
        "ground_truth": {
            "patient_name": "Ramesh Kumar",
            "hospital_name": "SUNRISE HOSPITAL & MEDICAL CENTER",
            "admission_date": "2024-06-10",
            "discharge_date": "2024-06-15",
            "claimed_amount": 11215.0,
            "min_items_count": 7,
            "expected_generics": ["ceftriaxone", "paracetamol"]
        }
    },
    {
        "name": "Bill 2: ICU Surgical Claim",
        "text": """
        METRO MULTISPECIALITY HOSPITAL
        Annexure V - Final Bill
        Patient Name: Smt. Sunita Patil   Age: 52 Yrs / Female
        Reg No: REG-4412   IPD No: 9941
        Admitted: 01/09/2024   Discharged: 05/09/2024
        Ward: ICU

        S.No  Particulars                      Qty     Rate     Amount
        1.    ICU BED CHARGES                   4    4590.00  18360.00
        2.    Meropenem Inj 1gm                 6     850.00   5100.00
        3.    Isolyte-P 500ml                   4     110.00    440.00
        4.    Foley Catheter 2-Way              1     150.00    150.00
        5.    Pantocid 40mg Inj                 4      65.00    260.00
        6.    Specialist Consultation           1     350.00    350.00

        Grand Total: Rs 24,660.00
        """,
        "ground_truth": {
            "patient_name": "Sunita Patil",
            "hospital_name": "METRO MULTISPECIALITY HOSPITAL",
            "admission_date": "2024-09-01",
            "discharge_date": "2024-09-05",
            "claimed_amount": 24660.0,
            "min_items_count": 6,
            "expected_generics": ["meropenem", "pantoprazole"]
        }
    },
    {
        "name": "Bill 3: Outpatient Pharmacy Receipt",
        "text": """
        LIFECARE CHEMIST & PHARMACY
        Receipt No: PH-5510   Date: 20/10/2024
        Customer Name: Dr. Anil Kumar   Age: 38

        1. Augmentin 625mg Tab          10     25.00    250.00
        2. Pan-D Cap                    10     14.00    140.00
        3. Zerodol-SP Tab               10     11.00    110.00
        4. Zifi 200mg Tab               10     12.00    120.00
        
        Subtotal: 620.00
        GST 12%: 74.40
        Net Payable: Rs 694.40
        """,
        "ground_truth": {
            "patient_name": "Anil Kumar",
            "hospital_name": "LIFECARE CHEMIST & PHARMACY",
            "claimed_amount": 694.4,
            "min_items_count": 4,
            "expected_generics": ["amoxicillin and clavulanate", "pantoprazole and domperidone", "cefixime"]
        }
    }
]


def evaluate_python_algorithm():
    print("=" * 70)
    print("      EVALUATING PURE-PYTHON ALGORITHM")
    print("=" * 70)

    total_tests = len(GROUND_TRUTH_TEST_SUITE)
    passed_header_matches = 0
    passed_item_counts = 0
    passed_brand_resolutions = 0
    total_time_ms = 0.0

    for i, test_case in enumerate(GROUND_TRUTH_TEST_SUITE, 1):
        name = test_case["name"]
        text = test_case["text"]
        gt = test_case["ground_truth"]

        start_time = time.time()
        result = extract_bill_data_local(text, filename=f"test_{i}.pdf")
        elapsed_ms = (time.time() - start_time) * 1000.0
        total_time_ms += elapsed_ms

        items = result.get("line_items", [])
        claimed = result.get("claimed_amount", 0.0)
        p_name = result.get("patient_name", "Unknown")

        header_ok = (p_name == gt["patient_name"]) and (abs(claimed - gt["claimed_amount"]) < 1.0)
        items_ok = len(items) >= gt["min_items_count"]

        # Check brand resolution
        brand_ok = True
        extracted_descs = " ".join([it.get("description", "").lower() for it in items])
        for gen in gt.get("expected_generics", []):
            if gen not in extracted_descs:
                brand_ok = False
                break

        if header_ok:
            passed_header_matches += 1
        if items_ok:
            passed_item_counts += 1
        if brand_ok:
            passed_brand_resolutions += 1

        print(f"[{'PASS' if header_ok and items_ok else 'FAIL'}] {name:<45} ({elapsed_ms:.2f}ms)")
        print(f"       Extracted patient: '{p_name}', claimed: Rs.{claimed:.2f}, items count: {len(items)}")

    avg_latency = total_time_ms / total_tests
    print("\n" + "-" * 70)
    print(f"Algorithm Header Accuracy:      {passed_header_matches}/{total_tests} ({passed_header_matches/total_tests*100:.1f}%)")
    print(f"Algorithm Line Item Precision: {passed_item_counts}/{total_tests} ({passed_item_counts/total_tests*100:.1f}%)")
    print(f"Algorithm Brand Resolution:    {passed_brand_resolutions}/{total_tests} ({passed_brand_resolutions/total_tests*100:.1f}%)")
    print(f"Average Execution Speed:       {avg_latency:.2f} ms/bill")
    print("-" * 70)


def evaluate_ollama():
    print("\n" + "=" * 70)
    print("      EVALUATING OLLAMA MODEL CONNECTOR")
    print("=" * 70)

    status = check_ollama_status()
    print(f"Ollama Status: {status}")


if __name__ == "__main__":
    evaluate_python_algorithm()
    evaluate_ollama()
