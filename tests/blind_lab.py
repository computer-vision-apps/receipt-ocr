"""A scratch workspace for the two printed blind commands, with a fake OCR engine in place of docTR.

The real scoring entry points run end to end (cache write and read, extraction, publication) over synthetic noise
receipts, so no model weights, real receipts or real result files are involved.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from blind_support import receipt

from evaluation import blind_scoring, extractor_benchmark, ocr_benchmark
from evaluation.freeze_blind import freeze_blind_set

TOKENS = [
    {"id": "p0t0", "page": 0, "line": [1, 1, 0], "text": "Birch", "box": [10, 10, 40, 20], "confidence": 95.0},
    {"id": "p0t1", "page": 0, "line": [1, 1, 0], "text": "Market", "box": [55, 10, 50, 20], "confidence": 94.0},
    {"id": "p0t2", "page": 0, "line": [1, 1, 1], "text": "Total", "box": [10, 40, 40, 20], "confidence": 96.0},
    {"id": "p0t3", "page": 0, "line": [1, 1, 1], "text": "10.00", "box": [200, 40, 40, 20], "confidence": 96.0},
]
SENTINEL = {"ocr": b"published ocr\n", "extractor": b"published extractor\n", "rows": b"published rows\n"}


class FakeEngine:
    """Stands in for docTR; each call takes a little longer so every receipt has its own OCR time."""

    version = "fake-1"

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls = 0

    def warmup(self) -> None:
        return None

    def recognize_page(self, image: Any, *, page_index: int = 0) -> list[dict[str, Any]]:
        self.calls += 1
        time.sleep(0.004 * self.calls)
        return [dict(token) for token in TOKENS]


@dataclass
class Lab:
    """The printed commands, pointed at a scratch workspace instead of the real `.local` and `evaluation` folders."""

    monkeypatch: pytest.MonkeyPatch
    tmp: Path
    manifest: Path
    published: dict[str, Path]
    blind: dict[str, Path]
    cache: Path

    def _run(self, main: Callable[[], None], argv: list[str]) -> None:
        self.monkeypatch.setattr(sys, "argv", ["x", *argv])
        main()

    def ocr(
        self,
        *extra: str,
        manifest: Path | None = None,
        split: str = "blind_test",
        modes: tuple[str, ...] = ("raw", "corrected"),
    ) -> None:
        argv = ["--manifest", str(manifest or self.manifest), "--split", split, "--engines", "doctr-fast"]
        self._run(ocr_benchmark.main, [*argv, "--modes", *modes, *extra])

    def extract(self, *extra: str, manifest: Path | None = None, split: str = "blind_test") -> None:
        argv = ["--manifest", str(manifest or self.manifest), "--split", split, "--extractors", "deterministic"]
        self._run(extractor_benchmark.main, [*argv, *extra])

    def report(self, name: str) -> dict[str, Any]:
        return dict(json.loads(self.blind[name].read_text(encoding="utf-8")))

    def freeze_other(self, register: Path, name: str, receipts: list[tuple[str, int]]) -> Path:
        raw = self.tmp / f"raw-{name}"
        for fixture_id, seed in receipts:
            receipt(raw, fixture_id, seed)
        return freeze_blind_set(raw, self.tmp / f"set-{name}", cord_manifest=register)

    def as_cord_set(self) -> Path:
        """The live receipts relabelled as a `test` split, the shape a prepared CORD manifest has."""
        folder = self.tmp / "cord-set"
        shutil.copytree(self.manifest.parent / "images", folder / "images")
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        for item in manifest["fixtures"]:
            item["split"] = "test"
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return folder / "manifest.json"


def make_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frozen: Path) -> Lab:
    published = {key: tmp_path / "published" / f"{key}.json" for key in SENTINEL}
    blind = {key: tmp_path / "blind" / f"{key}.json" for key in SENTINEL}
    for key, path in published.items():
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(SENTINEL[key])
    for module, attribute, source, key in (
        (ocr_benchmark, "DEFAULT_OUTPUT", published, "ocr"),
        (ocr_benchmark, "DEFAULT_BLIND_OUTPUT", blind, "ocr"),
        (extractor_benchmark, "DEFAULT_OUTPUT", published, "extractor"),
        (extractor_benchmark, "DEFAULT_ROWS", published, "rows"),
        (extractor_benchmark, "DEFAULT_BLIND_OUTPUT", blind, "extractor"),
        (extractor_benchmark, "DEFAULT_BLIND_ROWS", blind, "rows"),
    ):
        monkeypatch.setattr(module, attribute, source[key])
    monkeypatch.setattr(extractor_benchmark, "DEFAULT_CACHE", tmp_path / "cord-cache")
    monkeypatch.setattr(blind_scoring, "DEFAULT_BLIND_CACHE", tmp_path / "blind-cache")
    monkeypatch.setattr(blind_scoring, "PUBLISHED_CORD_PATHS", tuple(published.values()))
    monkeypatch.setattr(ocr_benchmark, "make_engine", FakeEngine)
    cold = {"warmupMs": 1.0, "coldTotalMs": 2.0, "warmSingleMs": 1.0, "rssMiB": 1.0, "peakMiB": 1.0}
    monkeypatch.setattr(ocr_benchmark, "measure_cold_and_ram", lambda *a, **k: cold)
    return Lab(monkeypatch, tmp_path, frozen, published, blind, tmp_path / "blind-cache")


def snapshot(*paths: Path) -> dict[Path, bytes | None]:
    return {path: path.read_bytes() if path.is_file() else None for path in paths}


def refused(call: Callable[[], None], capsys: pytest.CaptureFixture[str], words: str) -> None:
    """The call exits with status 1 and its message says why (``words`` is a lowercase fragment of the reason)."""
    with pytest.raises(SystemExit) as stop:
        call()
    assert stop.value.code == 1
    assert words in capsys.readouterr().err.lower()
