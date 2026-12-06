"""Synthetic receipts shared by the blind-freeze and blind-scoring tests.

Everything here is generated noise and invented labels: no real receipt, merchant or person is involved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def png(path: Path, seed: int) -> bytes:
    noise = np.random.RandomState(seed).randint(0, 255, (64, 64, 3), dtype=np.uint8)
    Image.fromarray(noise).save(path, format="PNG")
    return path.read_bytes()


def label(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "locale": "en-US",
        "labelProvenance": "independent_human",
        "expectedText": "TOTAL 10.00",
        "fields": {"merchant": "Cafe", "date": None, "tax": None, "discount": None, "total": 1000, "items": []},
    }
    entry.update(overrides)
    return entry


def receipt(folder: Path, name: str, seed: int, **overrides: Any) -> bytes:
    folder.mkdir(parents=True, exist_ok=True)
    raw = png(folder / f"{name}.png", seed)
    (folder / f"{name}.json").write_text(json.dumps(label(**overrides)), encoding="utf-8")
    return raw


def register_file(path: Path, *, sha256: str = "0" * 64, image_dhash: str = "1" * 16) -> Path:
    path.write_text(json.dumps({"fixtures": [{"sha256": sha256, "dhash": image_dhash}]}), encoding="utf-8")
    return path
