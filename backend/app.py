"""Local FastAPI application and the bounded receipt HTTP contract."""

import asyncio
import math
import os
import re
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, suppress
from datetime import date as ReceiptDate
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.application import ExtractorError, Receipts, export_csv, export_data
from backend.domain import LOCALES, MAX_ITEMS, normalize_review
from backend.extractors import EXTRACTORS, ExtractorName, available_extractors
from backend.geometry import order_quad
from backend.pipeline import ROOT, Pipeline, PipelineError
from backend.store import Store, StoreError

MAX_UPLOAD = 8 * 1024 * 1024
MAX_REVIEW = 32 * 1024
LOOPBACK = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?\Z")
SAFE_HOST = re.compile(r"[A-Za-z0-9.\-:\[\]]{1,253}\Z")
API = "/api/v1/documents"
ERROR_STATUS = {"not_found": 404, "not_reviewable": 409, "version_conflict": 409, "version_limit": 409,
                "storage_limit": 409}
DEMO_SAMPLES: dict[str, tuple[str, str]] = {
    "cord-bakery-01": ("cord-bakery-01.jpg", "id-ID"),
    "cord-cafe-02": ("cord-cafe-02.jpg", "id-ID"),
    "cord-mart-03": ("cord-mart-03.jpg", "id-ID"),
}


class RateLimiter:
    """Bounded per-client sliding-window limiter checked before decoding request bodies."""

    def __init__(self, limit: int, window_seconds: int = 60, max_clients: int = 4096):
        self.limit = max(1, limit)
        self.window = max(1, window_seconds)
        self.max_clients = max_clients
        self.hits: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, key: str) -> tuple[bool, int]:
        now = monotonic()
        cutoff = now - self.window
        bucket = self.hits.get(key)
        if bucket is None:
            if len(self.hits) >= self.max_clients:
                self.hits.popitem(last=False)
            bucket = deque()
            self.hits[key] = bucket
        else:
            self.hits.move_to_end(key)
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self.limit:
            retry_after = max(1, math.ceil(self.window - (now - bucket[0])))
            return False, retry_after
        bucket.append(now)
        return True, 0


def client_ip(request: Request, *, trust_proxy: bool) -> str:
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            hop = forwarded.split(",")[-1].strip()
            if hop:
                return hop
    return request.client.host if request.client and request.client.host else "unknown"


class ItemEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, max_length=100)]
    amount: Annotated[str, Field(min_length=1, max_length=24)]


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Annotated[int, Field(strict=True, ge=0, le=40)]
    merchant: Annotated[str, Field(min_length=1, max_length=100)]
    date: Annotated[ReceiptDate | None, Field(strict=True)] = None
    tax: Annotated[str, Field(max_length=24)] = ""
    discount: Annotated[str, Field(max_length=24)] = ""
    total: Annotated[str, Field(min_length=1, max_length=24)]
    items: Annotated[list[ItemEdit], Field(max_length=MAX_ITEMS)]
    confirmed: Annotated[bool, Field(strict=True)]
    acceptDiscrepancy: Annotated[bool, Field(strict=True)] = False


class CornersUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    corners: Annotated[
        list[Annotated[list[float], Field(min_length=2, max_length=2)]],
        Field(min_length=4, max_length=4),
    ]


async def read_bounded(request, limit, code):
    length = request.headers.get("content-length")
    if length is not None:
        if not 1 <= len(length) <= 12 or not length.isascii() or not length.isdecimal():
            raise HTTPException(400, "invalid_length")
        if int(length) > limit:
            raise HTTPException(413, code)
    content = bytearray()
    try:
        async with asyncio.timeout(12):
            async for chunk in request.stream():
                if len(content) + len(chunk) > limit:
                    raise HTTPException(413, code)
                content.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "upload_timeout") from None
    if not content:
        raise HTTPException(400, "empty_input")
    return bytes(content)


def create_app(profile: Path, pipeline=None, extractors=None, *, mode: str | None = None):
    effective_mode = mode if mode is not None else os.getenv("RECEIPT_MODE", "local")
    if effective_mode not in {"local", "demo"}:
        raise RuntimeError(f"Unsupported RECEIPT_MODE: {effective_mode!r}")
    demo_mode = effective_mode == "demo"
    trust_proxy = demo_mode and os.getenv("RECEIPT_TRUST_PROXY", "0") == "1"
    retention_seconds = (
        min(1800, max(60, int(os.getenv("RECEIPT_DEMO_TTL_SECONDS", "1800")))) if demo_mode else 24 * 60 * 60
    )
    limiter = (
        RateLimiter(
            limit=int(os.getenv("RECEIPT_DEMO_RATE_LIMIT", "8")),
            window_seconds=int(os.getenv("RECEIPT_DEMO_RATE_WINDOW", "60")),
        )
        if demo_mode
        else None
    )
    store = Store(profile / "receipts.sqlite3", retention_seconds=retention_seconds)
    service = Receipts(
        store,
        pipeline or Pipeline(profile / "scratch"),
        extractors=extractors,
        preview_ttl=retention_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize()
        sweeper = asyncio.create_task(service.sweep())
        try:
            yield
        finally:
            for task in (sweeper, service.job):
                if task and not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            service.previews.clear()

    app = FastAPI(title="Receipt Desk", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def mode_boundary(request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if demo_mode:
            host_ok = SAFE_HOST.fullmatch(host) is not None
            valid_origins = {f"{request.url.scheme}://{host}"}
            if trust_proxy:
                valid_origins.update({f"https://{host}", f"http://{host}"})
            origin_ok = origin is None or origin in valid_origins
        else:
            local = request.client and request.client.host in {"127.0.0.1", "::1", "testclient"}
            host_ok = bool(local) and LOOPBACK.fullmatch(host) is not None
            origin_ok = origin is None or origin == f"{request.url.scheme}://{host}"
        denied = not host_ok or not origin_ok or site not in {None, "none", "same-origin"}
        writes = request.method not in {"GET", "HEAD"} and request.url.path.startswith("/api/")
        denied = denied or (writes and request.headers.get("x-receipt-client") != "1")
        deny_code = "forbidden_origin" if demo_mode else "local_only"
        response = JSONResponse({"detail": deny_code}, 403) if denied else await call_next(request)
        csp = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": csp})
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _error):
        return JSONResponse({"detail": "invalid_request"}, 422)

    @app.exception_handler(StoreError)
    async def store_error(_request, error):
        return JSONResponse({"detail": str(error)}, ERROR_STATUS.get(str(error), 500))

    @app.get("/health/live")
    def liveness():
        return {"app": "receipt-ocr", "mode": effective_mode, "status": "ok"}

    register_routes(
        app,
        service,
        mode=effective_mode,
        retention_seconds=retention_seconds,
        limiter=limiter,
        trust_proxy=trust_proxy,
    )
    dist = ROOT / "dist"
    if (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(dist / "index.html", headers={"X-Robots-Tag": "noindex"})

    @app.get("/favicon.ico", status_code=204)
    def favicon():
        return Response(status_code=204)

    @app.get("/samples/receipt.jpg")
    def example():
        return FileResponse(ROOT / "evaluation/images/grocer-01.jpg", media_type="image/jpeg")

    @app.get("/samples/cord/{sample_id}")
    def cord_sample(sample_id: str):
        entry = DEMO_SAMPLES.get(sample_id)
        if entry is None:
            raise HTTPException(404, "not_found")
        return FileResponse(ROOT / "samples" / entry[0], media_type="image/jpeg")

    return app


def register_routes(app, service, *, mode="local", retention_seconds=24 * 60 * 60, limiter=None, trust_proxy=False):
    store = service.store
    demo_mode = mode == "demo"

    def enforce_rate_limit(request: Request) -> None:
        if limiter is None:
            return
        allowed, retry_after = limiter.allow(client_ip(request, trust_proxy=trust_proxy))
        if not allowed:
            raise HTTPException(429, "rate_limited", headers={"Retry-After": str(retry_after)})

    @app.get("/api/v1/capabilities")
    def capabilities():
        return {
            "extractors": available_extractors(service.extractors),
            "llmEnabled": service.supports("llm"),
            "mode": mode,
            "demoTtlSeconds": retention_seconds if demo_mode else None,
            "demoSamples": [{"id": key, "locale": loc} for key, (_fn, loc) in DEMO_SAMPLES.items()],
            "locales": list(LOCALES.keys()),
        }

    @app.delete("/api/v1/session", status_code=204)
    async def clear_session():
        if not demo_mode:
            raise HTTPException(404, "not_found")
        store.clear()
        service.previews.clear()
        return Response(status_code=204)

    @app.post(API, status_code=202)
    async def create(request: Request, locale: str = "en-US", extractor: ExtractorName = "deterministic"):
        enforce_rate_limit(request)
        if locale not in LOCALES:
            raise HTTPException(422, "invalid_locale")
        if extractor not in EXTRACTORS:
            raise HTTPException(422, "invalid_extractor")
        if extractor == "llm" and not service.supports("llm"):
            raise HTTPException(422, "llm_disabled")
        if not service.supports(extractor):
            raise HTTPException(422, f"{extractor}_unavailable")
        if request.headers.get("content-encoding", "identity") != "identity":
            raise HTTPException(415, "unsupported")
        if service.admission.locked():
            raise HTTPException(429, "busy", headers={"Retry-After": "2"})
        await service.admission.acquire()
        try:
            raw = await read_bounded(request, MAX_UPLOAD, "upload_limit")
            document_id = store.create(raw, locale)
            service.job = asyncio.create_task(service.process(document_id, raw, locale, extractor))
        except BaseException:
            service.admission.release()
            raise
        return {"documentId": document_id, "status": "processing"}

    @app.get(API)
    def list_documents():
        return {"documents": store.list()}

    @app.get(API + "/{document_id}")
    async def get(document_id: UUID):
        result = store.get(str(document_id))
        result["previewAvailable"] = service.page(str(document_id), 0, "original") is not None
        return result

    @app.get(API + "/{document_id}/pages/{page}/{view}")
    async def image(document_id: UUID, page: Annotated[int, Field(ge=0, le=1)], view: Literal["original", "corrected"]):
        store.get(str(document_id))
        content = service.page(str(document_id), page, view)
        if content is None:
            raise HTTPException(404, "preview_unavailable")
        return Response(content, media_type="image/png")

    @app.patch(API + "/{document_id}/review")
    async def review(document_id: UUID, request: Request):
        ident = str(document_id)
        existing = store.get(ident)
        raw = await read_bounded(request, MAX_REVIEW, "review_limit")
        try:
            edits = Review.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(422, "invalid_review") from None
        if edits.version != existing["version"]:
            raise HTTPException(409, "version_conflict")
        try:
            values, delta = normalize_review(edits, existing["locale"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        store.review(ident, edits.version, values, delta, edits.acceptDiscrepancy)
        return await get(document_id)

    @app.post(API + "/{document_id}/corners")
    async def corners(document_id: UUID, request: Request):
        enforce_rate_limit(request)
        ident = str(document_id)
        existing = store.get(ident)
        if existing["status"] not in {"needs_review", "confirmed"}:
            raise HTTPException(409, "not_reviewable")
        raw = await read_bounded(request, MAX_REVIEW, "invalid_corners")
        try:
            payload = CornersUpdate.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(422, "invalid_corners") from None
        pts = payload.corners
        if not all(math.isfinite(x) and math.isfinite(y) for x, y in pts) or order_quad(pts) is None:
            raise HTTPException(422, "invalid_corners")
        if service.admission.locked():
            raise HTTPException(429, "busy", headers={"Retry-After": "2"})
        await service.admission.acquire()
        try:
            ext_name = existing.get("proposal", {}).get("extractor", {}).get("name", "deterministic")
            await service.reprocess(ident, existing["locale"], pts, ext_name)
        except ExtractorError as exc:
            code = str(exc)
            raise HTTPException(409 if code == "preview_unavailable" else 422, code) from None
        except PipelineError as exc:
            raise HTTPException(422, str(exc)) from None
        finally:
            service.admission.release()
        return await get(document_id)

    @app.get(API + "/{document_id}/export")
    def export(document_id: UUID, format: Literal["json", "csv"] = "json"):
        document = store.get(str(document_id))
        if document["status"] != "confirmed":
            raise HTTPException(409, "confirmation_required")
        data = export_data(document)
        headers = {"Content-Disposition": f'attachment; filename="receipt.{format}"'}
        if format == "csv":
            return Response(export_csv(data), headers=headers, media_type="text/csv")
        return JSONResponse(data, headers=headers)

    @app.delete(API + "/{document_id}", status_code=204)
    async def delete(document_id: UUID):
        ident = str(document_id)
        store.delete(ident)
        service.previews.pop(ident, None)
        return Response(status_code=204)


def local_profile():
    name = os.getenv("RECEIPT_PROFILE", "default")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,35}", name):
        raise RuntimeError("Invalid receipt profile")
    return ROOT / ".local" / name


app = create_app(local_profile())
