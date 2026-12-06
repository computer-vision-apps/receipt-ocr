"""Image fingerprints shared by CORD preparation and the blind-set freeze. Needs only NumPy and Pillow."""

from __future__ import annotations

from io import BytesIO

import numpy as np
from PIL import Image


def dhash(image_bytes: bytes) -> str:
    """Compute a 64-bit difference hash to check cross-split near-duplicate photos."""
    with Image.open(BytesIO(image_bytes)) as img:
        gray = np.asarray(img.convert("L").resize((9, 8), Image.Resampling.BILINEAR))
    diff = gray[:, 1:] > gray[:, :-1]
    bits = "".join("1" if val else "0" for val in diff.ravel())
    return f"{int(bits, 2):016x}"
