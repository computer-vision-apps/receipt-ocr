"""Receipt processing, previews and minimal structured export."""

import asyncio
import base64
import csv
import logging
from collections import OrderedDict
from io import StringIO
from time import monotonic

from backend.domain import mask, proposal, redact_tokens
from backend.pipeline import PipelineError

PREVIEW_TTL = 15 * 60
PREVIEW_SLOTS = 3
GEOMETRY_VERSION = "quad-deskew-clean-v1"
LOGGER = logging.getLogger("receipt")


class Receipts:
    def __init__(self, store, pipeline):
        self.store = store
        self.pipeline = pipeline
        self.previews = OrderedDict()
        self.admission = asyncio.Lock()
        self.job = None

    def sweep_previews(self):
        for key, (expires, _) in list(self.previews.items()):
            if monotonic() >= expires:
                self.previews.pop(key)

    async def sweep(self):
        while True:
            await asyncio.sleep(30)
            self.store.expire()
            self.sweep_previews()

    def page(self, document_id, index, view):
        self.sweep_previews()
        entry = self.previews.get(document_id)
        if entry and index < len(entry[1]):
            return entry[1][index][view]
        return None

    async def process(self, document_id, raw, locale):
        try:
            result = await self.pipeline.run(raw)
            tokens = redact_tokens(result["tokens"])
            fields = proposal(tokens, locale)
            meta, images = [], []
            for page in result["pages"]:
                meta.append({"originalSize": page["original"]["size"], "ocrSize": page["corrected"]["size"],
                             "originalToOcr": page["originalToOcr"], "geometry": page["geometry"]})
                images.append({key: base64.b64decode(page[key]["data"]) for key in ("original", "corrected")})
            if self.store.finish(
                document_id,
                meta,
                tokens,
                fields,
                result["latencyMs"],
                GEOMETRY_VERSION,
                engine_version=result.get("ocrEngine"),
            ):
                self.sweep_previews()
                if len(self.previews) == PREVIEW_SLOTS:
                    self.previews.popitem(last=False)
                self.previews[document_id] = (monotonic() + PREVIEW_TTL, images)
        except PipelineError as exc:
            self.store.fail(document_id, str(exc))
        except asyncio.CancelledError:
            self.store.fail(document_id, "interrupted")
            raise
        except Exception:
            LOGGER.error("Receipt processing failed")
            self.store.fail(document_id, "processing_failed")
        finally:
            self.admission.release()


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
