"""Local FastAPI application and the bounded receipt HTTP contract."""

import asyncio
import math
import os
import re
from contextlib import asynccontextmanager, suppress
from datetime import date as ReceiptDate
from pathlib import Path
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
API = "/api/v1/documents"
ERROR_STATUS = {"not_found": 404, "not_reviewable": 409, "version_conflict": 409, "version_limit": 409,
                "storage_limit": 409}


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


def create_app(profile: Path, pipeline=None, extractors=None):
    store = Store(profile / "receipts.sqlite3")
    service = Receipts(store, pipeline or Pipeline(profile / "scratch"), extractors=extractors)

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

    app = FastAPI(title="Intelligent Receipt & Document Understanding", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def local_boundary(request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        local = request.client and request.client.host in {"127.0.0.1", "::1", "testclient"}
        denied = not local or LOOPBACK.fullmatch(host) is None or site not in {None, "none", "same-origin"}
        denied = denied or (origin is not None and origin != f"{request.url.scheme}://{host}")
        writes = request.method not in {"GET", "HEAD"} and request.url.path.startswith("/api/")
        denied = denied or (writes and request.headers.get("x-receipt-client") != "1")
        response = JSONResponse({"detail": "local_only"}, 403) if denied else await call_next(request)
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
        return {"project": "CV-05", "status": "ok"}

    register_routes(app, service)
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

    return app


def register_routes(app, service):
    store = service.store

    @app.get("/api/v1/capabilities")
    def capabilities():
        return {
            "extractors": available_extractors(service.extractors),
            "llmEnabled": service.supports("llm"),
            "mode": os.getenv("RECEIPT_MODE", "local"),
            "locales": list(LOCALES.keys()),
        }

    @app.post(API, status_code=202)
    async def create(request: Request, locale: str = "en-US", extractor: ExtractorName = "deterministic"):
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
