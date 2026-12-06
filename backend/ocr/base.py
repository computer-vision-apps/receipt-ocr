"""OCR adapter protocol, token schema normalization, and spatial line grouping."""

from __future__ import annotations

from typing import Any, Protocol

import numpy as np

MAX_TOKENS = 1800


class OcrEngineError(Exception):
    """Raised when an OCR adapter fails or exceeds resource bounds."""


class OcrEngine(Protocol):
    name: str
    version: str

    def warmup(self) -> None:
        """Load weights once per worker before handling requests."""

    def recognize_page(self, image: np.ndarray, *, page_index: int = 0) -> list[dict[str, Any]]:
        """Recognize words on one upright BGR/grayscale image array."""


def group_tokens_by_y(
    raw_words: list[dict[str, Any]],
    *,
    page_index: int,
    image_size: tuple[int, int],
) -> list[dict[str, Any]]:
    """Assign reading-order line indices to detected word boxes by horizontal-row overlap."""
    img_w, img_h = image_size
    bounded: list[dict[str, Any]] = []
    for item in raw_words:
        text = str(item.get("text") or "").strip()[:160]
        if not text:
            continue
        x, y, w, h = (int(v) for v in item["box"])
        if w <= 0 or h <= 0:
            continue
        x1 = max(0, min(img_w - 1, x))
        y1 = max(0, min(img_h - 1, y))
        x2 = max(x1 + 1, min(img_w, x + w))
        y2 = max(y1 + 1, min(img_h, y + h))
        conf = max(0.0, min(100.0, round(float(item.get("confidence", 0.0)), 1)))
        bounded.append(
            {
                "text": text,
                "box": [x1, y1, x2 - x1, y2 - y1],
                "confidence": conf,
                "_yc": (y1 + y2) / 2.0,
                "_y1": y1,
                "_y2": y2,
                "_x1": x1,
            }
        )
    if not bounded:
        return []

    bounded.sort(key=lambda item: (item["_yc"], item["_x1"]))
    rows: list[list[dict[str, Any]]] = []
    for word in bounded:
        placed = False
        for row in reversed(rows):
            ref_y1 = sum(item["_y1"] for item in row) / len(row)
            ref_y2 = sum(item["_y2"] for item in row) / len(row)
            ref_h = max(1.0, ref_y2 - ref_y1)
            overlap = min(ref_y2, word["_y2"]) - max(ref_y1, word["_y1"])
            center_dist = abs(((ref_y1 + ref_y2) / 2.0) - word["_yc"])
            if overlap >= 0.35 * min(ref_h, word["box"][3]) or center_dist <= 0.45 * min(ref_h, word["box"][3]):
                row.append(word)
                placed = True
                break
        if not placed:
            rows.append([word])

    rows.sort(key=lambda row: min(item["_yc"] for item in row))
    tokens: list[dict[str, Any]] = []
    for line_idx, row in enumerate(rows):
        row.sort(key=lambda item: item["_x1"])
        for word in row:
            if len(tokens) >= MAX_TOKENS:
                raise OcrEngineError("ocr_output_limit")
            tokens.append(
                {
                    "id": f"p{page_index}t{len(tokens)}",
                    "page": page_index,
                    "line": [1, 1, line_idx],
                    "text": word["text"],
                    "box": word["box"],
                    "confidence": word["confidence"],
                }
            )
    return tokens
