"""Local OCR-free Donut extractor (naver-clova-ix/donut-base-finetuned-cord-v2, MIT)."""

from __future__ import annotations

import re
import threading
from time import perf_counter
from typing import Any

import cv2
import numpy as np
from PIL import Image

from backend.domain import LOCALE_SPECS, money
from backend.extractors.base import MAX_ITEMS, ExtractorError, reconcile_provenance
from backend.model_assets import DONUT_REPO_ID, verify_donut_assets

DONUT_MODEL_ID = DONUT_REPO_ID


def _parse_donut_amount(raw: Any, locale: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        vals = [_parse_donut_amount(item, locale) for item in raw]
        nums = [v for v in vals if v is not None]
        return sum(nums) if nums else None
    text = str(raw).strip()
    if not text or "%" in text:
        return None
    try:
        return money(text, locale)
    except ValueError:
        if locale != "id-ID":
            return None
    cleaned = re.sub(r"(?:rp\.?|idr|[()\s])", "", text, flags=re.IGNORECASE)
    if not cleaned:
        return None
    neg = cleaned.startswith("-")
    digits = re.sub(r"[^0-9]", "", cleaned)
    if not digits or len(digits) > 8:
        return None
    val = int(digits)
    return -val if neg and val != 0 else val


def map_cord_json_to_values(parsed: dict[str, Any], locale: str) -> dict[str, Any]:
    """Convert Donut's CORD-v2 JSON tree into Receipt Desk's exact minor-unit schema."""
    raw_menu = parsed.get("menu", [])
    if isinstance(raw_menu, dict):
        raw_menu = [raw_menu]
    items: list[dict[str, Any]] = []
    item_discount = 0
    if isinstance(raw_menu, list):
        for entry in raw_menu[:MAX_ITEMS]:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("nm") or "").strip()[:100]
            amt = _parse_donut_amount(entry.get("price"), locale)
            if amt is None:
                amt = _parse_donut_amount(entry.get("unitprice"), locale)
            disc = _parse_donut_amount(entry.get("discountprice"), locale)
            if disc is not None:
                item_discount += abs(disc)
            if name and amt is not None:
                items.append({"name": name, "amount": amt})

    sub = parsed.get("sub_total") or {}
    if not isinstance(sub, dict):
        sub = {}
    tot = parsed.get("total") or {}
    if not isinstance(tot, dict):
        tot = {}

    tax = _parse_donut_amount(sub.get("tax_price"), locale)
    sub_disc = _parse_donut_amount(sub.get("discount_price"), locale)
    total_disc = (abs(sub_disc) if sub_disc is not None else 0) + item_discount
    discount = total_disc if (sub_disc is not None or item_discount > 0) else None
    total = _parse_donut_amount(tot.get("total_price"), locale)

    return {
        "merchant": None,
        "date": None,
        "tax": tax,
        "discount": discount,
        "total": total,
        "items": items,
    }


class DonutExtractor:
    """Runs naver-clova-ix/donut-base-finetuned-cord-v2 locally on CPU/GPU."""

    def __init__(self, model_id: str = DONUT_MODEL_ID, *, max_length: int = 512) -> None:
        self.model_id = model_id
        self.max_length = max_length
        self.name = "donut"
        self.version = f"{model_id} (MIT)"
        self._lock = threading.Lock()
        self._processor: Any = None
        self._model: Any = None
        self._device = "cpu"

    def warmup(self) -> None:
        with self._lock:
            if self._model is not None and self._processor is not None:
                return
            try:
                import torch
                from transformers import DonutProcessor, VisionEncoderDecoderModel
            except ImportError as exc:
                raise ExtractorError("donut_unavailable") from exc
            if not torch.cuda.is_available():
                torch.set_num_threads(max(1, min(4, torch.get_num_threads())))
                self._device = "cpu"
            else:
                self._device = "cuda"

            real_hf = getattr(DonutProcessor, "__module__", "").startswith("transformers")
            if real_hf:
                status = verify_donut_assets(fast=False)
                if not status["ready"]:
                    code = {
                        "runtime_unavailable": "donut_unavailable",
                        "missing_weights": "donut_model_missing",
                        "corrupt_weights": "donut_model_corrupt",
                    }.get(status["status"], "donut_unavailable")
                    raise ExtractorError(code)
                source = str(status["snapshotDir"])
                self._processor = DonutProcessor.from_pretrained(source, local_files_only=True)
                self._model = VisionEncoderDecoderModel.from_pretrained(source, local_files_only=True)
            else:
                self._processor = DonutProcessor.from_pretrained(self.model_id, local_files_only=True)
                self._model = VisionEncoderDecoderModel.from_pretrained(self.model_id, local_files_only=True)
            self._model.to(self._device)
            self._model.eval()

    def extract(
        self,
        tokens: list[dict[str, Any]],
        locale: str,
        *,
        image: np.ndarray | None = None,
    ) -> dict[str, Any]:
        if locale not in LOCALE_SPECS:
            raise ValueError("invalid_locale")
        if image is None:
            raise ExtractorError("donut_requires_image")
        self.warmup()
        import torch

        if image.ndim == 2:
            rgb = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)
        elif image.shape[2] == 4:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
        else:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        pil_image = Image.fromarray(rgb)

        started = perf_counter()
        with self._lock, torch.no_grad():
            pixel_values = self._processor(pil_image, return_tensors="pt").pixel_values.to(self._device)
            task_prompt = "<s_cord-v2>"
            decoder_input_ids = self._processor.tokenizer(
                task_prompt, add_special_tokens=False, return_tensors="pt"
            ).input_ids.to(self._device)
            outputs = self._model.generate(
                pixel_values,
                decoder_input_ids=decoder_input_ids,
                max_length=self.max_length,
                pad_token_id=self._processor.tokenizer.pad_token_id,
                eos_token_id=self._processor.tokenizer.eos_token_id,
                use_cache=True,
                bad_words_ids=[[self._processor.tokenizer.unk_token_id]],
                return_dict_in_generate=True,
            )
            sequence = self._processor.batch_decode(outputs.sequences)[0]
            sequence = sequence.replace(self._processor.tokenizer.eos_token, "").replace(
                self._processor.tokenizer.pad_token, ""
            )
            sequence = re.sub(r"<.*?>", "", sequence, count=1).strip()
            parsed = self._processor.token2json(sequence)
        latency_ms = round((perf_counter() - started) * 1000, 1)

        if not isinstance(parsed, dict):
            parsed = {}
        values = map_cord_json_to_values(parsed, locale)
        return reconcile_provenance(
            values,
            tokens,
            locale,
            meta={"name": self.name, "version": self.version, "latencyMs": latency_ms},
        )
