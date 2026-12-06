"""Exercise 4 (Debug a real CORD test failure): fold-split thousands in `cord-test-045`."""

from __future__ import annotations

from typing import Any

# Captured OCR pattern from docs/evidence/failures/cord-test-045.png:
# A vertical paper fold right between "88." and "000" caused docTR to emit two
# horizontally separated tokens on the TOTAL row, making Deterministic rules extract 88 IDR.
CORD_045_SAMPLE_TOKENS: list[dict[str, Any]] = [
    {"id": "p0t0", "page": 0, "line": [1, 1, 0], "text": "Lemon", "box": [120, 420, 50, 20], "confidence": 96.0},
    {"id": "p0t1", "page": 0, "line": [1, 1, 0], "text": "Tea", "box": [175, 420, 35, 20], "confidence": 95.0},
    {"id": "p0t2", "page": 0, "line": [1, 1, 0], "text": "25.000", "box": [520, 420, 70, 20], "confidence": 94.0},
    {"id": "p0t3", "page": 0, "line": [1, 1, 1], "text": "Mike", "box": [120, 455, 45, 20], "confidence": 95.0},
    {"id": "p0t4", "page": 0, "line": [1, 1, 1], "text": "Berry", "box": [170, 455, 45, 20], "confidence": 94.0},
    {"id": "p0t5", "page": 0, "line": [1, 1, 1], "text": "56.000", "box": [520, 455, 70, 20], "confidence": 93.0},
    {"id": "p0t6", "page": 0, "line": [1, 1, 2], "text": "Roti", "box": [120, 490, 40, 20], "confidence": 95.0},
    {"id": "p0t7", "page": 0, "line": [1, 1, 2], "text": "7.000", "box": [530, 490, 60, 20], "confidence": 93.0},
    {"id": "p0t8", "page": 0, "line": [1, 1, 3], "text": "TOTAL", "box": [340, 540, 65, 22], "confidence": 97.0},
    {"id": "p0t9", "page": 0, "line": [1, 1, 3], "text": "88.", "box": [515, 540, 32, 22], "confidence": 91.0},
    {"id": "p0t10", "page": 0, "line": [1, 1, 3], "text": "000", "box": [552, 540, 40, 22], "confidence": 92.0},
]


def repair_split_thousands_tokens(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge adjacent same-line numeric fragments like ('88.', '000') split by a crease.

    Passing the repaired token list into `backend.domain.proposal(..., 'id-ID')` should
    recover `total == 88000` (matching item sum `25000 + 56000 + 7000 == 88000`) with
    `differenceMinor == 0`.

    Hints:
    1. Group tokens visually by vertical overlap / row, sorted left-to-right by `box[0]`.
    2. Look for two consecutive tokens on the same line where the left matches `^\\d{1,3}[.,]$`
       and the right matches `^\\d{3}$` within a small horizontal gap (`<= max(h1, h2)`).
    3. Merge their text, union their bounding box, average/min confidence, and return a new list.
    """
    raise NotImplementedError("Implement repair_split_thousands_tokens for Exercise 4")
