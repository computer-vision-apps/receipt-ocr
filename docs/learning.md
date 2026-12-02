# Receipt Desk Learning Guide

Seven self-contained engineering modules grounded in Receipt Desk's code and real `naver-clova-ix/cord-v2` benchmark numbers. Pair each section with the hands-on stubs in [exercises/](../exercises/).

---

## Topic 1 — Perspective Rectification, Homographies & Geometric Gating

- **Core idea:** Real smartphone photos capture receipts tilted on desks or held by hand. A `3x3` homography matrix maps 4 detected page corners to an axis-aligned rectangle, and its inverse maps OCR word boxes back onto the uncropped **Original** preview.
- **Worked numbers from the codebase:**
  - Unconstrained multi-strategy quad detection (`otsu_lab` + Canny) raised validation ROI recall from `27.5%` to `80.0%` (`0.8716` mean IoU), **yet doubled `docTR` CER from `7.22%` to `15.08%`** on the test split because aggressive 4-gon fits sliced border-clipped close-ups diagonally (`cord-validation-043`, `cord-test-074`).
  - Tightening [_sane_quad](../backend/geometry.py#L40-L60) (opposite-side tilt divergence `<= 10°`, interior sides `>= 3`, solidity `>= 0.90`), removing harsh grayscale unsharp filtering (`1.4 / -0.4`), adding `1.04x` safety margin around auto quads, and restricting deskew to consensus central text lines (`|median| >= 1.5°`, `MAD <= 1.2°`) brought frozen test CER down to **`5.92%`** (faster than `raw` `6.43%` at `815 ms` vs `1,057 ms`) with `90.29%` mean IoU on detected quads.
- **Coordinate check:** Given OCR box `[x, y, w, h]` on **Corrected**, [web/preview.tsx](../web/preview.tsx#L7-L17) solves `H * [px, py, 1]^T ~ [x, y, 1]^T` directly using the determinant of `H` (`originalToOcr`) rather than hardcoding image dimensions.
- **Code & practice:** [backend/geometry.py](../backend/geometry.py), [web/preview.tsx](../web/preview.tsx), [exercises/geometry_homography.py](../exercises/geometry_homography.py).

---

## Topic 2 — Integer Minor-Unit Money & Multi-Locale Separator Traps

- **Core idea:** Floating-point arithmetic introduces rounding drift (`8.64 * 100 != 864.0` in edge cases), and international receipts invert the roles of `,` and `.`.
- **Worked numbers from the codebase:**
  - `en-US` and `ms-MY` represent `$8.64` / `RM 8.64` as integer `864` minor units (cents/sen).
  - `de-DE` parses `"8,64"` -> `864` EUR cents while rejecting ungrouped English dots.
  - `id-ID` (`IDR`) operates with zero decimal minor units: `"45.000"`, `"45,000"`, and `"Rp 45.500"` all parse to `45000` / `45500`.
  - **Real trap observed in `cord-v2`:** Receipts `cord-test-047` (`"63,000.00"`) and `cord-test-067` (`"Total. 9.500,00"`) use three-digit thousands separators *plus* two zero cents digits. Stripping punctuation blindly produces `6,300,000` (`100x` inflation) instead of `63,000` IDR!
- **Code & practice:** [backend/domain.py](../backend/domain.py#L14-L165), [evaluation/prepare_cord.py](../evaluation/prepare_cord.py#L40-L69), [exercises/money_parsing.py](../exercises/money_parsing.py).

---

## Topic 3 — Benchmarking OCR Engines Beyond CER: Latency, RAM & Downstream Accuracy

- **Core idea:** Character Error Rate alone hides speed, memory budgets, and formatting damage on decimal/thousands tokens.
- **Worked numbers (100 frozen `cord-v2` test receipts, Windows 11 CPU):**
  - `Tesseract.js` raw: `35.60%` CER, `59.34%` WER, **`18.95%`** total exact accuracy, `1,093 ms` p50, `110 MiB` peak RSS.
  - `PaddleOCR` PP-OCRv4 (`mkldnn=False` on Windows CPU): `9.51%` CER, `60.00%` total accuracy, `4,745 ms` p50, `409 MiB` RAM.
  - `docTR` (`db_resnet50 + crnn_vgg16_bn`) raw: `8.35%` CER, `62.11%` total accuracy, `2,395 ms` p50, `1,109 MiB` RAM.
  - `docTR` (`fast_tiny + crnn_mobilenet_v3_small`) corrected: **`5.92%` CER**, **`63.16%` total accuracy**, **`815 ms` p50**, `866 MiB` RAM.
- **Why scoping matters:** Because `cord-v2` drops `store_info` and `payment_info` annotations, evaluating unfiltered OCR output against `expectedText` penalizes genuine header reads. [evaluation/ocr_benchmark.py](../evaluation/ocr_benchmark.py#L56-L80) maps predicted boxes through `inv(originalToOcr)` into `valid_line` boxes (`+12 px` padding) for apples-to-apples CER/WER.
- **Code:** [backend/ocr/doctr_engine.py](../backend/ocr/doctr_engine.py), [evaluation/ocr_benchmark.py](../evaluation/ocr_benchmark.py).

---

## Topic 4 — Rules vs Fine-Tuned End-to-End Models (`Donut`) vs Opt-In LLMs

- **Core idea:** Regex rules break on multi-line headers, `Sub Total` vs `Grand Total`, and whitespace-split totals; domain-fine-tuned vision encoders excel on layout, while general LLMs trade speed/memory for flexibility.
- **Worked numbers (same 100 `cord-v2` test receipts on `docTR-fast` corrected):**
  - **Deterministic rules (`rules-v2`):** `63.16%` total acc, `0.514` item F1, `0.1 ms` extractor latency (`815 ms` E2E).
  - **Local `Donut` (`donut-base-finetuned-cord-v2`):** **`95.79%`** total acc, **`100.0%`** tax exact, **`0.869`** item F1, `6,605 ms` extractor (`7,425 ms` E2E), `2,117 MiB` peak Python RAM.
  - **Ollama `gemma4:latest` (text schema):** `86.32%` total acc, `48.78%` tax exact, `0.747` item F1, `9,741 ms` extractor (`10,539 ms` E2E), averaging `328.2` prompt / `94.7` completion tokens via external `9.6 GB` Ollama weights.
- **Takeaway:** A compact fine-tuned receipt model beats a 10x larger general LLM on accuracy, tax, and item F1, *but* `Donut` predicts without OCR word boxes natively (`21%` of receipts carry at least one ungrounded field).
- **Code:** [backend/extractors/](../backend/extractors/__init__.py), [evaluation/extractor_benchmark.py](../evaluation/extractor_benchmark.py).

---

## Topic 5 — OCR Provenance Grounding & Prompt-Injection Defense

- **Core idea:** Never let an AI model invent receipt amounts silently or execute instructions printed inside a receipt.
- **Defense controls in [backend/extractors/llm_extractor.py](../backend/extractors/llm_extractor.py) & [base.py](../backend/extractors/base.py):**
  1. Masked OCR lines are framed inside `<untrusted_receipt_ocr>...</untrusted_receipt_ocr>`, capped at `8,000` chars, with zero tools, `temperature: 0`, explicit output cap (`<= 2,048` tokens), and zero retries.
  2. Responses must conform to `RECEIPT_JSON_SCHEMA` (`additionalProperties: false`, explicit `required` keys — needed for reliable grammar enforcement on Ollama!) and Pydantic `ConfigDict(extra="forbid")`.
  3. [reconcile_provenance](../backend/extractors/base.py#L103-L153) verifies every field and line item back against actual `docTR` OCR tokens. Any mismatch sets `"unsupported": true` on that field and renders the red badge `Unsupported in OCR (...) — verify scan` in [web/review.tsx](../web/review.tsx#L23-L35).
- **Code & practice:** [tests/test_extractors.py](../tests/test_extractors.py), [exercises/provenance_grounding.py](../exercises/provenance_grounding.py).

---

## Topic 6 — Arithmetic Reconciliation, Optimistic Revisions & Failure Debugging

- **Core idea:** Automated parsing is always an unconfirmed draft; storage invariants and human confirmation prevent silent accounting corruption.
- **Worked example (`cord-test-045` fold failure & Birch Market discrepancy):**
  - Suppose `items = [25000, 28000, 28000, 7000]` (`sum = 88000`) while OCR splits `88. 000` across a crease so `total = 88`.
  - [difference](../backend/domain.py#L222-L227) computes `88 - (88000 + 0 - 0) = -87912` IDR (`total_discrepancy`), refusing confirmation unless the user either fixes `total` or checks `acceptDiscrepancy`.
  - [Store.review](../backend/store.py#L184-L210) verifies `row["version"] == edits.version` inside `BEGIN IMMEDIATE`, returning `409 version_conflict` if another tab already saved `version + 1`.
  - Exports compute CSV cells through `csv_cell()` prefixing `'`, disabling spreadsheet injection from receipt merchant names (`=HYPERLINK(...)`).
- **Code & practice:** [backend/store.py](../backend/store.py), [exercises/debug_cord_failure.py](../exercises/debug_cord_failure.py).

---

## Topic 7 — Exposing ML Apps Safely: Demo Mode, Rate Limits & Containers

- **Core idea:** Exposing an image/ML service on `0.0.0.0` introduces upload floods, resource exhaustion, stale private uploads, and host/CSRF spoofing.
- **Worked stack in Receipt Desk:**
  - Startup check in [backend/serve.py](../backend/serve.py): non-localhost binding raises `RuntimeError` unless `RECEIPT_MODE=demo`.
  - Pre-decode [RateLimiter](../backend/app.py#L43-L68) checks `client_ip` **before** reading bytes, returning `429 Retry-After` and ignoring `X-Forwarded-For` unless `RECEIPT_TRUST_PROXY=1`.
  - Streamed cap (`8 MB` / `12 s`), single-job `asyncio.Lock` concurrency gate, isolated decode worker (`cv2.setNumThreads(1)` + POSIX `RLIMIT_CPU=20s`), short `<= 30 min` demo TTL, and `DELETE /api/v1/session`.
  - Multi-stage non-root `Dockerfile` (`UID 10001`), CPU lockfile hashes, and Compose memory/CPU caps (`2 GiB` / `2 CPU` sized from `866 MiB` measured `docTR` RSS).
- **Code:** [backend/app.py](../backend/app.py), [Dockerfile](../Dockerfile), [docs/deploy.md](deploy.md).
