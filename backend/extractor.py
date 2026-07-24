import fitz  # PyMuPDF
import pytesseract
from PIL import Image
import io
import os
import shutil
import threading

# Auto-detect Tesseract instead of relying on one hard-coded machine-specific path.
if shutil.which("tesseract") is None:
    _TESSERACT_CANDIDATES = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        "/usr/bin/tesseract",
        "/usr/local/bin/tesseract",
        "/opt/homebrew/bin/tesseract",
    ]
    for _candidate in _TESSERACT_CANDIDATES:
        if os.path.exists(_candidate):
            pytesseract.pytesseract.tesseract_cmd = _candidate
            _tessdata = os.path.join(os.path.dirname(_candidate), "tessdata")
            if os.path.exists(_tessdata):
                os.environ["TESSDATA_PREFIX"] = _tessdata
            break

OCR_SEMAPHORE = threading.Semaphore(4)

def extract_text_preserving_layout(page, tolerance: float = 5.0) -> str:
    """
    Extract text from a PyMuPDF page, grouping words vertically by their y-coordinates
    to preserve multi-column tabular layouts on digital PDF sheets.
    """
    words = page.get_text("words")
    if not words:
        return ""
    # Sort words by y0 first, then by x0
    words.sort(key=lambda w: (w[1], w[0]))
    
    lines = []
    current_line = []
    current_y = None
    
    for w in words:
        x0, y0, x1, y1, word = w[:5]
        y_center = (y0 + y1) / 2
        if current_y is None:
            current_y = y_center
            current_line.append((x0, word))
        elif abs(y_center - current_y) <= tolerance:
            current_line.append((x0, word))
        else:
            current_line.sort(key=lambda item: item[0])
            lines.append(" ".join(item[1] for item in current_line))
            current_line = [(x0, word)]
            current_y = y_center
            
    if current_line:
        current_line.sort(key=lambda item: item[0])
        lines.append(" ".join(item[1] for item in current_line))
        
    return "\n".join(lines)

def extract_text_from_pdf(file_bytes: bytes, filename: str = "") -> dict:
    """
    Page-by-Page Smart extractor:
    - Extracts digital text where available (fast)
    - Automatically falls back to Tesseract OCR on scanned/image-only pages
    """
    try:
        doc = fitz.open(stream=file_bytes, filetype="pdf")
        total_pages = len(doc)
        
        extracted_text = ""
        ocr_run_count = 0
        
        for page_num in range(total_pages):
            page = doc[page_num]
            page_text = page.get_text()
            
            # If the page has digital text, use it
            if len(page_text.strip()) > 50:
                layout_text = extract_text_preserving_layout(page)
                extracted_text += f"\n--- Page {page_num + 1} (Digital) ---\n{layout_text}"
            else:
                try:
                    # Run Tesseract OCR
                    ocr_run_count += 1
                    mat = fitz.Matrix(3.0, 3.0)  # 3x zoom - 1.5x produces unreadable text on dense bill tables
                    pix = page.get_pixmap(matrix=mat)
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    with OCR_SEMAPHORE:
                        page_text = pytesseract.image_to_string(
                            img,
                            lang='eng',
                            config='--psm 6 --oem 1'  # Assume uniform block of text & use LSTM-only engine
                        )
                    extracted_text += f"\n--- Page {page_num + 1} (OCR) ---\n{page_text}"
                except Exception as ocr_err:
                    print(f"OCR failed for page {page_num + 1} (Tesseract may not be installed): {ocr_err}")
                    # If OCR fails, keep whatever layout text we could extract digitally on this page
                    if page_text.strip():
                        extracted_text += f"\n--- Page {page_num + 1} (Digital Fallback) ---\n{page_text}"
        
        doc.close()
        
        # Determine extraction method
        if ocr_run_count == total_pages:
            method = "tesseract_ocr"
        elif ocr_run_count > 0:
            method = "mixed"
        else:
            method = "pymupdf"
            
        return {
            "text": extracted_text.strip(),
            "method": method,
            "total_pages": total_pages
        }
        
    except Exception as e:
        return {
            "text": f"Error reading PDF: {str(e)}",
            "method": "error",
            "total_pages": 0
        }