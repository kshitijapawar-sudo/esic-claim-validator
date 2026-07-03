# Fixes applied

## backend/extractor.py
- Tesseract path now auto-detects (checks PATH, then common install locations) instead of
  one hard-coded folder.
- OCR render zoom increased from 1.5x to 3x — dense bill tables were unreadable at 1.5x.

## backend/batch_processor.py
- Same Tesseract auto-detect fix as extractor.py.
- Same OCR zoom fix (1.5x -> 3x) in `smart_extract_text_from_pdf`.
- `brand_to_generic.csv` path now checks the project's own `backend/config/` folder first,
  instead of only a hard-coded personal machine path.
- New `_normalize_ocr_line()` helper: fixes common OCR artifacts (comma-as-decimal, stray
  trailing brackets, pipe column dividers) before running the line-item regexes, so rows that
  OCR'd *mostly* correctly aren't dropped over one stray character.
- New Gemini voucher-collapse guard in `extract_bill_data()`: if Gemini's response groups items
  under "Voucher No: ..." instead of listing them individually, it's now rejected and the code
  falls back to regex, instead of silently approving the whole claim with zero deductions.
- New vision-based extraction path: `extract_bill_data_with_gemini_vision()` sends the actual
  rendered page images to Gemini (via `gemini-pro-latest`) instead of relying only on OCR'd
  text. `smart_extract_text_from_pdf` can now capture and return page images
  (`capture_images=True`), and `extract_bill_data()` tries vision -> text-Gemini -> regex,
  in that order.

## backend/api_extras.py
- `call_gemini()` now accepts an optional `images` list and sends them as inline image parts,
  switching to `gemini-pro-latest` when images are present.

## Not yet verified
- The vision-based path has NOT been confirmed working against a real claim yet - "gemini-pro-latest"
  (unverified alias) was replaced with "gemini-flash-latest" (confirmed valid + multimodal) since the
  prior run's "AI extraction issue: Gemini call did not return usable itemized data" suggests every
  Gemini call, vision included, was failing and falling through to regex. Needs a live re-test.

## Round 2 fixes (after seeing a live run)
- `api_extras.py`: vision calls now use `gemini-flash-latest` instead of the unverified
  `gemini-pro-latest` alias, which likely explains why the previous run's vision/text Gemini
  calls both failed and fell through to regex.
- `batch_processor.py`: new "bundled charge line" guard in the R4.a bed/ICU classification.
  A regex-fallback line like "Hospitalization Charges (including Bed Charge, Dr. X Visit
  Charge, Lab Bill, Blood Glucose Random)" was being treated as 100% room rent and capped
  at the Rs 2,000/day ward rate, producing a false ~Rs 35,000 deduction. Lines containing
  "including", or matching 2+ unrelated charge categories at once, are now excluded from
  the bed/ICU classification and instead fall through to CGHS procedure matching /
  UNMATCHED_PROCEDURE (flagged for human review, no false deduction).
