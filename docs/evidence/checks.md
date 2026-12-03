# Verification Checks & Traceability Evidence

Verified on **2026-12-03** on branch `v3/fixes` (branched from `c7f7a0f`, which already incorporates `origin/main` `3850563`) on Windows 11 (`no GPU`, Python 3.13.15, Node v22.13.1), plus Linux `python:3.13-slim` container verification via WSL Docker.

## Executed Checks Summary

| Check / Benchmark | Scope & Command | Result Summary |
| --- | --- | --- |
| Cross-platform Python lockfile & closure | `python tools/lock_hashes.py --verify-closure backend/requirements.lock.txt backend/requirements-dev.lock.txt` | Passed (`0` missing packages across Windows x64 + Linux x86_64 markers) |
| Clean Windows venv install | Empty `py -3.13 -m venv` + runtime-only (`requirements.lock.txt`) and combined (`+ requirements-dev.lock.txt`) + `pip check` | Passed (`No broken requirements found.`) |
| Clean Linux slim container install | `docker run python:3.13-slim` (`libgl1 libglib2.0-0 libgomp1 libsm6 libxcb1 libxext6`) + runtime & combined `--require-hashes` + `pip check` + `ruff`/`mypy`/`pytest` | Passed (`LINUX_INSTALL_OK`, exit 0) |
| Static analysis & Python tests | `python -m ruff check .`, `python -m mypy backend evaluation tools`, `python -m pytest --cov=backend --cov-report=term-missing` | Passed (`32 passed, 4 deselected`, `0` warnings, `87.43%` coverage >= `85%`) |
| Unsolved learning stubs check | `python -m pytest -m exercise` | Stubs remain unsolved and excluded from default pytest (`4 deselected`) |
| Frontend lint, typecheck & build | `npm run lint`, `npm run typecheck`, `npm run build` | Passed (`0` errors, Vite dist built cleanly) |
| Playwright E2E + UI accessibility | `npm run test:e2e` (`tests/browser.mjs` on Edge) | Passed: local import, synthetic & CORD samples, `cord-crease-04` `88 -> 88000` JSON/CSV export, corner/edit/delete cancel, 320 px mobile reflow, axe accessibility audit, demo 2-context isolation (`DELETE /api/v1/session`), missing-model `503` alert banner |
| EXIF metadata scan | PIL `getexif()` across `samples/*`, `docs/**`, `evaluation/images/*` | Passed (`0` images contain EXIF/GPS metadata) |
| CORD v2 benchmarks (`test`, `n=100`) | `evaluation.ocr_benchmark`, `evaluation.extractor_benchmark`, `evaluation.geometry_benchmark` | Updated in [`evaluation/ocr_comparison.json`](../../evaluation/ocr_comparison.json) & [`evaluation/extractor_comparison.json`](../../evaluation/extractor_comparison.json) (`Donut` `95.79%`, `docTR fast_tiny` `63.16%`, `db_resnet50` `65.26%`, `PaddleOCR` `58.95%`, `Ollama` archived) |
| Synthetic paired comparison (`n=24`) | `python -m evaluation.compare --split all --output evaluation/results.json` | Updated [`evaluation/results.json`](../../evaluation/results.json) (dev `77.78% -> 79.17%`, eval `43.06% -> 51.39%`) |
| Docker empty-cache & offline run | `docker build` + empty `/app/.cache` check + `backend.warmup --no-load` + `docker run --network=none` | Passed: `594 MiB` image (`622,834,046 B`); empty cache `503 missing_weights` (`59.1 MiB` RSS); warmed offline `/health/ready` `200` (`1.3 s`), `403 uploads_disabled`, `cord-cafe-02` `total=23000` (`4,030 ms`), `511.5 MiB` container RSS |

## Traceability Matrix

| Capability | Acceptance Criterion | Owning File | Status | Verification Evidence | Caveats |
| --- | --- | --- | --- | --- | --- |
| Cross-platform reproducible installs | Runtime-only & combined lock installs pass `pip check` on Windows + Linux | `backend/requirements.lock.txt`, `tools/lock_hashes.py`, `Dockerfile` | Verified | Clean Windows & Linux slim installs passed; `--verify-closure` clean | Hosted GitHub Actions run pending push |
| Visitor-isolated sample-only demo | Sample-only default (`uploads_disabled`), signed `HttpOnly` cookie isolation across GET/POST/PATCH/DELETE/session | `backend/app.py`, `backend/store.py`, `backend/application.py` | Verified | `test_demo_visitor_isolation_and_cookie_security`, 2-context Playwright E2E | Restart without fixed `RECEIPT_SESSION_SECRET` rotates signing key |
| Pinned offline warmup & readiness | `backend.warmup` SHA-256 check; offline OCR without downloads; `/health/ready` & UI `503` handling | `backend/model_assets.py`, `backend/warmup.py`, `backend/ocr/doctr_engine.py`, `backend/extractors/donut_extractor.py` | Verified | `test_readiness_warmup_missing_corrupt_and_offline_ocr`, missing-model E2E | Ollama external daemon failed init (`Unable to init instance`) |
| Transparent CORD & blind evaluation | Region vs. full-page CER/WER, denominators, post-inspection disclosure, `freeze_blind.py` | `evaluation/ocr_benchmark.py`, `evaluation/extractor_benchmark.py`, `evaluation/freeze_blind.py` | Verified | Benchmarks re-run on `n=100` CORD test; `test_blind_freeze_and_lock_closure` | `blind_test` currently `n=0` until camera photos supplied |
| Crease discrepancy UI workflow | `cord-crease-04` shows `88` vs `88000` (`-87912 IDR`), human edit exports `88000` JSON/CSV | `samples/cord-crease-04.png`, `web/main.tsx`, `web/review.tsx` | Verified | Playwright E2E + visual screenshot check (`docs/evidence/ui/`) | Synthetic & CORD IDR receipts only |
