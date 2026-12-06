"""Baseline deterministic rule-based extractor wrapping backend.domain.proposal."""

from __future__ import annotations

from time import perf_counter
from typing import Any

import numpy as np

from backend.domain import proposal


class DeterministicExtractor:
    name = "deterministic"
    version = "rules-v2"

    def extract(
        self,
        tokens: list[dict[str, Any]],
        locale: str,
        *,
        image: np.ndarray | None = None,
    ) -> dict[str, Any]:
        del image
        started = perf_counter()
        result = proposal(tokens, locale)
        latency_ms = round((perf_counter() - started) * 1000, 2)
        result["extractor"] = {"name": self.name, "version": self.version, "latencyMs": latency_ms}
        return result
