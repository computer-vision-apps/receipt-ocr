"""Receipt processing, previews and minimal structured export."""

import asyncio
import base64
import csv
import logging
from collections import OrderedDict
from io import StringIO
from time import monotonic

import cv2
import numpy as np

from backend.domain import mask, redact_tokens
from backend.extractors import ExtractorError, default_extractors
from backend.geometry import VERSION as GEOMETRY_VERSION
from backend.pipeline import PipelineError

PREVIEW_TTL = 15 * 60
PREVIEW_SLOTS = 3
LOGGER = logging.getLogger("receipt")


class Receipts:
    def __init__(self, store, pipeline, extractors=None, *, preview_ttl=PREVIEW_TTL, preview_slots=PREVIEW_SLOTS):
        self.store = store
        self.pipeline = pipeline
        self.extractors = extractors if extractors is not None else default_extractors()
        self.preview_ttl = min(PREVIEW_TTL, max(60, int(preview_ttl)))
        self.preview_slots = max(1, int(preview_slots))
        self.previews = OrderedDict()
        self.admission = asyncio.Lock()
        self.jobs: set[asyncio.Task[None]] = set()

    def supports(self, extractor_name):
        return extractor_name in self.extractors

    def sweep_previews(self):
        for key, (expires, _owner, _images) in list(self.previews.items()):
            if monotonic() >= expires:
                self.previews.pop(key)

    def clear_previews(self, *, owner=None):
        if owner is None:
            self.previews.clear()
            return
        for key in [k for k, (_expires, entry_owner, _images) in self.previews.items() if entry_owner == owner]:
            self.previews.pop(key, None)

    async def sweep(self):
        while True:
            await asyncio.sleep(30)
            self.store.expire()
            self.sweep_previews()

    def page(self, document_id, index, view, *, owner="local"):
        self.sweep_previews()
        entry = self.previews.get(document_id)
        if entry and entry[1] == owner and index < len(entry[2]):
            return entry[2][index][view]
        return None

    async def process(self, document_id, raw, locale, extractor_name="deterministic", *, owner="local"):
        try:
            result = await self.pipeline.run(raw)
            tokens = redact_tokens(result["tokens"])
            meta, images = [], []
            for page in result["pages"]:
                meta.append({"originalSize": page["original"]["size"], "ocrSize": page["corrected"]["size"],
                             "originalToOcr": page["originalToOcr"], "geometry": page["geometry"]})
                images.append({key: base64.b64decode(page[key]["data"]) for key in ("original", "corrected")})
            extractor = self.extractors.get(extractor_name)
            if extractor is None:
                raise ExtractorError(f"{extractor_name}_unavailable")
            page_image = None
            if images and extractor_name in {"donut", "llm"}:
                arr = np.frombuffer(images[0]["original"], dtype=np.uint8)
                page_image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            fields = await asyncio.to_thread(extractor.extract, tokens, locale, image=page_image)
            if self.store.finish(
                document_id,
                meta,
                tokens,
                fields,
                result["latencyMs"],
                GEOMETRY_VERSION,
                engine_version=result.get("ocrEngine"),
                owner=owner,
            ):
                self.sweep_previews()
                while len(self.previews) >= self.preview_slots:
                    self.previews.popitem(last=False)
                self.previews[document_id] = (monotonic() + self.preview_ttl, owner, images)
        except (PipelineError, ExtractorError) as exc:
            self.store.fail(document_id, str(exc), owner=owner)
        except asyncio.CancelledError:
            self.store.fail(document_id, "interrupted", owner=owner)
            raise
        except Exception:
            LOGGER.error("Receipt processing failed")
            self.store.fail(document_id, "processing_failed", owner=owner)
        finally:
            self.admission.release()

    async def reprocess(self, document_id, locale, corners, extractor_name="deterministic", *, owner="local"):
        original_png = self.page(document_id, 0, "original", owner=owner)
        if original_png is None:
            raise ExtractorError("preview_unavailable")
        result = await self.pipeline.run(original_png, corners=corners)
        tokens = redact_tokens(result["tokens"])
        meta, images = [], []
        for page in result["pages"]:
            meta.append({"originalSize": page["original"]["size"], "ocrSize": page["corrected"]["size"],
                         "originalToOcr": page["originalToOcr"], "geometry": page["geometry"]})
            images.append({key: base64.b64decode(page[key]["data"]) for key in ("original", "corrected")})
        name = extractor_name if self.supports(extractor_name) else "deterministic"
        extractor = self.extractors[name]
        page_image = None
        if images and name in {"donut", "llm"}:
            arr = np.frombuffer(images[0]["original"], dtype=np.uint8)
            page_image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        fields = await asyncio.to_thread(extractor.extract, tokens, locale, image=page_image)
        if not self.store.reprocess(
            document_id,
            meta,
            tokens,
            fields,
            result["latencyMs"],
            GEOMETRY_VERSION,
            engine_version=result.get("ocrEngine"),
            owner=owner,
        ):
            raise ExtractorError("not_found")
        existing = self.previews.get(document_id)
        if existing and existing[1] == owner and len(existing[2]) > 1:
            images = existing[2]
            images[0] = {key: base64.b64decode(result["pages"][0][key]["data"]) for key in ("original", "corrected")}
        self.sweep_previews()
        self.previews[document_id] = (monotonic() + self.preview_ttl, owner, images)


def export_data(document):
    values = document["review"]["values"]
    return {"schemaVersion": 1, "reviewVersion": document["version"], "currency": document["currency"],
            "locale": document["locale"], "merchant": mask(values["merchant"]), "date": values["date"],
            "totalMinor": values["total"], "taxMinor": values["tax"], "discountMinor": values["discount"],
            "differenceMinor": document["review"]["differenceMinor"],
            "acceptedDiscrepancy": document["review"]["acceptedDiscrepancy"],
            "items": [{"name": mask(item["name"]), "amountMinor": item["amount"]} for item in values["items"]]}


def csv_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_csv(data):
    buffer = StringIO(newline="")
    writer = csv.writer(buffer)
    keys = ("schemaVersion", "reviewVersion", "currency", "locale", "merchant", "date", "totalMinor", "taxMinor",
            "discountMinor", "differenceMinor", "acceptedDiscrepancy")
    writer.writerow((*keys, "item", "itemMinor"))
    for item in data["items"] or [{"name": None, "amountMinor": None}]:
        writer.writerow([csv_cell(data[key]) for key in keys] + [csv_cell(item["name"]), item["amountMinor"]])
    return buffer.getvalue()
