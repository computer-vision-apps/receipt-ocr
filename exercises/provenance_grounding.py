"""Exercise 3: Ground neural/LLM proposals back onto recognized OCR tokens."""

from __future__ import annotations

from typing import Any


def is_total_grounded_in_ocr(proposed_total: int | None, tokens: list[dict[str, Any]], locale: str) -> bool:
    """Return True if `proposed_total` matches a single token or adjacent token pair in `tokens`.

    Why this matters:
    OCR-free vision models (Donut) hit 95.8% total accuracy on CORD v2, yet 21% of
    receipts include values that could not be matched to a `docTR` OCR box. Flagging
    ungrounded predictions prevents silent hallucinations during review.

    Hints:
    1. Handle `proposed_total is None` cleanly (nothing ungrounded proposed -> False or raise? Check tests!).
    2. Normalize each token (and adjacent 2-token pairs for split currency prefixes like "Rp" + "45.000")
       with `backend.domain.money(..., locale)`.
    3. Compare parsed integer minor units against `proposed_total`.
    """
    raise NotImplementedError("Implement is_total_grounded_in_ocr for Exercise 3")
