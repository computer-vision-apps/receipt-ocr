"""Exercise 2: Invert an OCR bounding box back onto original preview coordinates."""

from __future__ import annotations


def invert_ocr_box(box: list[float], original_to_ocr: list[list[float]]) -> list[list[float]]:
    """Map an axis-aligned [left, top, width, height] OCR box back to 4 original [x, y] corners.

    Hints:
    1. Build the 4 corrected-grid corners:
       [left, top], [left + width, top], [left + width, top + height], [left, top + height].
    2. Invert the 3x3 homography matrix `original_to_ocr` (via numpy.linalg.inv).
    3. Multiply inv(H) @ [x, y, 1]^T and divide [u, v] by projective scale w (guard |w| < 1e-8).
    """
    raise NotImplementedError("Implement invert_ocr_box for Exercise 2")
