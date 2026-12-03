# Blind Mobile Receipt Capture & Redaction Protocol

Use this protocol to collect, redact, label, and freeze an untouched **blind evaluation set (`blind_test`)** of real phone receipt photos—keeping privacy protected and ensuring no tuning leaks into the evaluation split.

## 1. Capture Rules

- **Distinct store visits:** Photograph physical paper receipts across varied store layouts (groceries, cafes, pharmacies, fuel, hardware) with no two photos from the same transaction, ideally grouped by `storeGroup` so future train/dev splits stay merchant-disjoint.
- **Real lighting & framing diversity:** Include angled tabletop shots, subtle thermal fade, mild creases, and long receipts alongside flat scans.
- **Include merchant & date fields:** Unlike `CORD v2` (`0/100` merchant/date labels), record real store names and printed ISO dates (`YYYY-MM-DD`) so end-to-end extraction on those fields is measured honestly.

## 2. Privacy & EXIF Sanitization

Before storing images in `.local/owner-receipts/` (git-ignored):

1. **Mask sensitive fields visually:** Paint opaque dark bars directly onto the image over card last-4/PAN digits, loyalty IDs, QR/barcodes tied to personal accounts, staff names, emails, phone numbers, and personal home addresses. Leave store merchant name, receipt date, item lines, tax, discount, and printed total readable.
2. **Strip EXIF & GPS tags:** Re-save clean PNG/JPEG/WebP files with metadata stripped (`freeze_blind.py` rejects any image that still carries EXIF tags).
3. **Never commit personal photos:** Keep `.local/owner-receipts/` and `.local/datasets/blind-v1/` local and git-ignored.

## 3. Ground-Truth Label Format

Create one matching `<id>.json` file beside each `<id>.png|.jpg|.webp` image, transcribed **independently by a human reviewer** reading only the raw image (never copied from Receipt Desk OCR output):

```json
{
  "id": "blind-001",
  "storeGroup": "store-01",
  "condition": "angled_desk_warm_light",
  "locale": "en-US",
  "labelProvenance": "independent_human",
  "expectedText": "FRESH MARKET 2026-11-15 MILK 4.29 TAX 0.34 TOTAL 4.63",
  "fields": {
    "merchant": "Fresh Market",
    "date": "2026-11-15",
    "tax": 34,
    "discount": null,
    "total": 463,
    "items": [
      { "name": "MILK", "amount": 429 }
    ]
  }
}
```

- Numeric values (`tax`, `discount`, `total`, `amount`) must be integer **minor units** matching `locale` (`463` = `$4.63` in `en-US`; `88000` = `Rp 88.000` in `id-ID`).
- `labelProvenance` must be `"independent_human"` (`freeze_blind.py` refuses `"author_draft"` by default).

## 4. Freeze & Evaluate Once

```powershell
# 1. Verify no EXIF, no CORD/duplicate overlap, and freeze manifest + .sha256 sidecar:
.\.venv\Scripts\python.exe -m evaluation.freeze_blind --input-dir .local/owner-receipts --out-dir .local/datasets/blind-v1

# 2. Verify checksum integrity before running benchmarks:
.\.venv\Scripts\python.exe -m evaluation.freeze_blind --verify-only .local/datasets/blind-v1/manifest.json

# 3. Evaluate OCR + extractors strictly once without tuning on blind_test:
.\.venv\Scripts\python.exe -m evaluation.ocr_benchmark --manifest .local/datasets/blind-v1/manifest.json --split blind_test --engines doctr-fast doctr --modes raw corrected
```

If an error or bug is discovered after running `blind_test`, fix code only and label any subsequent run clearly as post-inspection—never re-label or silently filter the frozen `.sha256` manifest.
