# Multi-stage non-root image for Receipt Desk (public demo or self-hosted compose).
FROM node:22-slim AS frontend-builder
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
COPY index.html tsconfig.json ./
COPY web ./web
COPY public ./public
RUN npm run build

FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DOCTR_CACHE_DIR=/app/.cache/doctr \
    HF_HOME=/app/.cache/huggingface \
    RECEIPT_MODE=demo \
    RECEIPT_HOST=0.0.0.0 \
    RECEIPT_PORT=7860 \
    RECEIPT_PROFILE=demo

RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 \
      libglib2.0-0 \
      libgomp1 \
      libsm6 \
      libxcb1 \
      libxext6 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid appgroup --home-dir /app --shell /usr/sbin/nologin appuser

WORKDIR /app
COPY backend/requirements.lock.txt ./backend/requirements.lock.txt
RUN pip install --no-cache-dir --require-hashes -r backend/requirements.lock.txt

COPY backend ./backend
COPY public ./public
COPY samples ./samples
COPY evaluation/images/grocer-01.jpg ./evaluation/images/grocer-01.jpg
COPY --from=frontend-builder /app/dist ./dist

ARG WARMUP_OCR=0
RUN mkdir -p /app/.local /app/.cache/doctr /app/.cache/huggingface \
    && if [ "$WARMUP_OCR" = "1" ]; then python -m backend.warmup --no-load; fi \
    && chown -R appuser:appgroup /app

USER 10001:10001
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"RECEIPT_PORT\", \"7860\")}/health/live', timeout=3)"]

CMD ["python", "-m", "backend.serve"]
