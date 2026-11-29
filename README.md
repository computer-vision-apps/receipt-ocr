# Intelligent Receipt & Document Understanding

Receipt Desk is a local CV-05 workspace for turning redacted receipt scans into verified, structured data. It shows the original and corrected page beside parsed fields, and keeps the OCR word and its bounding box available while you edit a value.

[Discrepancy review screenshot](docs/evidence/review-discrepancy.png) ? [Confirmed review at 320 px](docs/evidence/review-confirmed-320.png)

## Run locally

Use Windows x64 with Python 3.13 and Node 22.13 or newer. From the repository root in PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock.txt
npm ci --no-audit --no-fund
npm run build
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8050 --no-proxy-headers --no-access-log
```

Open [Receipt Desk](http://127.0.0.1:8050/) in Edge or another current Chromium browser. Confirm the service separately:

```powershell
Invoke-RestMethod http://127.0.0.1:8050/health/live
```

Use Ctrl+C in the server terminal to stop it. `RECEIPT_PROFILE` selects a separate local profile by slug. This is a single-worker, single-operator loopback app.

## Import, confirm and export

1. Choose a redacted JPEG, PNG, static WebP or PDF, select the receipt number format and choose **Import receipt**. **Try a synthetic receipt** loads the included fictional Birch Market sample.
2. Switch between **Original** and **Corrected**. Activate an OCR evidence button to highlight the word on the page. **OCR words and positions** lists the recognized text, confidence and coordinates with a keyboard-accessible alternative to the overlay.
3. Compare the editable values with the scan. The sample prints Apples 3.25, Oat Milk 4.75, tax 0.64 and a total of 8.64. The test-only acceptance suite injects the 8.84 OCR misread so you can reproduce the discrepancy even when ordinary OCR correctly reads 8.64.
4. Verify the printed total, check the confirmation box and choose **Confirm and save**. Reconcile any remaining difference or explicitly accept it after checking the printed receipt.
5. Download the confirmed record as JSON or CSV. **Delete receipt** removes the local document and its revision history. Downloaded copies are yours to manage.

## Checks and experiments

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
npm run build
npm run test:e2e
.\.venv\Scripts\python.exe -m evaluation.compare
```

The browser suite launches an isolated profile and uses locally installed Microsoft Edge. The comparison runs raw and corrected OCR on the same 24 [synthetic receipts](evaluation/manifest.json) across six templates. To rebuild the fixtures using the locked environment, run `.\.venv\Scripts\python.exe -m evaluation.generate`. The [architecture and case study](docs/architecture.md) describes the measures, limitations, failure checks and self-check questions.

## Boundaries and licenses

Use redacted inputs. Uploads stay on this computer. Images go through worker pipes and are available in memory for up to 15 minutes, with up to three recent previews. SQLite retains OCR evidence and confirmed changes for 24 hours. Exports omit OCR text, images and source hashes and neutralize spreadsheet formulas in text cells. Review data may contain sensitive words if OCR misreads a pattern, so redact the image before import.

The limit is 8 MiB, two PDF pages, 6 megapixels per page and 5,000 pixels per side. Supported monetary formats are USD with dot decimals and EUR with comma decimals. OCR uses an English recognition model for both formats. Arbitrary receipt layouts, languages, handwriting and document types need additional checks.

Tesseract and its English trained data use Apache-2.0. The [Tesseract.js](https://github.com/naptha/tesseract.js) wrapper uses Apache-2.0 and the [npm language packaging](https://www.npmjs.com/package/@tesseract.js-data/eng) declares MIT for the package. The [architecture license inventory](docs/architecture.md#6-tools-and-license-inventory) links the OCR model, browser, Python and rendering dependencies. Synthetic receipt text and prices are fictional.
