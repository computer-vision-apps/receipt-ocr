# Receipt Desk

[![CI](https://github.com/computer-vision-apps/receipt-ocr/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Receipt Desk helps bookkeepers, auditors, and everyday expense trackers turn receipt photos and PDFs into verified, structured JSON or CSV—running corner straightening, `docTR` OCR, and field parsing on your own hardware with mandatory human confirmation.

![Receipt Desk reviewing a real CORD receipt photo](docs/evidence/demo.gif)
*Loading a perspective-skewed receipt, inspecting OCR evidence overlays, verifying extracted amounts, and saving a confirmed review.*

## What you can do

- **Import scans, PDFs, or camera photos locally:** Accepts JPEG, PNG, static WebP, and 1–2 page PDFs (up to 8 MB, 6M pixels max, zero EXIF retention) or bundled synthetic and `CORD v2` test samples.
- **Adjust perspective corners & re-read:** Automatic quadrilateral detection with interactive 4-corner keyboard and pointer overrides ([example UI](docs/evidence/ui/corner-editor.png)).
- **Verify grounded values & fix discrepancies:** Every field cites matching OCR words and confidence; arithmetic mismatches (such as creased totals missing trailing zeros) block unconfirmed export until resolved ([crease walkthrough](docs/evidence/ui/crease-discrepancy.png)).
- **Choose an extractor:** Fast rule-based parsing (`deterministic`, default), in-domain receipt transformer (`donut`, opt-in), or an opt-in schema-validated local LLM (`Ollama`).
- **Export confirmed JSON or CSV & inspect readiness:** Versioned SQLite storage, formula-safe CSV cells, `GET /health/ready` checks for verified weights and a warmed OCR engine, and an isolated sample-only public demo mode (`RECEIPT_MODE=demo`).

## Quick start

Requires Python 3.13 and Node 22+. In PowerShell from the repository root (`bash`: substitute `.venv/bin/python` for `.\.venv\Scripts\python.exe`):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock.txt
.\.venv\Scripts\python.exe -m backend.warmup
npm ci --no-audit --no-fund
npm run build
.\.venv\Scripts\python.exe -m backend.serve
```

Open `http://127.0.0.1:8050/`. Wait for **Preparing the OCR engine** to clear, then choose **Try a synthetic receipt**.
If the connection drops after an import, use **Recover import** to find its original receipt and OCR status.
The same recovery action is available after reloading the tab. **Start a new import** lets you deliberately
scan the same receipt again. If an upload never reached the server and you already reloaded, select the file again.

The server reads one bundled receipt during startup so it can serve the first scan with an initialized predictor.
If the weights are missing or corrupt, run `python -m backend.warmup` and select **Retry OCR preparation**.
The setup command verifies the pinned weights by SHA-256. Serving uses cached weights, including optional Donut
weights prepared with `--include-donut`. See [deployment setup](docs/deploy.md).

## How it works

Uploaded files or bundled samples flow through bounded streaming decoding (`Pillow` / `pypdfium2` / `OpenCV`), optional corner perspective rectification, offline `docTR` word recognition, structured extraction with regex masking for card/email/phone strings, and human review in SQLite before download.

```mermaid
flowchart LR
  In["Upload, Camera, or Sample"] --> Media["Decode & Validate Bounds (8 MB / 2p)"]
  Media --> Geo["Corner Rectification (OpenCV)"]
  Geo --> OCR["Offline docTR OCR (SHA-256 Verified)"]
  OCR --> Ext["Deterministic Rules / Donut / Opt-in Ollama"]
  Ext --> Store["Masked SQLite Review vN + In-Memory Preview"]
  Store --> Out["Human Verify -> Confirmed JSON / CSV"]
```

## Results

Measured on **2026-12-03** on Windows 11 CPU (`no GPU`, Python 3.13) on 100 real receipts from `naver-clova-ix/cord-v2` (CC BY 4.0 test split, `0` crashes):

| Configuration | Region CER / WER | Full-Page CER / WER | Total (`n=95`) | Item F1 (`n=100`) | OCR / Ext / E2E p50 | Cold Start | Peak RAM |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `Tesseract.js` raw (archived baseline) | 35.60% / 59.34% | *n/a* | 18.95% (18/95) | 0.140 | *unsplit* | 717 ms | 110 MiB |
| `PaddleOCR` (PP-OCRv4) raw + Rules | 9.51% / 30.94% | 14.81% / 36.49% | 60.00% (57/95) | 0.479 | 5,134 / 0.1 / 5,134 ms | 8,681 ms | 409 MiB |
| `PaddleOCR` (PP-OCRv4) corrected + Rules | 8.90% / 30.69% | 14.09% / 36.16% | 58.95% (56/95) | 0.499 | 5,326 / 0.1 / 5,371 ms | 10,253 ms | 408 MiB |
| `docTR` (`db_resnet50`) corrected + Rules | 6.94% / 16.81% | 12.93% / 26.06% | 65.26% (62/95) | 0.511 | 2,918 / 0.1 / 2,996 ms | 10,144 ms | 1,124 MiB |
| **`docTR` (`fast_tiny`) corrected + Rules (default)** | **5.92% / 17.47%** | **20.00% / 41.78%** | **63.16% (60/95)** | **0.514** | **1,076 / 0.1 / 1,129 ms** | **8,085 ms** | **902 MiB** |
| `docTR` (`fast_tiny`) corrected + **Local `Donut`**† | 5.92% / 17.47% | 20.00% / 41.78% | **95.79% (91/95)** | **0.869** | 1,129 / 5,723 / 6,865 ms | 8,085 ms + load | 2,176 MiB |
| `docTR` (`fast_tiny`) corrected + Ollama `gemma4`‡ | 5.92% / 17.47% | 20.00% / 41.78% | 86.32% (82/95) | 0.747 | *archived* (5-doc: 9,730 / 10,539 ms) | — | 89 MiB + *daemon* |

- **Metric & split disclosures:**
  1. **Oracle region scoping vs. full page:** `Region CER/WER` evaluates only OCR tokens inside CORD `valid_line` boxes (`+12 px`), excluding unannotated headers/footers; `Full-Page CER/WER` compares every recognized token against `expectedText`.
  2. **Post-inspection CORD evaluation:** Geometry parameters were tuned after inspecting CORD validation and `cord-test-074`, so CORD test metrics are **post-inspection** rather than blind. Fresh blind mobile receipts require human capture/labeling via [`evaluation/freeze_blind.py`](evaluation/freeze_blind.py) (`blind_test` currently `n = 0`).
  3. **Denominators & parser artifacts:** On the 100 test receipts, CORD defines `95/100` totals, `41/100` tax, `9/100` discount, `100/100` line items, `37/100` corner polygons (`43.24%` geometry recall, `0.903` mean IoU), and `0/100` merchant/date labels. Two numeric IDR ground truths (`cord-test-047`, `cord-test-067`) carry a `100x` parsing artifact from `parse_cord_idr` (frozen test split left unmodified; noted cleanly in the dataset register).
  4. **In-domain Donut & archived Ollama:** †`naver-clova-ix/donut-base-finetuned-cord-v2` was fine-tuned on CORD v2 (in-domain score, not unseen receipt generalization; OCR-free raw `Donut` gets the same `95.79%` but `100%` unsupported provenance). ‡Ollama failed to start in the final Windows verification sandbox (`Unable to init instance`), so the `n=100` score and 5-receipt timing sidecar are preserved from the prior identical-weights evaluation (`gemma4:latest` uses `~9.6 GB` on disk in its separate daemon process).
- **Synthetic held-out baseline:** On 24 synthetic rendered receipts ([`evaluation/results.json`](evaluation/results.json)), corner correction lifts exact-field match from `77.78% -> 79.17%` on development (`n=12`) and `43.06% -> 51.39%` on held-out distorted templates (`n=12`).
- **Total punctuation replay:** Joining OCR tokens around a visible separator on a labeled total line raised exact totals
  from 63/97 to 64/97 on CORD validation and from 60/95 to 61/95 using the frozen CORD test OCR cache.
  The original table records the historical benchmark. Independent phone-receipt accuracy remains unverified.

## Limitations

- **CPU memory & latency:** Default `docTR fast_tiny` needs ~902 MiB peak RAM (`~1.1 s` warm CPU, `~8.1 s` cold start); `Donut` raises peak RAM to `2.18 GiB` (`~6.9 s` E2E p50), making `512 MiB` free containers unsuitable.
- **Unmeasured real merchant & date accuracy:** Neither CORD v2 (`0/100`) nor synthetic templates measure real storefront merchant/date extraction across varied camera receipts.
- **Creased thermal prints & punctuation:** Vertical folds, faint dot-matrix ink, or cropped totals can still split `88.000` into `88` (`-87,912 IDR` discrepancy); see [failure gallery](docs/evidence/failures/README.md).
- **Optional LLM caveats:** Opt-in `Ollama` requires an external daemon + `~9.6 GB` disk weights and is disabled unless explicitly enabled (`RECEIPT_LLM_ENABLED=1`; never enabled silently in demo mode).

## Project layout, verification & credits

- **Layout:** [`backend/`](backend/app.py) (FastAPI, SQLite v4 store, geometry, offline OCR/extractors) · [`web/`](web/main.tsx) (React/TypeScript UI) · [`public/`](public/receipt-ocr.model.json) (copy & locales) · [`samples/`](samples/ATTRIBUTION.md) (4 CORD samples) · [`evaluation/`](evaluation/ocr_benchmark.py) (benchmarks & blind freeze) · [`exercises/`](exercises/) (unsolved learning stubs).
- **Checks:**
  ```powershell
  .\.venv\Scripts\python.exe -m ruff check .
  .\.venv\Scripts\python.exe -m mypy backend evaluation tools
  .\.venv\Scripts\python.exe -m pytest --cov=backend
  .\.venv\Scripts\python.exe -m pip check
  .\.venv\Scripts\python.exe tools/lock_hashes.py --verify-closure backend/requirements.lock.txt backend/requirements-dev.lock.txt
  npm run lint && npm run typecheck && npm run build && npm run test:e2e
  ```
- **Docs:** [User Guide](docs/user-guide.md) · [Architecture & API](docs/architecture.md) · [Deploy Guide](docs/deploy.md) · [Dataset & Model Register](docs/dataset-register.md) · [Learning & Exercises](docs/learning.md) · [Blind Receipt Protocol](docs/receipt-protocol.md) · [Verification Checks](docs/evidence/checks.md).
- **License & attributions:** Application code is MIT ([LICENSE](LICENSE)). Bundled real samples and CORD v2 evaluation splits are from `naver-clova-ix/cord-v2` (CC BY 4.0); `docTR` weights are Apache-2.0; `Donut` weights are MIT. See [docs/dataset-register.md](docs/dataset-register.md).
