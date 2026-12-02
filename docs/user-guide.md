# Receipt Desk User Guide

This guide documents every user-facing feature in Receipt Desk with exact controls, failure modes, and verification checks.

---

## 1. Uploading or Capturing a Receipt

- **What it does:** Imports a receipt image or PDF (up to 8 MB, max 2 pages), validates file headers and pixel limits (`32 px` to `5,000 px` per side, `<= 6 MP`), detects page edges, runs local `docTR` OCR, and prepares side-by-side Original and Corrected views.
- **When to use it:** Every time you start reviewing a new paper receipt photo, flatbed scan, PDF invoice, or bundled sample.
- **Exact trigger / UI control:**
  - **File upload:** Select a file via **Choose a receipt** (`#receipt-file`), pick format and extractor, and click **Import receipt**.
  - **Mobile rear camera:** Tap **Take photo with camera** (`#receipt-camera`), capture the receipt, verify the **Selected: ...** filename preview, and click **Import receipt**.
  - **Bundled samples:** Click **Try a synthetic receipt** (synthetic US receipt) or choose an option under **Real receipt sample (CORD v2)** and click **Load CORD sample** (Indonesian CC BY 4.0 photos).
- **Expected result:** Status moves from **Reading your receipt** to **Needs review**, displaying the corrected page beside editable fields and clickable **OCR ...%** evidence badges.
- **Common mistakes / failure states:**
  - Selecting a file over 8 MB or a PDF with 3+ pages returns **Choose a file no larger than 8 MB** / **Choose a PDF with one or two pages**.
  - Leaving all files unselected keeps **Import receipt** disabled.
  - Uploading unredacted receipts exposes personal details in previews/tokens; follow [docs/receipt-protocol.md](receipt-protocol.md).
- **How to verify it worked:** Confirm the workspace displays **Receipt evidence** with the page rendered, clickable **OCR words and positions**, and an entry in **Recent receipts**.

---

## 2. Inspecting Evidence and Adjusting Page Corners Manually

- **What it does:** Displays the auto-detected page quad on the **Original** view and lets you drag or keyboard-nudge all four corners to re-crop, re-warp, and re-run OCR cleanly from memory.
- **When to use it:** Whenever automatic corner detection missed an angled/desk receipt or trimmed near printed text.
- **Exact trigger / UI control:**
  1. In **Receipt evidence**, click **Adjust corners** (automatically switches to **Original** view).
  2. Drag the four circular corner handles with mouse/touch, or focus each handle (**Top-left corner**, **Top-right corner**, **Bottom-right corner**, **Bottom-left corner**) and move it with the **Arrow** keys (`Shift + Arrow` for 30 px steps).
  3. Click **Apply corners and re-read** (`POST /api/v1/documents/{id}/corners`) or **Cancel**.
- **Expected result:** The backend warps your exact quadrilateral, updates the **Corrected** view, re-runs OCR and field extraction, and refreshes the editable review form.
- **Common mistakes / failure states:**
  - Crossing or collapsing corners returns **Arrange four distinct outer corners before applying** (`422 invalid_corners`).
  - Waiting longer than the 15-minute memory preview window clears raw page previews (**The original image preview expired...**); re-import the file to adjust corners.
  - Leaving unsaved edits locks **Adjust corners** until you save or discard edits.
- **How to verify it worked:** Switch to **Corrected** to confirm the page matches your selected corners cleanly, and check that **OCR words and positions** reflects the cropped text.

---

## 3. Selecting Receipt Number and Currency Format

- **What it does:** Configures strict integer minor-unit money parsing, tax/discount keywords, and localized input validation (`USD`, `EUR`, `IDR`, `MYR`).
- **When to use it:** Always set this before clicking **Import receipt** when switching between US dot decimals (`8.64`), German comma decimals (`8,64`), Indonesian whole-Rupiah separators (`45.000` / `Rp 45,000`), or Malaysian Ringgit (`RM 12.50`).
- **Exact trigger / UI control:** Select the matching locale in **Receipt format** (`#locale`) before upload.
- **Expected result:** Extracted proposals and review form fields parse exact integers without floating-point rounding (`id-ID` treats Rupiah as whole units; `en-US`, `de-DE`, and `ms-MY` store exact cents/sen).
- **Common mistakes / failure states:**
  - Importing an Indonesian receipt (`45.000`) under `en-US` interprets `.000` as three decimals or fails validation.
  - Entering malformed amounts during review returns **Enter a valid amount matching the selected receipt format** (`invalid_money`).
- **How to verify it worked:** Check the **Printed total** input and arithmetic discrepancy banner currency unit (`USD`, `EUR`, `IDR`, or `MYR`).

---

## 4. Choosing an Extraction Method

- **What it does:** Routes OCR output (and image pixels, where applicable) to one of three extractors, then maps every predicted value back to `docTR` OCR tokens to flag unsupported guesses.
- **When to use it:**
  - **Deterministic rules (local):** Fastest default (~0.8 s E2E) when receipts follow clean label layouts.
  - **Donut receipt model (local):** Higher accuracy on curved, noisy, or non-standard layouts (~7.4 s on CPU).
  - **Local LLM extractor (opt-in):** Enabled only when `RECEIPT_LLM_ENABLED=1` (e.g. local Ollama `gemma4:latest`).
- **Exact trigger / UI control:** Choose an enabled option from **Field extractor** (`#extractor`) before clicking **Import receipt**.
- **Expected result:** **Review fields** shows a **Method: ...** tag in the header. Any extracted field not matched to recognized OCR words displays **Unsupported in OCR (...) — verify scan** with a rose badge and triggers the unsupported-fields warning.
- **Common mistakes / failure states:**
  - Selecting **Local LLM extractor** without `RECEIPT_LLM_ENABLED=1` and a running Ollama daemon is disabled in the UI (or returns `422 llm_disabled` / `llm_unavailable`).
  - Relying blindly on unhighlighted **Unsupported in OCR** values risks accepting a hallucination; verify against the **Original** image first.
- **How to verify it worked:** Confirm the **Method:** chip displays your chosen extractor and verify all **OCR ...%** or **Unsupported in OCR** badges beside each field.

---

## 5. Verifying Fields, OCR Provenance, and Discrepancies

- **What it does:** Lets you inspect token boxes, edit any field or line item, catch `items + tax - discount != total` mismatches, and commit an audited review revision.
- **When to use it:** Before exporting any receipt data. Receipt Desk never auto-confirms extracted totals.
- **Exact trigger / UI control:**
  1. Click any **OCR ...%** chip under a field or expand **OCR words and positions** to highlight that token box on the scan canvas.
  2. Edit **Merchant**, **Receipt date**, **Tax**, **Discount**, **Printed total**, or line items (**Add line item** / **×**).
  3. Check **I verified the printed total and reviewed these fields**. If an arithmetic difference remains, also check **I verified the printed receipt and accept the remaining arithmetic discrepancy**.
  4. Click **Confirm and save** (`PATCH /api/v1/documents/{id}/review`).
- **Expected result:** The header updates to **Saved review v1** (incrementing cleanly on later edits), status becomes **Confirmed**, and **Download JSON** / **Download CSV** unlock.
- **Common mistakes / failure states:**
  - Trying to save with an unacknowledged discrepancy triggers `422 discrepancy_confirmation_required` and focuses an inline alert.
  - Editing the same document from two tabs increments the expected version, returning `409 version_conflict`; click **Reload latest saved version**.
  - Changing any field after saving locks exports again until re-confirmed.
- **How to verify it worked:** Confirm **Saved review v1** appears beside **Review fields** and **Download JSON** / **Download CSV** links become active.

---

## 6. Exporting Records and Clearing Data

- **What it does:** Exports confirmed, formula-safe structured values (`JSON` or `CSV`) or permanently deletes records from the local/demo workspace.
- **When to use it:** After confirming the review (export) or when finished inspecting receipts (delete / end demo session).
- **Exact trigger / UI control:**
  - **Export:** Click **Download JSON** or **Download CSV** under **Export**.
  - **Delete one receipt:** Click **Delete receipt**, then **Delete receipt permanently**.
  - **End public demo session:** When running in `demo` mode, click **Delete demo data** inside the yellow notice banner (`DELETE /api/v1/session`).
- **Expected result:** Downloads omit raw OCR text, source file hashes, and image bytes; text cells beginning with `=`, `+`, `-`, or `@` are prefixed with `'` in CSV. Deletion cascades through all database tables and memory caches (`404` thereafter).
- **Common mistakes / failure states:**
  - Requesting `/export` directly before **Confirm and save** returns `409 confirmation_required`.
- **How to verify it worked:** Open the downloaded JSON/CSV to verify `reviewVersion` and `totalMinor`, and confirm deleted receipts vanish from **Recent receipts**.
