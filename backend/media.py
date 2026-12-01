"""Short-lived worker for bounded untrusted image/PDF decoding and preprocessing."""

import base64
import contextlib
import json
import math
import os
import sys
from contextlib import closing
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from backend.geometry import preprocess

MAX_BYTES = 8 * 1024 * 1024
MAX_PAGES = 2
MAX_PIXELS = 6_000_000
MAX_SIDE = 5000
PREVIEW_SIDE = 1500
PDF_SCALE = 2.0
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class MediaError(Exception):
    pass


def check_size(width, height):
    if not (32 <= min(width, height) <= max(width, height) <= MAX_SIDE and width * height <= MAX_PIXELS):
        raise MediaError("pixel_limit")


def image_page(raw):
    try:
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
            check_size(*image.size)
            if getattr(image, "n_frames", 1) != 1:
                raise MediaError("unsupported")
            image.load()
            upright = ImageOps.exif_transpose(image)
            rgba = upright.convert("RGBA")
            white = Image.new("RGBA", rgba.size, "white")
            white.alpha_composite(rgba)
            return cv2.cvtColor(np.asarray(white.convert("RGB")), cv2.COLOR_RGB2BGR)
    except (Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise MediaError("pixel_limit") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise MediaError("corrupt_input") from None


def pdf_pages(raw):
    import pypdfium2 as pdfium
    try:
        with closing(pdfium.PdfDocument(raw)) as pdf:
            count = len(pdf)
            if not 1 <= count <= MAX_PAGES:
                raise MediaError("page_limit")
            pages = []
            for index in range(count):
                with closing(pdf[index]) as page:
                    width, height = page.get_size()
                    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
                        raise MediaError("pixel_limit")
                    check_size(math.ceil(width * PDF_SCALE), math.ceil(height * PDF_SCALE))
                    with closing(page.render(scale=PDF_SCALE)) as bitmap:
                        rgb = np.array(bitmap.to_pil().convert("RGB"))
                        pages.append(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
            return pages
    except (pdfium.PdfiumError, ValueError, OSError, OverflowError):
        raise MediaError("corrupt_input") from None


def decode(raw):
    if len(raw) > MAX_BYTES:
        raise MediaError("upload_limit")
    if raw.startswith(b"%PDF-"):
        return pdf_pages(raw)
    if raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
        raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"
    ):
        return [image_page(raw)]
    raise MediaError("unsupported")


def encoded_image(image):
    ok, data = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise MediaError("processing_failed")
    return {"data": base64.b64encode(data).decode("ascii"), "size": list(image.shape[:2][::-1])}


def prepare(raw, corrected=True, corners=None):
    cv2.setNumThreads(1)
    result = []
    for index, original in enumerate(decode(raw)):
        if max(original.shape[:2]) > PREVIEW_SIDE:
            scale = PREVIEW_SIDE / max(original.shape[:2])
            original = cv2.resize(original, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        page_corners = corners if index == 0 else None
        image, transform, metrics = (
            preprocess(original, corners=page_corners) if corrected else (original, np.eye(3), {})
        )
        original_image = encoded_image(original)
        result.append({"original": original_image,
                       "corrected": encoded_image(image) if corrected else original_image,
                       "originalToOcr": transform.tolist(), "geometry": metrics})
    return result


def _apply_worker_cpu_limit():
    with contextlib.suppress(ImportError, ValueError, OSError):
        import resource

        cpu_cap = max(5, min(60, int(os.getenv("RECEIPT_JOB_CPU_SECONDS", "20"))))
        rlimit_fn = getattr(resource, "setrlimit", None)
        rlimit_cpu = getattr(resource, "RLIMIT_CPU", None)
        if callable(rlimit_fn) and rlimit_cpu is not None:
            rlimit_fn(rlimit_cpu, (cpu_cap, cpu_cap))


def main():
    _apply_worker_cpu_limit()
    try:
        corners = None
        if "--corners" in sys.argv:
            idx = sys.argv.index("--corners")
            if idx + 1 >= len(sys.argv):
                raise MediaError("invalid_corners")
            corners = json.loads(sys.argv[idx + 1])
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        response = {"pages": prepare(raw, corrected="--raw" not in sys.argv, corners=corners)}
    except (MediaError, json.JSONDecodeError, ValueError) as exc:
        response = {"error": str(exc) if isinstance(exc, MediaError) else "invalid_corners"}
    sys.stdout.buffer.write(json.dumps(response, separators=(",", ":")).encode("utf-8"))


if __name__ == "__main__":
    main()
