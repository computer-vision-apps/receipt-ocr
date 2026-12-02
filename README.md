# Receipt Desk

Receipt Desk captures or imports receipt scans and mobile photos, detects and lets you refine page corners, extracts words and bounding boxes locally with `docTR`, proposes structured fields with deterministic rules, a local `Donut` model, or an opt-in schema-validated LLM, and requires human confirmation before exporting JSON or CSV.

![Receipt Desk reviewing a real CORD receipt photo](docs/evidence/demo.gif)

## Benchmark Summary (100 Real Frozen `cord-v2` Test Receipts)

Measured on Windows 11 CPU (Python 3.13, `naver-clova-ix/cord-v2` CC BY 4.0 test split; zero receipt failures):

| Configuration | CER | WER | Total Acc | Item F1 | E2E p50 / p95 | Peak RAM |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Tesseract.js` raw + Deterministic (baseline) | 35.60% | 59.34% | 18.95% | 0.140 | 1,093 / 2,517 ms | 110 MiB |
| `PaddleOCR` (PP-OCRv4) raw + Deterministic | 9.51% | 30.94% | 60.00% | 0.479 | 4,745 / 9,700 ms | 409 MiB |
| `docTR` (`db_resnet50`) raw + Deterministic | 8.35% | 17.81% | 62.11% | 0.493 | 2,396 / 3,253 ms | 1,109 MiB |
| **`docTR` (`fast_tiny`) corrected + Deterministic (default)** | **5.92%** | **17.47%** | **63.16%** | **0.514** | **815 / 872 ms** | **866 MiB** |
| `docTR` (`fast_tiny`) corrected + **Local `Donut`** | 5.92% | 17.47% | **95.79%** | **0.869** | 7,425 / 10,690 ms | 2,117 MiB |
| `docTR` (`fast_tiny`) corrected + Ollama `gemma4:latest` | 5.92% | 17.47% | 86.32% | 0.747 | 10,539 / 23,594 ms | *Ollama daemon* |

Because `cord-v2` removes store merchant and date labels, merchant/date accuracy is not evaluated on `cord-v2`. See [architecture & benchmarks](docs/architecture.md) and the [real failure gallery](docs/evidence/failures/README.md).

## Quickstart (Local)

Requires Python 3.13 and Node 22+. In PowerShell from the repository root:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock.txt
npm ci --no-audit --no-fund
npm run build
.\.venv\Scripts\python.exe -m backend.serve
```

Open `http://127.0.0.1:8050/`. By default the server binds only `127.0.0.1:8050` (`RECEIPT_PROFILE` selects a profile directory under `.local/`).

- **Optional local Ollama LLM extractor:** Start Ollama locally with `gemma4:latest`, then set `RECEIPT_LLM_ENABLED=1` before starting `backend.serve`.
- **Public demo mode / Docker:** See [docs/deploy.md](docs/deploy.md) for `RECEIPT_MODE=demo`, `compose.yaml`, and container deployment.

## Verification

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy backend evaluation tools
.\.venv\Scripts\python.exe -m pytest --cov=backend
npm run lint
npm run build
npm run test:e2e
```

## Security, Privacy & Documentation

- **Privacy defaults:** Uploads stay on the local machine; decoded images remain in memory previews (max 3 entries, 15 min TTL), while SQLite stores masked OCR tokens and versioned reviews for 24 h (30 min max in `demo` mode).
- **Review controls:** Card numbers, emails, and phone patterns are masked before storage, LLM prompts, and exports; CSV exports escape formula prefixes (`=`, `+`, `-`, `@`); human confirmation is always required to unlock downloads.
- **Guides & licenses:** [User Guide](docs/user-guide.md) · [Architecture & Benchmarks](docs/architecture.md) · [Dataset Register](docs/dataset-register.md) · [Receipt Capture & Redaction](docs/receipt-protocol.md) · [Deployment](docs/deploy.md) · [Learning Guide](docs/learning.md) · [MIT License](LICENSE).
