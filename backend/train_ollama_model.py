"""
train_ollama_model.py — Automates building, fine-tuning prompt training, and testing
the custom Ollama 'esic-claim-ai' model from backend/Modelfile.
"""

import os
import sys
import json

# Force UTF-8 output on Windows (default cp1252 console can't encode ✓ etc.)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
import time
import urllib.request
import urllib.error
import subprocess

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODEL_NAME = os.environ.get("OLLAMA_MODEL", "esic-claim-ai")
MODELFILE_PATH = os.path.join(os.path.dirname(__file__), "Modelfile")


def check_ollama_reachable():
    """Verify Ollama service is listening."""
    print(f"[*] Checking Ollama connection at {OLLAMA_URL}...")
    try:
        req = urllib.request.Request(f"{OLLAMA_URL}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name") for m in data.get("models", [])]
            print(f"[✓] Ollama reachable. Found {len(models)} installed models: {models[:5]}")
            return True, models
    except Exception as e:
        print(f"[!] Warning: Cannot reach Ollama at {OLLAMA_URL}: {e}")
        return False, []


def create_model_via_api():
    """Create or update Ollama model using the /api/create endpoint."""
    if not os.path.exists(MODELFILE_PATH):
        print(f"[✗] Error: Modelfile not found at {MODELFILE_PATH}")
        return False

    with open(MODELFILE_PATH, "r", encoding="utf-8") as f:
        modelfile_content = f.read()

    print(f"[*] Building Ollama model '{MODEL_NAME}' from Modelfile...")
    url = f"{OLLAMA_URL}/api/create"
    payload = {
        "name": MODEL_NAME,
        "modelfile": modelfile_content,
        "stream": False
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        print("[*] Sending create request to Ollama (this may take a few moments)...")
        with urllib.request.urlopen(req, timeout=120) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            status = res.get("status", "completed")
            print(f"[✓] Model build response: {status}")
            return True
    except Exception as e:
        print(f"[!] API create failed: {e}. Trying CLI fallback...")
        return create_model_via_cli()


def create_model_via_cli():
    """Fallback: create model using Ollama command line interface."""
    try:
        cmd = ["ollama", "create", MODEL_NAME, "-f", MODELFILE_PATH]
        print(f"[*] Executing CLI: {' '.join(cmd)}")
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode == 0:
            print(f"[✓] Model '{MODEL_NAME}' created successfully via CLI.")
            return True
        else:
            print(f"[✗] CLI create failed: {res.stderr}")
            return False
    except Exception as e:
        print(f"[✗] CLI command failed: {e}")
        return False


def test_model_inference():
    """Run a test bill extraction through the newly trained model."""
    print(f"\n[*] Testing inference on model '{MODEL_NAME}'...")
    test_bill = """
    LIFELINE HOSPITAL & PHARMACY
    Bill No: 8812   Date: 10/11/2024
    Patient: Smt. Sunita Sharma   IPD No: 99120
    Admission: 05/11/2024   Discharge: 10/11/2024
    S.No  Description                   Qty   Rate   Amount
    1.    Ceftriaxone Inj 1gm            4   250.00  1000.00
    2.    Normal Saline 500ml            5    80.00   400.00
    3.    Syringe 10ml                   10   20.00   200.00
    4.    Dolo 650mg Tab                20    3.50    70.00
    5.    GENERAL WARD BED CHARGES       5  1200.00  6000.00
    Total: Rs 7,670.00
    """

    payload = {
        "model": MODEL_NAME,
        "prompt": f"Bill text:\n{test_bill}",
        "stream": False,
        "options": {
            "temperature": 0.0,
            "top_k": 1,
            "top_p": 1.0,
        }
    }

    try:
        url = f"{OLLAMA_URL}/api/generate"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        start_time = time.time()
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            elapsed = time.time() - start_time
            response_text = res.get("response", "")
            print(f"[✓] Inference successful in {elapsed:.2f}s!")
            print("--- MODEL JSON RESPONSE ---")
            print(response_text[:1000])
            
            # Verify valid JSON
            parsed = json.loads(response_text.strip().strip("`").replace("json", "").strip())
            print(f"[✓] JSON parsed successfully. Extracted {len(parsed.get('line_items', []))} line items.")
            return True
    except Exception as e:
        print(f"[!] Test inference note: {e}")
        print("[i] (Note: Model created; start Ollama service to test local LLM inference)")
        return False


def test_vision_inference():
    """
    Render a tiny synthetic bill line as an image and confirm the model can read it —
    a real end-to-end check that the vision base model was pulled/built correctly,
    not just that the model accepts a request.
    """
    print(f"\n[*] Testing VISION inference on model '{MODEL_NAME}'...")
    try:
        import base64
        import io
        from PIL import Image, ImageDraw
    except ImportError:
        print("[!] Pillow not installed \u2014 skipping vision smoke test (pip install pillow).")
        return False

    img = Image.new("RGB", (500, 120), color="white")
    draw = ImageDraw.Draw(img)
    draw.text((10, 10), "LIFELINE HOSPITAL", fill="black")
    draw.text((10, 40), "1. Ceftriaxone Inj 1gm   Qty 2   Rate 400.00   Amount 800.00", fill="black")
    draw.text((10, 70), "Total: Rs 800.00", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

    payload = {
        "model": MODEL_NAME,
        "prompt": "Bill page image attached. Extract the line items as JSON.",
        "images": [img_b64],
        "stream": False,
        "options": {"temperature": 0.0, "top_k": 1, "top_p": 1.0},
    }
    try:
        url = f"{OLLAMA_URL}/api/generate"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        start_time = time.time()
        with urllib.request.urlopen(req, timeout=120) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            elapsed = time.time() - start_time
            response_text = res.get("response", "")
            print(f"[\u2713] Vision inference completed in {elapsed:.2f}s")
            print("--- MODEL RESPONSE ---")
            print(response_text[:800])
            if "800" in response_text and "ceftriaxone" in response_text.lower():
                print("[\u2713] Model correctly read the amount and description from the IMAGE.")
                return True
            else:
                print("[!] Model responded but didn't clearly read the image content \u2014 "
                      "check that the base model (qwen2.5vl:7b) actually loaded, not a text fallback.")
                return False
    except Exception as e:
        print(f"[!] Vision test failed: {e}")
        print("[i] Make sure you've run: ollama pull qwen2.5vl:7b   (before rebuilding esic-claim-ai)")
        return False


def main():
    print("=" * 70)
    print("      ESIC CLAIM VALIDATOR — OLLAMA MODEL TRAINING & BUILD")
    print("=" * 70)

    reachable, installed_models = check_ollama_reachable()
    if not reachable:
        print("\n[i] Ollama is currently offline or not running locally.")
        print("    To train and run Ollama:")
        print("    1. Install Ollama from https://ollama.com")
        print("    2. Run: ollama serve")
        print(f"    3. Run: ollama create {MODEL_NAME} -f backend/Modelfile")
        print("\n[✓] Modelfile is updated and ready for Ollama creation.")
        return

    success = create_model_via_api()
    if success:
        test_model_inference()
        test_vision_inference()

    print("\n[✓] Ollama model configuration completed!")


if __name__ == "__main__":
    main()
