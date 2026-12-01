# Deploying Receipt Desk (Public Demo Mode)

Receipt Desk runs locally on loopback (`127.0.0.1:8050`) by default. To expose a public web demo safely, enable `RECEIPT_MODE=demo`, which is the only mode permitted by `backend.serve` to bind `0.0.0.0`.

## Security & Resource Guardrails in `demo` Mode

- **Loopback enforcement**: `python -m backend.serve` refuses non-loopback bind addresses unless `RECEIPT_MODE=demo`.
- **Short retention & session wipe**: Workspace SQLite rows and in-memory PNG previews are capped to `<= 30 minutes` (`RECEIPT_DEMO_TTL_SECONDS`, max `1800`). A persistent demo banner warns users not to upload private receipts and exposes `DELETE /api/v1/session` ("Delete demo data").
- **LLM disabled by default**: `RECEIPT_LLM_ENABLED=1` is ignored in demo mode unless `RECEIPT_DEMO_LLM_ALLOWED=1` is also set explicitly.
- **Pre-decode rate limit & concurrency cap**: Each client IP is limited (`RECEIPT_DEMO_RATE_LIMIT`, default `8` uploads/corner updates per `60`s) **before** request bodies are buffered, returning `429` with `Retry-After`. Concurrent jobs return `429` with `Retry-After: 2`. `X-Forwarded-For` is ignored unless `RECEIPT_TRUST_PROXY=1`.
- **Per-job CPU bound**: Each isolated decode/preprocessing worker sets `RLIMIT_CPU` (`RECEIPT_JOB_CPU_SECONDS=20`) on Linux containers and restricts OpenCV to single-thread execution.

## Measured Runtime Sizing

Measured on frozen CORD `test` receipts (CPU sequential, Windows/Linux Python 3.13):

| Configuration | Peak Resident RAM | Typical Latency (p50) | Notes |
| --- | --- | --- | --- |
| `docTR` (`fast_tiny` + `crnn_mobilenet_v3_small`) + Deterministic | **866 MiB** | **815 ms** | Recommended for `2 GiB` RAM containers (cold startup ~4.6 s) |
| `docTR` + Local `Donut` (`donut-base-finetuned-cord-v2`) | **2.12 GiB** | **7.4 s** | Use a `>= 4 GiB` container limit if users run Donut frequently |

## Option 1: VPS with Docker Compose + Caddy

```bash
docker compose up -d --build
```

Place Caddy in front of `127.0.0.1:8050` for automatic HTTPS and set `RECEIPT_TRUST_PROXY=1` in `compose.yaml`:

```caddyfile
receipt-demo.example.com {
    reverse_proxy 127.0.0.1:8050
}
```

> **Note:** Local container build/boot was not executed on the development host because a Docker daemon is not installed on the build machine. Verify `docker compose config` and `docker build` in your target Docker environment before exposing publicly.

## Option 2: Hugging Face Spaces (Docker SDK)

The multi-stage non-root `Dockerfile` listens on port `7860` (`RECEIPT_MODE=demo`, `RECEIPT_HOST=0.0.0.0`, `RECEIPT_PORT=7860`) and runs as `UID 10001`.

Add a Spaces `README.md` YAML block referencing:

- `sdk: docker`
- `app_port: 7860`
- Hardware: **CPU basic (2 vCPU · 16 GB RAM)**

Wait ~20s on first start if model weights download to `/app/.cache/doctr`, then confirm `/health/live` returns `{"app":"receipt-ocr","mode":"demo","status":"ok"}`.
