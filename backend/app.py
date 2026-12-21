"""Local FastAPI application and the bounded receipt HTTP contract."""

import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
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
from backend.extractors import EXTRACTORS, DonutExtractor, ExtractorName, available_extractors
from backend.geometry import order_quad
from backend.model_assets import verify_donut_assets
from backend.pipeline import ROOT, OcrStartup, Pipeline, PipelineError
from backend.store import Intake, Store, StoreError

MAX_UPLOAD = 8 * 1024 * 1024
MAX_REVIEW = 32 * 1024
LOOPBACK = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?\Z")
SAFE_HOST = re.compile(r"[A-Za-z0-9.\-:\[\]]{1,253}\Z")
DEMO_COOKIE = "receipt_demo_session"
DEMO_COOKIE_VAL_RE = re.compile(r"^(demo-[0-9a-f]{32})\.([0-9a-f]{64})\Z")
ANONYMOUS_OWNER = "demo-anonymous"
API = "/api/v1/documents"
IMPORTS = "/api/v1/imports"
OPERATION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
BUSY_HEADERS = {"Retry-After": "2"}
ERROR_STATUS = {"not_found": 404, "not_reviewable": 409, "version_conflict": 409, "version_limit": 409,
                "storage_limit": 409, "import_conflict": 409, "busy": 429}
DEMO_SAMPLES: dict[str, tuple[str, str]] = {
    "cord-bakery-01": ("cord-bakery-01.jpg", "id-ID"),
    "cord-cafe-02": ("cord-cafe-02.jpg", "id-ID"),
    "cord-mart-03": ("cord-mart-03.jpg", "id-ID"),
    "cord-crease-04": ("cord-crease-04.png", "id-ID"),
}


def _resolve_session_key() -> bytes:
    configured = os.getenv("RECEIPT_SESSION_SECRET", "").strip()
    if configured:
        return hashlib.sha256(configured.encode("utf-8")).digest()
    return secrets.token_bytes(32)


def _sign_visitor(visitor_id: str, key: bytes) -> str:
    sig = hmac.new(key, visitor_id.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{visitor_id}.{sig}"


def _parse_demo_cookie(cookie_header: str | None, key: bytes) -> tuple[str | None, bool, bool]:
    """Return (visitor_id, duplicate_present, invalid_present) for demo session cookies."""
    if not cookie_header:
        return None, False, False
    matches: list[str] = []
    for part in cookie_header.split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        name, value = piece.split("=", 1)
        if name.strip() == DEMO_COOKIE:
            matches.append(value.strip().strip('"'))
    if not matches:
        return None, False, False
    if len(matches) > 1:
        return None, True, True
    matched = DEMO_COOKIE_VAL_RE.fullmatch(matches[0])
    if not matched:
        return None, False, True
    visitor_id, sig = matched.group(1), matched.group(2)
    expected = hmac.new(key, visitor_id.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None, False, True
    return visitor_id, False, False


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


def create_app(
    profile: Path,
    pipeline=None,
    extractors=None,
    *,
    mode: str | None = None,
    demo_uploads: bool | None = None,
):
    effective_mode = mode if mode is not None else os.getenv("RECEIPT_MODE", "local")
    if effective_mode not in {"local", "demo"}:
        raise RuntimeError(f"Unsupported RECEIPT_MODE: {effective_mode!r}")
    demo_mode = effective_mode == "demo"
    demo_uploads_enabled = (
        (not demo_mode)
        if demo_uploads is None and not demo_mode
        else (demo_uploads if demo_uploads is not None else os.getenv("RECEIPT_DEMO_UPLOADS_ENABLED", "0") == "1")
    )
    trust_proxy = demo_mode and os.getenv("RECEIPT_TRUST_PROXY", "0") == "1"
    session_key = _resolve_session_key()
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
        preview_slots=12 if demo_mode else 3,
    )
    startup = OcrStartup(service.pipeline.engine) if isinstance(service.pipeline, Pipeline) else None

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize()
        if startup is not None:
            startup.start()
        sweeper = asyncio.create_task(service.sweep())
        try:
            yield
        finally:
            for task in (sweeper, *list(service.jobs)):
                if task and not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            service.previews.clear()
            if startup is not None:
                await startup.close()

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

        mint_visitor: str | None = None
        if denied:
            response = JSONResponse({"detail": deny_code}, 403)
        elif demo_mode:
            visitor, duplicate_cookie, invalid_cookie = _parse_demo_cookie(
                request.headers.get("cookie"),
                session_key,
            )
            path = request.url.path
            if duplicate_cookie or (invalid_cookie and path.startswith("/api/")):
                response = JSONResponse({"detail": "invalid_session"}, 403)
                response.delete_cookie(DEMO_COOKIE, path="/")
            else:
                if visitor is None and (
                    (path == "/" and request.method in {"GET", "HEAD"})
                    or (path == "/api/v1/capabilities" and request.method == "GET")
                    or (path == API and request.method == "GET")
                    or (path == API and request.method == "POST" and "idempotency-key" not in request.headers)
                ):
                    visitor = f"demo-{secrets.token_hex(16)}"
                    mint_visitor = visitor
                request.state.visitor = visitor or ANONYMOUS_OWNER
                response = await call_next(request)
                if mint_visitor is not None:
                    is_https = request.url.scheme == "https" or (
                        trust_proxy
                        and request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
                    )
                    response.set_cookie(
                        key=DEMO_COOKIE,
                        value=_sign_visitor(mint_visitor, session_key),
                        max_age=retention_seconds,
                        httponly=True,
                        secure=is_https,
                        samesite="lax",
                        path="/",
                    )
        else:
            request.state.visitor = "local"
            response = await call_next(request)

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
        code = str(error)
        return JSONResponse({"detail": code}, ERROR_STATUS.get(code, 500),
                            headers=BUSY_HEADERS if code == "busy" else None)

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
        demo_uploads_enabled=demo_uploads_enabled,
        startup=startup,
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
        media_type = "image/png" if entry[0].endswith(".png") else "image/jpeg"
        return FileResponse(ROOT / "samples" / entry[0], media_type=media_type)

    return app


def _sample_bytes(sample: str) -> bytes:
    if sample == "synthetic":
        return (ROOT / "evaluation/images/grocer-01.jpg").read_bytes()
    entry = DEMO_SAMPLES.get(sample)
    if entry is None:
        raise HTTPException(422, "invalid_sample")
    return (ROOT / "samples" / entry[0]).read_bytes()


def ocr_readiness(service: Receipts, *, fast: bool = True) -> dict[str, object]:
    engine = getattr(service.pipeline, "engine", None)
    readiness_fn = getattr(engine, "readiness", None)
    if callable(readiness_fn):
        status = dict(readiness_fn(fast=fast))
        status.pop("paths", None)
        return status
    return {"ready": True, "status": "ready", "engine": "stub"}


def register_routes(
    app,
    service,
    *,
    mode="local",
    retention_seconds=24 * 60 * 60,
    limiter=None,
    trust_proxy=False,
    demo_uploads_enabled=True,
    startup: OcrStartup | None = None,
):
    store = service.store
    demo_mode = mode == "demo"
    # A retry can validate its bytes during OCR. Bound requests holding bodies separately.
    intake_slots = asyncio.Semaphore(2)

    def current_owner(request: Request) -> str:
        return str(getattr(request.state, "visitor", "local" if not demo_mode else ANONYMOUS_OWNER))

    def enforce_rate_limit(request: Request) -> None:
        if limiter is None:
            return
        allowed, retry_after = limiter.allow(client_ip(request, trust_proxy=trust_proxy))
        if not allowed:
            raise HTTPException(429, "rate_limited", headers={"Retry-After": str(retry_after)})

    def serving_status() -> dict[str, object]:
        status = ocr_readiness(service)
        if startup is not None and status["ready"]:
            state = startup.status()
            status.update(ready=state == "ready", status=state)
        return status

    @app.get("/health/ready")
    async def readiness():
        ocr_status = await asyncio.to_thread(serving_status)
        ext_status = await asyncio.to_thread(available_extractors, service.extractors)
        ready = bool(ocr_status["ready"])
        payload = {
            "app": "receipt-ocr",
            "mode": mode,
            "status": "ready" if ready else "not_ready",
            "ocr": ocr_status,
            "extractors": ext_status,
        }
        return JSONResponse(payload, status_code=200 if ready else 503)

    @app.get("/api/v1/capabilities")
    async def capabilities():
        return {
            "ocr": await asyncio.to_thread(serving_status),
            "extractors": await asyncio.to_thread(available_extractors, service.extractors),
            "llmEnabled": service.supports("llm"),
            "mode": mode,
            "demoUploadsEnabled": demo_uploads_enabled,
            "demoTtlSeconds": retention_seconds if demo_mode else None,
            "demoSamples": [{"id": key, "locale": loc} for key, (_fn, loc) in DEMO_SAMPLES.items()],
            "locales": list(LOCALES.keys()),
        }

    @app.post("/api/v1/ocr/warmup", status_code=202)
    async def retry_warmup(request: Request):
        enforce_rate_limit(request)
        if startup is not None and (await asyncio.to_thread(ocr_readiness, service))["ready"]:
            startup.start()
        return {"ocr": await asyncio.to_thread(serving_status)}

    @app.delete("/api/v1/session", status_code=204)
    async def clear_session(request: Request):
        if not demo_mode:
            raise HTTPException(404, "not_found")
        owner = current_owner(request)
        store.clear(owner=owner)
        service.clear_previews(owner=owner)
        return Response(status_code=204)

    def processing_available(extractor):
        if extractor == "llm" and not service.supports("llm"):
            raise HTTPException(422, "llm_disabled")
        if not service.supports(extractor):
            raise HTTPException(422, f"{extractor}_unavailable")
        if extractor == "donut" and isinstance(service.extractors.get("donut"), DonutExtractor):
            donut_status = verify_donut_assets(fast=True)
            if not donut_status["ready"]:
                code = {
                    "runtime_unavailable": "donut_unavailable",
                    "missing_weights": "donut_model_missing",
                    "corrupt_weights": "donut_model_corrupt",
                }.get(str(donut_status["status"]), "donut_unavailable")
                raise HTTPException(422, code)
        ocr_status = serving_status()
        if not ocr_status["ready"]:
            code = {
                "runtime_unavailable": "ocr_unavailable",
                "missing_weights": "ocr_model_missing",
                "corrupt_weights": "ocr_model_corrupt",
                "warming_up": "ocr_warming_up",
                "warmup_timeout": "ocr_warming_up",
            }.get(str(ocr_status["status"]), "ocr_unavailable")
            raise HTTPException(503, code)
    def operation_id(request):
        keys = request.headers.getlist("idempotency-key")
        if not keys:
            return None
        if len(keys) != 1 or not OPERATION_ID.fullmatch(keys[0]):
            raise HTTPException(422, "invalid_import_key")
        return keys[0]

    def intake_payload(result: Intake):
        return {"documentId": result.document_id, "status": result.status}

    @app.get(IMPORTS + "/{key}")
    def recover_import(key: str, request: Request):
        if not OPERATION_ID.fullmatch(key):
            raise HTTPException(422, "invalid_import_key")
        return intake_payload(store.recover_import(key, owner=current_owner(request)))

    @app.post(API, status_code=202)
    async def create(
        request: Request,
        locale: str = "en-US",
        extractor: ExtractorName = "deterministic",
        sample: str | None = None,
    ):
        enforce_rate_limit(request)
        key, owner = operation_id(request), current_owner(request)
        if key and owner == ANONYMOUS_OWNER:
            raise HTTPException(403, "import_session_required")
        if locale not in LOCALES or extractor not in EXTRACTORS:
            raise HTTPException(422, "invalid_locale" if locale not in LOCALES else "invalid_extractor")
        if sample is None and demo_mode and not demo_uploads_enabled:
            raise HTTPException(403, "uploads_disabled")
        if sample is None and request.headers.get("content-encoding", "identity") != "identity":
            raise HTTPException(415, "unsupported")
        if not key:
            if service.admission.locked():
                raise StoreError("busy")
            processing_available(extractor)
        if intake_slots.locked():
            raise StoreError("busy")

        async with intake_slots:
            raw = (
                _sample_bytes(sample) if sample is not None
                else await read_bounded(request, MAX_UPLOAD, "upload_limit")
            )
            digest = hashlib.sha256(raw).hexdigest()
            wire = json.dumps([locale, extractor, sample, digest], ensure_ascii=True)
            operation = (key, hashlib.sha256(wire.encode("ascii")).hexdigest()) if key else None
            # Run the readiness check only when a new job could be dispatched.
            if key:
                try:
                    store.recover_import(key, owner=owner)
                    accepted = True
                except StoreError:
                    accepted = False
                if not accepted and not service.admission.locked():
                    processing_available(extractor)
            result = store.reserve_import(digest, locale, owner=owner, operation=operation,
                                          admit=not service.admission.locked())
            if result.created:
                await service.admission.acquire()
                task = asyncio.create_task(service.process(result.document_id, raw, locale, extractor, owner=owner))
                service.jobs.add(task)
                task.add_done_callback(service.jobs.discard)
        return intake_payload(result)

    @app.get(API)
    def list_documents(request: Request):
        return {"documents": store.list(owner=current_owner(request))}

    @app.get(API + "/{document_id}")
    async def get(document_id: UUID, request: Request):
        owner = current_owner(request)
        result = store.get(str(document_id), owner=owner)
        result["previewAvailable"] = service.page(str(document_id), 0, "original", owner=owner) is not None
        return result

    @app.get(API + "/{document_id}/pages/{page}/{view}")
    async def image(
        document_id: UUID,
        page: Annotated[int, Field(ge=0, le=1)],
        view: Literal["original", "corrected"],
        request: Request,
    ):
        owner = current_owner(request)
        store.get(str(document_id), owner=owner)
        content = service.page(str(document_id), page, view, owner=owner)
        if content is None:
            raise HTTPException(404, "preview_unavailable")
        return Response(content, media_type="image/png")

    @app.patch(API + "/{document_id}/review")
    async def review(document_id: UUID, request: Request):
        owner = current_owner(request)
        ident = str(document_id)
        existing = store.get(ident, owner=owner)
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
        store.review(ident, edits.version, values, delta, edits.acceptDiscrepancy, owner=owner)
        return await get(document_id, request)

    @app.post(API + "/{document_id}/corners")
    async def corners(document_id: UUID, request: Request):
        enforce_rate_limit(request)
        owner = current_owner(request)
        ident = str(document_id)
        existing = store.get(ident, owner=owner)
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
            await service.reprocess(ident, existing["locale"], pts, ext_name, owner=owner)
        except ExtractorError as exc:
            code = str(exc)
            raise HTTPException(409 if code == "preview_unavailable" else 422, code) from None
        except PipelineError as exc:
            raise HTTPException(422, str(exc)) from None
        finally:
            service.admission.release()
        return await get(document_id, request)

    @app.get(API + "/{document_id}/export")
    def export(document_id: UUID, request: Request, format: Literal["json", "csv"] = "json"):
        document = store.get(str(document_id), owner=current_owner(request))
        if document["status"] != "confirmed":
            raise HTTPException(409, "confirmation_required")
        data = export_data(document)
        headers = {"Content-Disposition": f'attachment; filename="receipt.{format}"'}
        if format == "csv":
            return Response(export_csv(data), headers=headers, media_type="text/csv")
        return JSONResponse(data, headers=headers)

    @app.delete(API + "/{document_id}", status_code=204)
    async def delete(document_id: UUID, request: Request):
        owner = current_owner(request)
        ident = str(document_id)
        store.delete(ident, owner=owner)
        service.previews.pop(ident, None)
        return Response(status_code=204)


def local_profile():
    name = os.getenv("RECEIPT_PROFILE", "default")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,35}", name):
        raise RuntimeError("Invalid receipt profile")
    return ROOT / ".local" / name


app = create_app(local_profile())
