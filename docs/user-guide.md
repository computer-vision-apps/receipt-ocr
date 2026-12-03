# Receipt Desk User Guide

Receipt Desk runs locally in your browser against a local FastAPI backend (or in isolated sample-only public demo mode) so you can turn receipt images and short PDFs into human-verified JSON or CSV.

## Contents

1. [Import receipts or take camera photos](#1-import-receipts-or-take-camera-photos)
2. [Load built-in synthetic and real CORD samples](#2-load-built-in-synthetic-and-real-cord-samples)
3. [Local model warmup & readiness status](#3-local-model-warmup--readiness-status)
4. [Inspect evidence & adjust perspective corners](#4-inspect-evidence--adjust-perspective-corners)
5. [Review fields, provenance badges & arithmetic discrepancies](#5-review-fields-provenance-badges--arithmetic-discrepancies)
6. [Choose receipt format (locale) & extractor](#6-choose-receipt-format-locale--extractor)
7. [Confirm, export JSON/CSV & recover or delete](#7-confirm-export-jsoncsv--recover-or-delete)
8. [Public sample-only demo mode & visitor isolation](#8-public-sample-only-demo-mode--visitor-isolation)

---

## 1. Import receipts or take camera photos

**What it does:** Uploads a JPEG, PNG, static WebP, or 1–2 page PDF receipt (up to 8 MB), strips EXIF metadata, rasterizes PDF pages locally, and starts background OCR extraction.

**When to use it:** Whenever you want to digitize your own redacted receipt scan or mobile camera photo in a local workspace (`RECEIPT_MODE=local`).

**How to use it:**
1. Under **Source document**, select **Choose a receipt** (or **Take photo with camera** on mobile/tablet browsers with camera access).
2. Choose the matching **Receipt format** (for decimal/thousands parsing) and **Field extractor**.
3. Click **Import receipt**.

**What you see:**
Before importing, the right pane displays the empty workspace prompt while intake controls sit on the left:

![Empty local Receipt Desk workspace ready for import](evidence/ui/workspace-empty.png)

While processing runs, the workspace shows `Reading your receipt`; once finished, the receipt appears in **Recent receipts** and opens in the **Receipt evidence** and **Review fields** panels. Rejected files display a clear message such as `Choose a file no larger than 8 MB.` (`413`), `Choose a PDF with one or two pages.` (`page_limit`), or `The file is corrupt, encrypted or unreadable. Try another copy.` (`corrupt_input`).

**How it works:** Streams and validates size bounds before decode in [`backend/app.py`](../backend/app.py), decodes images and PDFs cleanly in [`backend/media.py`](../backend/media.py), and processes asynchronously inside [`backend/application.py`](../backend/application.py).

**Limits:** Enforces a strict `8 MB` upload cap, `2` PDF pages maximum, `32–5000 px` side bounds (`6,000,000 px` area max), animated WebP rejection, and a `20 s` CPU timeout (`RECEIPT_JOB_CPU_SECONDS`). Raw uploads are disabled by default in public demo mode unless explicitly enabled.

---

## 2. Load built-in synthetic and real CORD samples

**What it does:** Submits a bundled server-side synthetic receipt (`grocer-01.jpg`) or one of four bundled real `CORD v2` samples (`cord-bakery-01`, `cord-cafe-02`, `cord-mart-03`, `cord-crease-04`) through the full pipeline without uploading files from your device.

**When to use it:** When evaluating OCR behavior across clean print, angled desk photos, faint dot-matrix paper, and paper-creased receipts—or when using public sample-only demo mode where file uploads are turned off.

**How to use it:**
1. For the synthetic US grocery slip, click **Try a synthetic receipt** (automatically uses `en-US` formatting).
2. For real examples, choose an item under **Real receipt sample (CORD v2)** (for example, **Creased paper with split total (Indonesian cafe · IDR)**) and click **Load CORD sample** (sets `id-ID` automatically).

**What you see:**
Within ~1–2 seconds on CPU, the selected sample opens side-by-side with recognized OCR boxes, word confidences, and pre-populated line items ready for review:

![Loaded CORD sample showing image evidence and extracted fields](evidence/ui/crease-discrepancy.png)

**How it works:** Browser posts `POST /api/v1/documents?sample=<id>` so [`backend/app.py`](../backend/app.py) loads the bundled verified fixture from [`samples/`](../samples/ATTRIBUTION.md) and runs the same [`backend/pipeline.py`](../backend/pipeline.py) path as user uploads.

**Limits:** Bundled samples are demonstration assets (CORD samples are IDR Indonesian receipts with publisher PII blurs). They test the workspace pipeline cleanly but do not represent arbitrary store layouts or non-receipt documents.

---

## 3. Local model warmup & readiness status

**What it does:** Verifies that pinned `docTR` (and optional `Donut`) weights exist on disk with valid SHA-256 checksums before accepting OCR jobs, and disables intake gracefully if weights are absent or tampered.

**When to use it:** On first local setup (`python -m backend.warmup`), before offline container runs, or when troubleshooting `503` readiness errors.

**How to use it:**
1. Run `python -m backend.warmup` once with network access to download and SHA-256-verify the default `docTR` checkpoints (~63 MB), or add `--include-donut` (~810 MB).
2. Run `python -m backend.warmup --check` to verify local checksums offline, or query `GET /health/ready` (`200` when ready, `503` otherwise).

**What you see:**
If local OCR weights have not been warmed yet, the workspace stays responsive, displays an inline diagnostic alert (`Status: missing_weights. Run python -m backend.warmup...`), and disables the import and sample buttons until weights are ready:

![Receipt Desk alert banner when local OCR weights are missing](evidence/ui/missing-models.png)

If weights are corrupted on disk, API requests fail explicitly with `503 ocr_model_corrupt` (or `422 donut_model_corrupt` when selecting `Donut`).

**How it works:** [`backend/model_assets.py`](../backend/model_assets.py) stores exact byte sizes and 64-character SHA-256 digests and verifies caches strictly offline during [`DoctrOcrEngine.warmup`](../backend/ocr/doctr_engine.py) and [`DonutExtractor.warmup`](../backend/extractors/donut_extractor.py). CLI entry point is [`backend/warmup.py`](../backend/warmup.py).

**Limits:** Verification checks pinned files in `DOCTR_CACHE_DIR` / `HF_HOME`; runtime inference intentionally sets offline-only flags and refuses to auto-download weights on request paths.

---

## 4. Inspect evidence & adjust perspective corners

**What it does:** Renders both the **Original** image and the automatically **Corrected** top-down scan on an interactive canvas, overlays detected OCR word polygons, and lets you drag or keyboard-nudge the 4 document corners to re-run OCR.

**When to use it:** When dark desk borders, slanted camera angles, or rounded paper corners clip edge amounts or confuse automatic quadrilateral detection.

**How to use it:**
1. Toggle between **Original** and **Corrected** in **Receipt evidence** to compare crops.
2. Click **Adjust corners** to reveal the 4 draggable corner handles (`Top-left`, `Top-right`, `Bottom-right`, `Bottom-left`).
3. Drag with a mouse/touch pointer or tab to a handle and press arrow keys (`Shift + Arrow` for larger steps).
4. Click **Apply corners and re-read** to re-warp and re-extract fields, or **Cancel** to leave the scan untouched.

**What you see:**
A violet polygon connects the four active corner handles directly over the **Original** image alongside instructions and **Apply corners and re-read** / **Cancel** buttons:

![Interactive four-corner adjustment overlay on the original receipt photo](evidence/ui/corner-editor.png)

**How it works:** [`web/preview.tsx`](../web/preview.tsx) converts screen handle coordinates to image pixels and posts `POST /api/v1/documents/{id}/corners` to [`backend/geometry.py`](../backend/geometry.py) (`warp_quad` + perspective transform) and [`backend/pipeline.py`](../backend/pipeline.py).

**Limits:** Original images are held briefly in bounded memory previews (`15–30 min` TTL, 3 slots local / 12 slots demo). Once a preview expires (`previewGone`), OCR tokens remain reviewable, but re-warping requires re-importing the receipt (`409 preview_unavailable`).

---

## 5. Review fields, provenance badges & arithmetic discrepancies

**What it does:** Displays extracted merchant, date, tax, discount, printed total, and line items alongside clickable OCR word-match badges, highlights unsupported fields, and flags arithmetic mismatches between line items and the printed total.

**When to use it:** On every receipt before export—especially on creased or faded thermal paper where a digit drop (e.g., `88.000` read as `88.00` -> `88` IDR) causes a large arithmetic error.

**How to use it:**
1. Click any field or OCR badge (`OCR 88.00 · 56.4%`) to highlight matching token boxes in the canvas; expand **OCR words and positions** to inspect every raw token.
2. When an amber warning (`Check the extracted values`) reports a discrepancy such as `87912 IDR`, verify the printed total against the **Corrected** scan and type the true value (e.g., `88000`).
3. Edit, add, or remove line items, or click **Discard unsaved edits** to restore the last saved values cleanly.

**What you see:**
Unsupported model outputs display an explicit purple warning chip (`Unsupported in OCR (...) — verify scan`), and arithmetic mismatches block saving unless fixed or explicitly accepted via **I verified the printed receipt and accept the remaining arithmetic discrepancy.**

**How it works:** [`backend/extractors/base.py`](../backend/extractors/base.py) reconciles extracted numbers/strings against normalized OCR tokens for substring/token-ID provenance, [`backend/domain.py`](../backend/domain.py) computes minor-unit arithmetic `differenceMinor`, and [`web/review.tsx`](../web/review.tsx) enforces confirmation and discrepancy checkboxes before `PATCH /api/v1/documents/{id}/review`.

**Limits:** OCR provenance uses text-matching heuristics over recognized tokens, so if `docTR` misses a faint word completely, deterministic rules omit the value while `Donut` or `Ollama` may output an ungrounded candidate marked as unsupported (`~21%` of `Donut` predictions on CORD test).

---

## 6. Choose receipt format (locale) & extractor

**What it does:** Lets you select how decimals and thousands separators are parsed (`en-US`, `de-DE`, `id-ID`, `ms-MY`) and switches between deterministic rules, local `Donut` VLM extraction, and opt-in local `Ollama` LLM extraction.

**When to use it:** Choose the locale matching the printed receipt (`8.64` vs `8,64` vs `Rp 45.000` vs `RM 12.50`) so amounts map accurately to minor integer units. Switch extractors when deterministic line matching fails on noisy layouts (`Donut` or opt-in `Ollama`).

**How to use it:**
1. Pick the receipt currency/number locale in **Receipt format**.
2. Pick **Deterministic rules (local)** (always ready once `docTR` is warmed), **Donut receipt model (local)** (ready after `--include-donut`), or **Local LLM extractor (opt-in)** (enabled when `RECEIPT_LLM_ENABLED=1` and Ollama is reachable locally).

**What you see:**
The header pill (`Method: deterministic`, `Method: donut`, or `Method: llm`) records which extractor proposed the initial values. Selecting an unwarmed or disabled extractor disables selection with inline setup guidance (`donutNeedsWarmup` or `llm_disabled`).

**How it works:** Locale currency/separator parsing runs in [`backend/domain.py`](../backend/domain.py); extractor adapters live in [`backend/extractors/deterministic.py`](../backend/extractors/deterministic.py), [`donut_extractor.py`](../backend/extractors/donut_extractor.py), and [`llm_extractor.py`](../backend/extractors/llm_extractor.py).

**Limits:** `Donut` (`2.18 GiB` RAM, `~5.7 s` extractor median on CPU) was trained on CORD Indonesian receipts and does not guarantee equivalent generalization on unseen retail layouts; `Ollama` requires an external local daemon (`~9.6 GB` `gemma4` weights on disk) and is blocked from public demo mode by default.

---

## 7. Confirm, export JSON/CSV & recover or delete

**What it does:** Saves optimistic-locked review revisions to SQLite (`Saved review v1`), unlocks verified JSON and formula-safe CSV downloads, reloads saved reviews across refreshes, and lets you permanently delete individual receipts.

**When to use it:** After verifying every extracted field against the image evidence, or when removing sensitive/test records from the workspace.

**How to use it:**
1. Check **I verified the printed total and reviewed these fields.** (plus discrepancy acceptance if any non-zero difference remains).
2. Click **Confirm and save**, then click **Download JSON** or **Download CSV**.
3. To remove a receipt, click **Delete receipt** and confirm **Delete receipt permanently** (or **Cancel** to abort safely).

**What you see:**
A green confirmation banner appears (`Review saved. JSON and CSV are ready to download.`), the version chip updates (`Saved review v1`), and **Download JSON** / **Download CSV** unlock at both desktop (`1440 px`) and mobile (`320 px`) widths with zero horizontal overflow:

![Confirmed review state on desktop showing unlocked JSON and CSV buttons](evidence/ui/workspace-desktop.png)

![Mobile 320 px confirmed review actions and export layout](evidence/ui/workspace-mobile.png)

**How it works:** Optimistic concurrency checks (`version`), masking (`mask()`), and formula-injection escaping (`csv_cell`) run in [`backend/application.py`](../backend/application.py) and [`backend/store.py`](../backend/store.py).

**Limits:** Exports remain locked (`409 confirmation_required`) while a receipt is unconfirmed. Re-editing corners (`Adjust corners`) resets review confirmation until the new OCR pass is confirmed again. Local records expire automatically after `24 hours`.

---

## 8. Public sample-only demo mode & visitor isolation

**What it does:** Runs Receipt Desk with an explicit public-demo banner, restricts intake to bundled safe samples by default (`RECEIPT_DEMO_UPLOADS_ENABLED=0`), isolates every visitor's receipts and previews via signed `HttpOnly` cookies, limits requests per IP, and purges state every `<= 30 minutes`.

**When to use it:** When hosting Receipt Desk on a shared server or Docker container for visitors to explore safely without cross-visitor leakage or arbitrary file uploads.

**How to use it:**
1. Start the server with `RECEIPT_MODE=demo` (default inside `Dockerfile` / `compose.yaml`).
2. Visitors browse bundled synthetic and `CORD v2` samples cleanly inside isolated browser workspaces and can click **Delete demo data** (`DELETE /api/v1/session`) at any time to wipe only their own session's receipts and previews.

**What you see:**
An amber demo warning banner with a **Delete demo data** action replaces the local badge, and raw file upload controls are hidden and replaced by an explanatory notice:

![Public sample-only demo workspace with visitor isolation notice and clear button](evidence/ui/demo-mode.png)

Clearing data deletes only that visitor's records (`All temporary demo data was deleted.`), leaving other visitors' workspaces and image previews untouched.

**How it works:** [`backend/app.py`](../backend/app.py) mints HMAC-SHA256-signed `receipt_demo_session` (`HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS) cookies, rejects duplicate or tampered cookies (`403 invalid_session`), and scopes all queries, memory previews, and `DELETE /api/v1/session` calls in [`backend/store.py`](../backend/store.py) by `owner`.

**Limits:** Set a stable `RECEIPT_SESSION_SECRET` across restarts/workers, or existing visitor cookies invalidate cleanly on restart (`403 invalid_session`, resolved by page reload). If public uploads are explicitly enabled via `RECEIPT_DEMO_UPLOADS_ENABLED=1`, keep `8 MB` / rate-limit bounds and `RECEIPT_TRUST_PROXY=1` configured only behind a trusted reverse proxy.
