# Intelligent Receipt & Document Understanding architecture

[Scope](#1-scope-and-baseline) · [Processing](#2-processing-and-ownership) · [Contracts](#3-contracts-and-persistence) · [Privacy](#4-privacy-and-failure-boundaries) · [Evaluation](#5-evaluation-and-case-study) · [Licenses](#6-tools-and-license-inventory) · [Handoff](#7-verification-and-owner-checkpoints)

## 1. Scope and baseline

Receipt Desk is a Windows loopback workspace for turning a synthetic or owned, redacted receipt into verified structured data. Its target is one local reviewer using a desktop or narrow Chromium layout, a keyboard or pointer, and a file picker. The profile does OCR locally after dependency installation. There is no camera integration, network listener beyond loopback, multi-user identity provider, native distribution, training or hosted service.

On November 27, 2026, the starter returned `{"project":"CV-05","status":"ok"}` on port 8050. At intake, Git reported an unborn `main` with untracked starter files and no remote. The root instructions and supplied governing file were byte-identical, SHA-256 `ED3442D9BB56D176CCFB916477BD26950A78598EBDBBE1F8F6766BE984136643`. The existing liveness contract still identifies CV-05.

See the [project requirements](../../../portfolio_cv_backend_plan/projects/CV-05_RECEIPT_OCR.md), [CV engineering rules](../../../portfolio_cv_backend_plan/02_CV_AGENT_EXTENSION.md), [assignment](../../Handoffs/CV-05_RECEIPT_OCR_PROMPT.md), [repository instructions](../AGENTS.md) and [local setup](../README.md).

## 2. Processing and ownership

```mermaid
flowchart LR
    A["Browser file picker"] --> B["Bounded FastAPI intake"]
    B --> C["Isolated decode and OpenCV geometry"]
    C --> D["Local Tesseract WASM"]
    D --> E["Redaction and deterministic extraction"]
    E --> F["Immutable proposal in SQLite"]
    C --> G["Short-lived image previews"]
    F --> H["Browser evidence and human review"]
    G --> H
    H --> I["Versioned confirmation"]
    I --> J["JSON or CSV download"]
    I --> K["Delete or expire"]
```

| Owner | Contract | Data and boundaries |
| --- | --- | --- |
| [HTTP entry point](../backend/app.py), [application](../backend/application.py) | Stream intake, status, geometric preview, confirmation and export | One active upload or job, bounded scratch workers, expiring memory-only previews and safe errors |
| [Media worker](../backend/media.py), [geometry](../backend/geometry.py), [OCR bridge](../backend/ocr.mjs), [pipeline](../backend/pipeline.py) | Decode bytes, return clean previews and words with boxes | Checks size before rasterization, PNG pipes, per-stage deadlines, English LSTM, word confidence and coordinate matrices |
| [Domain](../backend/domain.py) | Parse immutable OCR suggestions and reconcile operator inputs | Calendar dates, exact integer cents, explicit formats, evidence links and warnings |
| [Store](../backend/store.py), [schema](../backend/schema.sql) | Atomic status, revisions, expiry and cascades | One SQLite file per profile, bound documents and revisions, zero freed SQLite data pages on delete |
| [React workspace](../web/main.tsx), [review](../web/review.tsx), [preview](../web/preview.tsx) | Upload or select, verify evidence, edit, save, download and delete | Responsive two-column review, keyboard token list, accessible controls, local content model and no browser persistence |

The original preview is oriented according to EXIF where supported, resized without keeping metadata and normalized to PNG. The corrected path looks for converging edge contours. It orders a plausible quadrilateral, maps it to a rectangle using a homography and composes any small deskew rotation with that map. Local illumination normalization and mild unsharp filtering follow. A page without a plausible quad takes the deskew and cleanup path without perspective warp. `originalToOcr` maps original-preview coordinates to the corrected OCR pixel grid. The browser uses the inverse for overlays on the original. Word boxes are `[left, top, width, height]` with a separate zero-based page. A multiword source highlights its last word, and the token list exposes every recognized word and box.

**Decisions.** Classical geometry and a pretrained Tesseract WASM model keep the comparison deterministic enough to reproduce without maintaining model weights or GPU infrastructure. The corpus comparison measures the geometry pipeline against the raw OCR baseline with the same model. A layout model and native CLI OCR are possible extensions. Passing bytes to separate child processes lets FastAPI enforce deadlines on image/PDF parsing and OCR without persisting raw uploads. SQLite transactions are sufficient for one local profile and make deletion and review version checks atomic.

**Interaction.** A document moves through import, processing, review and confirmation. Deleted or expired records disappear. Failed imports expose a safe reason and can be deleted or retried by importing a new copy. Draft edits block changing documents until saved or discarded. A stale version preserves the open draft until the reviewer explicitly reloads the latest version. Keyboard focus, labels, inline warnings, a status region and a token list carry information alongside the visual overlay. The review uses a split pane on desktop and sequential reflow at phone width. The narrow review favors 44-pixel targets. The design compared a wizard with the split pane and used three interaction references. No reference code or assets were copied. [USWDS file input](https://designsystem.digital.gov/components/file-input/) · [GOV.UK Check Answers](https://design-system.service.gov.uk/patterns/check-answers/) · [Carbon inline notifications](https://www.carbondesignsystem.com/building-blocks/core/components/notification/guidelines).

## 3. Contracts and persistence

| HTTP method and path | Outcome |
| --- | --- |
| `GET /health/live` | Liveness with project identity |
| `POST /api/v1/documents?locale=en-US` | Raw file body. `de-DE` selects EUR comma-decimal parsing. Returns 202 and `{documentId,status}` after committing the processing row. |
| `GET /api/v1/documents` | Up to 40 active-document summaries in the local profile |
| `GET /api/v1/documents/{id}` | Status, expiry, OCR tokens, page metadata, immutable proposal and current review version if present |
| `GET /api/v1/documents/{id}/pages/{page}/{view}` | `original` or `corrected` PNG while the in-memory cache entry is live |
| `PATCH /api/v1/documents/{id}/review` | Exact locale-formatted strings, ISO date or null, full item list and expected version. Requires boolean `confirmed`. A remaining discrepancy also requires `acceptDiscrepancy`. |
| `GET /api/v1/documents/{id}/export?format=json` | Confirmed values only. Supports `csv`. Disabled before confirmation. |
| `DELETE /api/v1/documents/{id}` | 204 after cascading through OCR, proposal and corrections, then removing cached previews |

The initial proposal version is 0. The first review is 1. Each revision stores actor `local`, UTC time, reviewed snapshot, reconciliation delta and acknowledgment in `user_corrections`. SQLite holds the version comparison and write in one immediate transaction. A stale write returns 409. OCR evidence remains frozen during all reviews. API mutations require `X-Receipt-Client: 1`. One job is admitted before reading upload data. Busy returns 429 and `Retry-After`. Malformed payloads, unsupported input, validation failures and empty bodies use safe response codes. Decode and OCR failures after acceptance move the status to `failed`. The work queue is deliberately one memory-backed task. Startup marks any surviving `processing` row as `interrupted` and allows a fresh import.

Merchant and date are heuristics and total/tax/discount candidate labels are explicit. Trailing amounts, item sums and optional adjustments use signed integers in the selected currency's minor units. Discounts are positive magnitudes. When items exist, the server computes `print − (sum(items) + tax − discount)`. Missing items disable reconciliation and are surfaced as a proposal warning. Edits can add or remove items. The last recognized candidate supplies the editable proposal and differing recognized amounts generate warnings. No confidence threshold auto-approves a final number.

## 4. Privacy and failure boundaries

| Data | Destination and retention | Control |
| --- | --- | --- |
| File bytes and decoded page bitmaps | Process pipes and RAM only | 8 MiB intake before retention, 12-second body deadline, 2 PDF pages, 6 MP per page, 5,000 maximum and 32 minimum side, one static image frame, 1,500-pixel preview side |
| PNG views | RAM, up to three completed receipts and 15 minutes | No-store HTTP headers. Deletion, expiry, cache eviction and restart remove access. Preview may include any pixels supplied by the operator. |
| OCR runs, source SHA-256, parsed values and versions | Profile-local SQLite, 24 hours per document | Cascade on delete and expiry. Pattern masking covers likely card numbers, email and common phone formats. Redact sensitive or identifying content before intake. |
| JSON or CSV | Operator's browser download | Only structured reviewed values and reconciliation. CSV neutralizes text formula prefixes. Browser copies have their own lifecycle. |
| Local request and OCR diagnostics | No receipt content in service logs | Run without access logs. Worker standard error is not copied to reports or errors. No telemetry or model fetches in processing. |

The first intake check combines signature allowlisting and decoded structure checks. PDF bytes reach PDFium in a separate process, and page count and dimensions are checked before render. OCR and decoder each have a 10-second deadline, with a 384 KiB OCR output cap and 1,800 recognized tokens per page. The decoder pipe has a 40 MiB limit, and the OCR worker's input cap is 12 MiB. Sensitive bytes are piped through both workers. Per-job scratch directories serve as disposable working directories and are removed after success, rejection, timeout and cancellation. A process kill or OS crash can leave an empty scratch directory. This local profile imposes time and data-size limits. It has no OS-enforced subprocess memory quota. SQLite deletion is logical cleanup with secure deletion enabled. Filesystem recovery, swap, browser downloads and backups are outside that guarantee.

The loopback contract checks the peer, Host, same-origin browser headers and fetch metadata. The local operating-system account is the trust boundary for the browser profile and SQLite file. Any process already running as that account can access local data. Multi-user authorization, storage encryption, arbitrary capture, network hosting, and remote access are outside this deployment. Vite serves a built bundle from the same host. CSP, `no-store`, `nosniff`, and no-referrer are applied to app responses. Media is only exposed as a re-encoded PNG.

## 5. Evaluation and case study

**Hypothesis.** Rectifying a skewed page and normalizing illumination will improve word recognition and field extraction on held-out templates, at a modest time cost. The [generator](../evaluation/generate.py) fixed three development and three evaluation source templates before rendering or evaluating. All 24 receipts are fictional. Every fixture has a seed, source template, condition, file digest, expected text and exact amounts in the [dataset manifest](../evaluation/manifest.json). Conditions include clean pages, perspective distortion, shadow, blur, small type and crumple effects. No training or fine-tuning was performed.

**Method.** [The comparison](../evaluation/compare.py) uses the same 24 checksummed JPEGs in both methods. It alternates which method runs first. Each observation starts a fresh decoder and OCR process, using one CPU thread for image operations. Timings include decode, preprocessing and OCR handoff, and exclude human review, HTTP and SQLite. CER and WER are the micro-averaged character and token edit distances after collapsing whitespace. Field exact match uses six fields per receipt, with the entire ordered item list counted as one field. Precision and recall score present predictions, with a wrong present field counted as both a false positive and a false negative when a value was expected. Empty OCR enters the error denominators. No fixture is skipped.

**Measured results.** November 28, 2026, Windows x64, AMD Ryzen 7 7840HS CPU, Python 3.13.15 and Node 22.13.1. Settings and source digests are recorded in [results.json](../evaluation/results.json). The engineering target for this local profile is under 2 seconds per single-page synthetic receipt at p95. No GPU, peak RAM or CPU-utilization measurements were taken.

| Split | OCR | CER | WER | Field exact | Field precision | Field recall | Median / p95 | Empty reads |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Development (12) | Raw | 19.87% | 35.33% | 51.39% | 66.67% | 44.44% | 576.7 / 614.7 ms | 0 |
| Development (12) | Corrected | 5.25% | 14.00% | 76.39% | 83.64% | 73.02% | 618.2 / 684.4 ms | 0 |
| Evaluation (12) | Raw | 43.74% | 62.33% | 33.33% | 53.57% | 23.81% | 606.8 / 733.6 ms | 3 |
| Evaluation (12) | Corrected | 31.77% | 52.05% | 48.61% | 66.67% | 41.27% | 644.9 / 728.5 ms | 2 |

Each held-out template contains four receipts. Zero pipeline errors and zero skipped observations were recorded.

| Held-out template | Raw ? corrected CER | Raw ? corrected WER | Raw ? corrected field exact | Corrected p50 |
| --- | ---: | ---: | ---: | ---: |
| Hardware | 82.57% ? 67.89% | 92.59% ? 90.74% | 12.50% ? 12.50% | 636.0 ms |
| Bookshop | 32.65% ? 10.65% | 52.17% ? 28.26% | 37.50% ? 75.00% | 635.6 ms |
| Bakery | 12.29% ? 12.96% | 36.96% ? 30.43% | 50.00% ? 58.33% | 656.5 ms |

The hardware template was the clearest failure. Its thin stroke font and difficult captures yielded empty corrected OCR for `hardware-02` and `hardware-04`. Raw OCR also missed `hardware-03`. The bookshop crumple fixture `bookshop-04` went from 40 character edits to zero, while correction worsened the clean/small-type `bookshop-01` from 7 to 25 edits. Preserve both views and human review. Held-out total exact match was 25.00% raw and 50.00% corrected. Even on fictional captures, a recognized total remains provisional.

**Misread walkthrough.** The clean Birch Market fixture has two lines at 325 and 475 cents, tax of 64, and a printed total of 864. The regular engine reads 8.64 in the baseline. The isolated browser server injects the specified 8.84 after real recognition and leaves the bounding box and confidence intact. The UI shows the 0.20 USD discrepancy and highlights the printed scan value. The server rejects a save that confirms the review while leaving 8.84 unreconciled without explicit discrepancy acknowledgment. Editing the total to 8.64 clears the explicit confirmation checkbox. After confirming, the same source token and coordinates remain, the version advances to 1 and both exports contain 864. The test also reloads the confirmed review and deletes the record. [Synthetic discrepancy screenshot](evidence/review-discrepancy.png).

## 6. Tools and license inventory

| Component | Tested version and terms |
| --- | --- |
| Tesseract.js wrapper and Emscripten core | 7.0.0 plus 7.0.0, Apache-2.0. Node worker uses explicit local core and data paths, LSTM only, PSM 6 and 180 user-defined DPI. [Wrapper](https://github.com/naptha/tesseract.js) · [Core](https://github.com/naptha/tesseract.js-core) · [Tesseract engine](https://github.com/tesseract-ocr/tesseract) |
| English model | `@tesseract.js-data/eng` 1.0.0 package metadata declares MIT. The English Tesseract LSTM data uses the Apache-2.0 family license, packaged here as `4.0.0_best_int/eng.traineddata.gz`, SHA-256 `45b4cb346724ac1774f1c36f42f182b887bcdb28ebe63e6fff90ac41f3fcff91`. [npm package manifest](https://registry.npmjs.org/@tesseract.js-data%2feng/1.0.0) · [Tesseract data license](https://github.com/tesseract-ocr/tessdata_best/blob/main/LICENSE) |
| OpenCV, NumPy, Pillow | `opencv-python-headless` 4.14.0.94, Apache-2.0 library; NumPy 2.5.5, BSD-3-Clause; Pillow 13.0.0, MIT-CMU. Wheel notices cover bundled dependencies. [OpenCV](https://github.com/opencv/opencv/blob/4.x/LICENSE) · [NumPy](https://numpy.org/doc/stable/license.html) · [Pillow](https://pillow.readthedocs.io/en/stable/about.html#license) |
| PDF rasterizer | pypdfium2 5.15.2 and PDFium `159.0.8149.0@sourcebuild-toolchained`. pypdfium2 offers Apache-2.0 or BSD-3-Clause. PDFium and bundled parts carry separate notices in the wheel. [Project license section](https://pypi.org/project/pypdfium2/5.15.2/#license) |
| Application tools | FastAPI 0.162.4, React 19.3.1 and Vite 8.4.0 (MIT), plus Uvicorn 0.54.0 (BSD-3-Clause), TypeScript 6.0.3 and Playwright 1.65.1 (Apache-2.0), and axe-core (MPL-2.0). Resolved versions and tarball integrity are in [npm lock](../package-lock.json) and [Python lock](../backend/requirements.lock.txt). |
| Assets | Fictional programmatic receipts use OpenCV Hershey stroke fonts. Screenshots only show these synthetic receipts. Browser uses local system fonts. |

## 7. Verification and owner checkpoints

Run commands in the [README](../README.md). Tested output comes from local Windows, Edge 158.0.4370.45, the locked tools and an isolated SQLite browser-test profile. All 12 Python tests and the Edge suite passed. Tests covered the keyboard path, money fields, source highlighting, reload, export, deletion, two-page PDF recognition, corrupt and oversized inputs, actual streamed size enforcement, process timeout and scratch cleanup. Axe found zero selected WCAG 2.0–2.2 A/AA violations in the tested empty, review, confirmed and 320-pixel states. Automated results cover the tested browser and layout. They do not establish complete accessibility or coverage of non-Chromium browsers.

| Milestone | Implemented local evidence | Owner teach-back, pending |
| --- | --- | --- |
| M0 · Data and schema | [Manifest](../evaluation/manifest.json) and source-disjoint checksum test | Move a fixture to the other split and explain why the template must move with it. |
| M1 · Geometry and OCR | [Geometry](../backend/geometry.py), [pipeline](../backend/pipeline.py), same-fixture experiment and corner mapping test | Map the OCR box corners back to the original preview with the inverse homography. |
| M2 · Money and fields | [Parser](../backend/domain.py), dot and comma checks, ambiguity and discount tests | Calculate the 20-cent difference manually. Identify which evidence distinguishes a recognition error from a locale parsing error. |
| M3 · Review and lifecycle | [Browser suite](../tests/browser.mjs), receipt review, stale revision, confirmed exports, deletion and security checks | Open two reviews at version 0, save from one, and explain why the other must reload before saving. |
| M4 · Comparison | [Paired report](../evaluation/results.json) includes per-template failures and field metrics | Explain why CER can improve while total exact match remains poor, using the hardware results. |
| M5 · Case study and handoff | Synthetic screenshots, commands, failure analysis and open checks | Walk through the printed 8.64, the 8.84 proposal, the saved 864 and the deleted record. |

Manual owner checks remain open for a physical phone, screen reader, 200% text zoom, an extended keyboard-only session and real redacted receipts. Cross-platform/native packaging, hosted CI, complete coverage thresholds and Python dependency vulnerability scanning remain unverified. The npm audit reported zero known advisories for its dependency tree on this run. The README startup command served the built UI and a normal, uninjected import-to-confirmed-export smoke passed on port 8050. Its synthetic record was deleted and checked absent.

**Shared ledger handoff · November 28, 2026, America/Chicago.** CV-05 implemented locally in `receipt-ocr`. Local automated M0–M5 evidence is available here and in the synthetic report. Owner teach-backs, device checks and sign-off remain pending. The starting branch had no commits or remote. No commit, push or publication was performed.
