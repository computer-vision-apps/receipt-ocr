"""Fixtures for the blind evaluation tests: a CORD comparison register and a frozen two-receipt set."""

from __future__ import annotations

from pathlib import Path

import pytest
from blind_lab import Lab, make_lab
from blind_support import receipt, register_file

from evaluation.freeze_blind import freeze_blind_set


@pytest.fixture
def register(tmp_path: Path) -> Path:
    return register_file(tmp_path / "cord.json")


@pytest.fixture
def frozen(tmp_path: Path, register: Path) -> Path:
    raw = tmp_path / "raw"
    receipt(raw, "blind-01", 1)
    receipt(raw, "blind-02", 2)
    return freeze_blind_set(raw, tmp_path / "out", cord_manifest=register)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frozen: Path) -> Lab:
    return make_lab(tmp_path, monkeypatch, frozen)
