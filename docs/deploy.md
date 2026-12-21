# Deployment Guide

Deploy Receipt Desk in a local Docker container or self-hosted compose stack in ~15 minutes. For development setup from source, see [README.md](../README.md).

## 1. Realistic hardware & free-tier sizing

Measured CPU memory and latency on **2026-12-03** on Windows 11 CPU (`no GPU`, Python 3.13, `100` CORD test receipts):

| Mode | Required RAM (Peak RSS) | Recommended Host Floor | Warm CPU Latency (p50) | Cold Start |
| --- | --- | --- | --- | --- |
| **Default (`docTR fast_tiny` + deterministic)** | **~902 MiB** (~771 MiB steady) | **2 vCPU / 2 GB RAM** | **~1.1 s / receipt** | **~8.1 s** |
| Opt-in `Donut` (`CORD v2` model, local) | **~2.18 GiB** | **2–4 vCPU / 4 GB RAM** | ~6.9 s E2E (`5.7 s` Donut) | + snapshot load |
| Opt-in `Ollama` (`gemma4:latest`) | `~89 MiB` client + **separate Ollama daemon** | **4+ vCPU / 8–16 GB RAM** + ~9.6 GB disk | ~10.5 s E2E (5-doc sidecar) | Daemon-managed |

- **Why `512 MiB` free tiers fail:** Platforms offering `512 MiB` RAM free containers (such as Render Free) OOM-kill PyTorch + `docTR` during warmup (`~902 MiB` peak RSS on Windows; measured `~511.5 MiB` steady RSS in WSL Linux container after one receipt, `~59 MiB` idle before model load).
- **Container & hosting reality:** The built multi-stage [`Dockerfile`](../Dockerfile) image measures **`~594 MiB`** (`622,834,046 B`) before model weights and needs shared OS libraries (`libgl1`, `libglib2.0-0`, `libgomp1`, `libsm6`, `libxcb1`, `libxext6` — all included in [`Dockerfile`](../Dockerfile)). Hugging Face Spaces' legacy CPU basic Docker tier has tightened/paid limits; target a `>= 2 GB` RAM container for default OCR or `>= 4 GB` RAM if enabling `Donut`.

## 2. Build and run offline-capable container

The multi-stage [`Dockerfile`](../Dockerfile) builds static frontend assets, installs SHA-256-locked Python wheels, runs as non-root `10001:10001`, defaults to `RECEIPT_MODE=demo`, binds `0.0.0.0:7860` (`RECEIPT_PORT`), and exposes `/health/live` (`HEALTHCHECK`) and `/health/ready`.

### Option A: Bake `docTR` weights into the image (offline runtime)

```bash
docker build --build-arg WARMUP_OCR=1 -t receipt-desk:latest .
docker run --rm --network=none -p 127.0.0.1:7860:7860 \
  -e RECEIPT_SESSION_SECRET="replace-with-random-64-hex" \
  receipt-desk:latest
```

`WARMUP_OCR=1` runs `python -m backend.warmup --no-load` during image build so weights are SHA-256-verified in `/app/.cache` and work cleanly with `--network=none` at runtime.

### Option B: Empty cache + persistent volumes (`compose.yaml`)

[`compose.yaml`](../compose.yaml) mounts `receipt_state:/app/.local` and `receipt_models:/app/.cache` under `cpus: 2.0`, `mem_limit: 2g`, `pids_limit: 128`, `cap_drop: ALL`, `no-new-privileges:true`, bound to `127.0.0.1:8050`:

```bash
docker compose build
# Populate named model volume once, then start the demo service:
docker compose run --rm receipt-desk python -m backend.warmup
docker compose up -d
```

`GET /health/live` responds while the serving predictor warms. `GET /health/ready` returns `503` until an offline
sample pass has completed, and reports missing or corrupt weights when the asset check fails. Restore the verified
weights and use **Retry OCR preparation**. Probe the serving process after the retry.

## 3. Public demo mode configuration

When `RECEIPT_MODE=demo`:

- **Sample-only default:** Raw file uploads are rejected (`403 uploads_disabled`) unless `RECEIPT_DEMO_UPLOADS_ENABLED=1` is set explicitly. Public hosts should keep `RECEIPT_DEMO_UPLOADS_ENABLED=0` so visitors test bundled synthetic and `CORD v2` samples safely.
- **Per-visitor cookie isolation:** Set a high-entropy `RECEIPT_SESSION_SECRET` (`>= 32` random bytes). Every visitor receives an `HttpOnly`, `SameSite=Lax` signed `receipt_demo_session` cookie (`Secure` when HTTPS or trusted proxy sets `X-Forwarded-Proto: https`). Without a configured secret, a per-process ephemeral key is generated on boot (restarts invalidate old cookies with `403 invalid_session`).
- **Retention, capacity & rate limits:**
  - `RECEIPT_DEMO_TTL_SECONDS`: clamped to `60..1800` s (default `1800`, 30 min max retention).
  - Storage bounds: `40` active documents per visitor, `400` active documents globally (`StoreError("storage_limit")`), and `12` in-memory preview slots (`1800 s` max preview TTL).
  - `RECEIPT_DEMO_RATE_LIMIT` / `RECEIPT_DEMO_RATE_WINDOW`: pre-decode per-IP rate limit (defaults `8` requests per `60` s).
  - `RECEIPT_TRUST_PROXY`: default `"0"`. Set `"1"` **only** behind a trusted TLS reverse proxy (Nginx/Caddy) that overwrites `X-Forwarded-For` and `X-Forwarded-Proto`.
- **LLM safety gate:** `RECEIPT_LLM_ENABLED` is ignored in `demo` mode unless `RECEIPT_DEMO_LLM_ALLOWED=1` is also set (`is_llm_enabled()` enforces both). Public demos should keep both unset.
- **Bind guard:** `RECEIPT_MODE=local` refuses non-local binds (`0.0.0.0`) cleanly (`RuntimeError`); `RECEIPT_MODE=demo` is required to bind `0.0.0.0` behind container port mappings.

## 4. Health probes & security headers

- **`GET /health/live`:** Always returns `200 {"app": "receipt-ocr", "mode": "...", "status": "ok"}` when FastAPI is responsive.
- **`GET /health/ready`:** Runs SHA-256 asset readiness checks (fast mtime+digest cache after initial startup). Returns `200` with `"ocr": {"ready": true, "status": "ready"}` and optional extractor statuses, or `503` if `docTR` weights are `missing_weights` or `corrupt_weights`.
- **Headers applied on all HTTP responses:** Strict `Content-Security-Policy` (`default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`), `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, plus `X-Robots-Tag: noindex` on `/`.
