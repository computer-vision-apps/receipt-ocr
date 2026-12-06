# Receipt Desk Architecture

## Overview

Receipt Desk is a modular monolith combining a FastAPI backend ([`backend/app.py`](../backend/app.py)) and a static React + TypeScript workspace ([`web/main.tsx`](../web/main.tsx)) backed by SQLite, bounded in-memory PNG previews, OpenCV corner rectification, and strictly offline SHA-256-verified OCR/VLM inference.

```mermaid
flowchart LR
  UI["React / TypeScript SPA (web/)"] -->|Same-origin fetch + X-Receipt-Client| API["FastAPI Boundary (backend/app.py)"]
  API --> Media["Media Decoder (Pillow / pypdfium2 / OpenCV)"]
  API --> Service["Application Coordinator (backend/application.py)"]
  Service --> Pipe["OCR Pipeline (backend/pipeline.py)"]
  Pipe --> Geo["Perspective Rectifier (backend/geometry.py)"]
  Pipe --> OCR["Offline docTR Engine (backend/ocr/doctr_engine.py)"]
  Service --> Ext["Extractors: Rules / Donut / Opt-in Ollama"]
  Service --> Store["SQLite v3 Store (backend/store.py)"]
  Service --> Previews["In-Memory Preview Cache (Visitor-Scoped)"]
```

## Components

| Component | Path | Responsibility |
| --- | --- | --- |
| HTTP API & Security Boundary | [`backend/app.py`](../backend/app.py) | Host/Origin/Fetch-Site/CSRF header checks, HMAC demo cookies, streaming bounds (`8 MB`), rate limiter, `/health/live`, `/health/ready`, `/api/v1/*` |
| Application Service | [`backend/application.py`](../backend/application.py) | Single-job admission semaphore, background processing, per-visitor preview cache (`original` / `corrected`), PII masking, formula-safe CSV/JSON export |
| Persistence Store | [`backend/store.py`](../backend/store.py), [`backend/schema.sql`](../backend/schema.sql) | SQLite `user_version = 3`, v1->v2->v3 schema migrations, `owner`-scoped queries, `40`-version optimistic locking, TTL expiration |
| Media & Geometry | [`backend/media.py`](../backend/media.py), [`backend/geometry.py`](../backend/geometry.py) | JPEG/PNG/static-WebP & 1–2 page PDF rasterization (`pypdfium2`, `6M px` cap, animated WebP rejected), quad detection, `warp_quad` rectification |
| Domain & Rules Parser | [`backend/domain.py`](../backend/domain.py) | Locale fixed-point money parsing (`en-US`, `de-DE`, `id-ID`, `ms-MY`), heuristic total/tax/discount/item parsing, minor-unit arithmetic check |
| Asset Manifest & Warmup | [`backend/model_assets.py`](../backend/model_assets.py), [`backend/warmup.py`](../backend/warmup.py) | Pinned model byte sizes + 64-char SHA-256 verification (`fast_tiny`, `crnn_mobilenet_v3_small`, `db_resnet50`, `crnn_vgg16_bn`, `Donut`) |
| OCR & Extractors | [`backend/ocr/doctr_engine.py`](../backend/ocr/doctr_engine.py), [`backend/extractors/`](../backend/extractors/__init__.py) | Offline `docTR` loading, deterministic extractor, offline `Donut` VLM, opt-in local `Ollama` / `openai_compatible` extractor + OCR token reconciliation |
| Web Frontend | [`web/`](../web/main.tsx), [`public/receipt-ocr.model.json`](../public/receipt-ocr.model.json) | Model-driven localized copy, missing-weight & demo banners, interactive 4-corner canvas editor, review validation & downloads |
| Benchmarks & Freeze | [`evaluation/`](../evaluation/ocr_benchmark.py) | CORD v2 preparation (`prepare_cord.py`), OCR/extractor/geometry/synthetic benchmarks, blind-set SHA-256 freeze (`freeze_blind.py`); the checks both blind scorers share (`blind_scoring.py`): freeze-bound OCR cache, merge identity, protected output paths, paired report/rows publication |

## Data Flow

1. **Intake:** `POST /api/v1/documents` checks readiness (`/health/ready` parity), rate limits (in `demo` mode), and single-flight admission, then either loads a bundled sample (`?sample=...`) or streams at most `8 MB` into memory (`timeout = 12 s`), creates a `processing` row scoped to `owner`, and schedules async processing.
2. **Decode & Rectify:** `backend/media.py` decodes up to 2 pages with EXIF orientation applied and strips EXIF bytes; `backend/geometry.py` finds a receipt quadrilateral (or falls back gracefully) and warps to top-down RGB PNGs.
3. **OCR & Extraction:** `DoctrOcrEngine` runs `pretrained=False` offline weights (with FAST reparameterization) under `RECEIPT_JOB_CPU_SECONDS` (`20 s` default); selected extractor (`deterministic`, `donut`, or opt-in `llm`) returns structured values, reconciled against OCR token IDs/confidences (`backend/extractors/base.py`) and PII-masked before DB write.
4. **Human Review & Export:** Only `confirmed` documents (matching latest `version` and explicitly resolving or accepting any `differenceMinor`) unlock `GET /api/v1/documents/{id}/export?format=json|csv`.

## API Reference

Write endpoints (`POST`, `PATCH`, `DELETE`) under `/api/v1/` require `X-Receipt-Client: 1` plus same-origin `Origin` and `Sec-Fetch-Site`. All responses carry `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and strict `CSP`.

| Endpoint | Purpose & Statuses | Example Request / Response |
| --- | --- | --- |
| `GET /health/live` | Liveness probe (`200`) | `{"app":"receipt-ocr","mode":"local","status":"ok"}` |
| `GET /health/ready` | SHA-256 asset readiness (`200` / `503`) | `{"app":"receipt-ocr","mode":"local","status":"not_ready","ocr":{"ready":false,"status":"missing_weights",...},"extractors":...}` |
| `GET /api/v1/capabilities` | OCR/extractor state, mode, TTL, samples (`200`) | `{"mode":"demo","demoUploadsEnabled":false,"demoTtlSeconds":1800,"llmEnabled":false,"demoSamples":[{"id":"cord-crease-04","locale":"id-ID"}],...}` |
| `POST /api/v1/documents` | Start scan from raw body or `?sample=<id>` (`202`, `403 uploads_disabled`, `413 upload_limit`, `422 invalid_sample\|donut_model_*`, `429 busy\|rate_limited`, `503 ocr_model_*`) | `POST /api/v1/documents?sample=cord-crease-04&locale=id-ID` -> `{"documentId":"...","status":"processing"}` |
| `GET /api/v1/documents` | List active non-expired receipts for visitor `owner` (`200`) | `{"documents":[{"documentId":"...","status":"needs_review","version":0,"merchant":"XXI",...}]}` |
| `GET /api/v1/documents/{id}` | Full receipt detail, `proposal`, `tokens`, `pages`, `review`, `previewAvailable` (`200` / `404`) | `{"documentId":"...","currency":"IDR","proposal":{"values":{"total":88,...},"differenceMinor":-87912},...}` |
| `GET /api/v1/documents/{id}/pages/{page}/{view}` | Decoded `original` or `corrected` PNG preview (`200` / `404 preview_unavailable`) | `Content-Type: image/png` |
| `POST /api/v1/documents/{id}/corners` | Re-warp page 0 with manual `[[x,y],...]` quad and re-run OCR (`200` / `409` / `422`) | Body: `{"corners":[[40,30],[820,40],[830,1240],[35,1230]]}` -> updated document JSON |
| `PATCH /api/v1/documents/{id}/review` | Save optimistic-locked human corrections (`200`, `409 version_conflict`, `422`) | Body: `{"version":0,"merchant":"XXI","tax":"","discount":"","total":"88000","items":[...],"confirmed":true}` |
| `GET /api/v1/documents/{id}/export` | Download confirmed JSON (`schemaVersion: 1`) or CSV (`format=json\|csv`, `200` / `409 confirmation_required`) | `{"schemaVersion":1,"reviewVersion":1,"currency":"IDR","totalMinor":88000,"differenceMinor":0,...}` |
| `DELETE /api/v1/documents/{id}` | Delete one visitor-owned receipt (`204` / `404`) | Empty `204` |
| `DELETE /api/v1/session` | Demo-mode only: clear current visitor's receipts & previews (`204` / `404` in `local`) | Empty `204` |

## Data Model

SQLite schema ([`backend/schema.sql`](../backend/schema.sql), `PRAGMA user_version = 3`, `PRAGMA foreign_keys = ON`, `PRAGMA secure_delete = ON`):

- **`documents`**: `id (PK)`, `owner` (`1..64` chars), `source_hash`, `locale` (`en-US|de-DE|id-ID|ms-MY`), `status` (`processing|needs_review|confirmed|failed`), `created_at`, `expires_at`, `version` (`0..40`), `error_code`. Indexed on `(expires_at)` and `(owner, expires_at)`.
- **`ocr_runs`**: `document_id (FK CASCADE)`, `engine_version`, `preprocessing_version`, `latency_ms`, `pages` JSON, `tokens` JSON.
- **`extracted_fields`**: `document_id (FK CASCADE)`, `proposal` JSON.
- **`user_corrections`**: `(document_id FK CASCADE, version)` composite PK, `actor` (`1..64` chars), `reviewed_at`, `values_json`, `difference_minor`, `accepted_discrepancy (0|1)`.

Upgrades from `user_version = 1` or `2` preserve existing rows and widen `owner`/`actor` constraints to support per-visitor session isolation while enforcing `40` active docs per `owner` and `400` total docs across demo visitors.

## Benchmark Methodology & Results

Re-run on **2026-12-03** on Windows 11 CPU (`no GPU`, Python 3.13) on `naver-clova-ix/cord-v2` `test` (`n=100`, `0` crashes) with explicit timing breakdowns (`prep`, `ocr`, `ext`, `e2e`) and dual CER/WER reporting (`oracle region-scoped` vs. `unfiltered full-page`):

| Pipeline (`n = 100` CORD test) | Region CER / WER | Full-Page CER / WER | Total (`n=95`) | Tax (`n=41`) | Disc (`n=9`) | Item F1 (`n=100`) | Prep / OCR / Ext / E2E p50 (ms) | Cold Start (ms) | Peak RAM |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `docTR` (`fast_tiny`) raw + Rules | 6.43% / 17.14% | 20.50% / 41.78% | 62.11% (59) | 53.66% (22) | 22.22% (2) | 0.482 | 0.2 / 1,062.4 / 0.2 / 1,062.7 | 8,685 | 901 MiB |
| `docTR` (`fast_tiny`) corrected + Rules | **5.92% / 17.47%** | 20.00% / 41.78% | 63.16% (60) | 53.66% (22) | 22.22% (2) | **0.514** | 53.8 / 1,076.2 / 0.1 / 1,129.2 | **8,085** | 902 MiB |
| `docTR` (`db_resnet50`) raw + Rules | 8.35% / 17.81% | 14.55% / 27.65% | 62.11% (59) | 56.10% (23) | 11.11% (1) | 0.493 | 0.2 / 2,535.7 / 0.2 / 2,536.2 | 10,186 | 1,109 MiB |
| `docTR` (`db_resnet50`) corrected + Rules | 6.94% / 16.81% | **12.93% / 26.06%** | **65.26% (62)** | **58.54% (24)** | 22.22% (2) | 0.511 | 63.5 / 2,917.6 / 0.1 / 2,995.7 | 10,144 | 1,124 MiB |
| `PaddleOCR` (`PP-OCRv4`) raw + Rules | 9.51% / 30.94% | 14.81% / 36.49% | 60.00% (57) | 58.54% (24) | 22.22% (2) | 0.479 | 0.2 / 5,133.7 / 0.1 / 5,134.0 | 8,681 | **409 MiB** |
| `PaddleOCR` (`PP-OCRv4`) corrected + Rules | 8.90% / 30.69% | 14.09% / 36.16% | 58.95% (56) | 56.10% (23) | 22.22% (2) | 0.499 | 52.8 / 5,326.4 / 0.1 / 5,371.1 | 10,253 | **408 MiB** |
| `Donut` (OCR-free, CORD fine-tuned)† | — | — | 95.79% (91) | 100.0% (41) | 77.78% (7) | 0.869 | — / — / 5,723.1 / 5,723.1 | + load | 2,176 MiB |
| `docTR` (`fast_tiny`) + `Donut`† | 5.92% / 17.47% | 20.00% / 41.78% | **95.79% (91)** | **100.0% (41)** | **77.78% (7)** | **0.869** | 53.8 / 1,076.2 / 5,723.1 / 6,864.9 | + load | 2,176 MiB |
| `docTR` (`fast_tiny`) + `Ollama gemma4`‡ | 5.92% / 17.47% | 20.00% / 41.78% | 86.32% (82) | 48.78% (20) | 77.78% (7) | 0.747 | *archived* (5-doc: ext 9,730 / e2e 10,539 ms) | — | 89 MiB + *daemon* |

Geometry corner detection on CORD `test` (`evaluation/geometry_benchmark.py`): `16/37` GT ROI quads detected (`43.24%` recall, `0.9029` mean IoU on detected quads, `0.0213` mean normalized corner error; fallback to whole frame on the remaining `21/37` + `12/63` non-ROI edge trims). Raw outputs live in [`evaluation/ocr_comparison.json`](../evaluation/ocr_comparison.json) and [`evaluation/extractor_comparison.json`](../evaluation/extractor_comparison.json).

†In-domain fine-tuned on CORD v2 (`inDomainTrained: true`); `21%` of outputs lacked matching OCR words (`100%` when run without `docTR`). ‡Archived from prior identical-weights evaluation; Ollama daemon (`~9.6 GB` on disk) failed to initialize (`Unable to init instance`) in the verification sandbox. CORD test was inspected during corner/parser tuning (`9eb0afb`), omits merchant/date labels (`0/100`), and carries 2 `parse_cord_idr` artifacts (`cord-test-047`, `cord-test-067`).

## Key Design Decisions

### Decision 1: Separate offline warmup from request-time model loading
`backend/warmup.py` downloads pinned weights with exact SHA-256 verification before launch, while `DoctrOcrEngine` (`pretrained=False`) and `DonutExtractor` (`local_files_only=True`) refuse implicit network fetches. Reason: prevents hidden startup hangs or silent downloads in air-gapped containers and yields explicit `503 ocr_model_missing` / `422 donut_model_missing` diagnostics.

### Decision 2: HMAC-signed visitor cookies & sample-only public demo default
Public demo mode sets `RECEIPT_DEMO_UPLOADS_ENABLED=0` by default and keys every SQLite row and preview image by a signed `HttpOnly` visitor ID (`receipt_demo_session`). Reason: eliminates cross-visitor data leakage (`404` across visitors, `DELETE /api/v1/session` isolated per visitor) and prevents arbitrary file abuse on shared URLs.

### Decision 3: Integer minor units & confirmation-gated exports
All currency amounts convert via fixed-point string parsing into integers (`backend/domain.py`) rather than floats, and `/export` blocks until arithmetic discrepancy is resolved or explicitly accepted. Reason: prevents floating-point rounding drift and forces human eyes onto split-line/crease failures such as `88` vs. `88000`.

### Decision 4: Python `docTR` default vs. `Donut` or `PaddleOCR`
Defaulting to `docTR fast_tiny` balances `~1.1 s` CPU median latency, `~902 MiB` RAM, clean PyPI hash-locking (`pip check` clean across Windows and Linux), and MIT/Apache licensing without requiring `> 2 GiB` (`Donut`) or an external LLM daemon (`Ollama`).

## Security, Privacy & AI Safety

- **Prompt & output untrusted boundaries:** Local LLM prompts wrap OCR text safely and reject non-schema JSON (`llm_schema_invalid`); PII masking strips PAN/card digits, emails, and phones prior to storage, LLM prompts, and exports; formula characters (`=`, `+`, `-`, `@`) are escaped in CSV output.
- **Asset & URL safety:** Warmup enforces HTTPS URLs (`ValueError` otherwise), downloads atomically to `.part` files, and checks byte length + SHA-256 before atomic `os.replace`.
- **Upload & DoS bounds:** Streaming size limit (`8 MB`), pixel limit (`6M px`), PDF page cap (`2`), single active job admission semaphore (`429 busy`), per-IP rate limiting (`429 Retry-After`), CPU timeout (`RECEIPT_JOB_CPU_SECONDS`), non-root container (`10001:10001`).

## Testing

Pytest runs unit, schema-migration, cookie-isolation, missing/corrupt-weight, offline-network, blind-freeze, and blind-scoring checks (`pytest --cov=backend`, default excludes `@pytest.mark.exercise` stubs); Edge/Chromium Playwright (`tests/browser.mjs`) covers full import, corner cancel/apply, `cord-crease-04` fix + JSON/CSV downloads, 320 px layout, axe accessibility audit, sample-only demo isolation across two contexts, and empty-cache `503` UI banner checks. See [`docs/evidence/checks.md`](evidence/checks.md).

## Deployment

Container builds and hosted demo settings live in [`docs/deploy.md`](deploy.md) (`Dockerfile`, `compose.yaml`, `/health/ready`, `RECEIPT_DEMO_UPLOADS_ENABLED=0`, and `2 GB`+ RAM sizing).

## Traceability

Recorded verification runs, commands, commit scope, and remaining manual verification items live in [`docs/evidence/checks.md`](evidence/checks.md).
