"""In-process docTR OCR engine (Apache-2.0)."""

from __future__ import annotations

import threading
from functools import lru_cache
from typing import Any

import cv2
import numpy as np

from backend.model_assets import verify_doctr_assets
from backend.ocr.base import OcrEngineError, group_tokens_by_y


class DoctrOcrEngine:
    """Thread-safe, lazily loaded docTR OCR engine running offline from verified local weights."""

    def __init__(
        self,
        *,
        det_arch: str = "fast_tiny",
        reco_arch: str = "crnn_mobilenet_v3_small",
        assume_straight_pages: bool = True,
    ) -> None:
        self.det_arch = det_arch
        self.reco_arch = reco_arch
        self.assume_straight_pages = assume_straight_pages
        self.name = "doctr"
        self.version = f"python-doctr 1.2.0 / {det_arch} + {reco_arch}"
        self._lock = threading.Lock()
        self._predictor: Any = None

    def readiness(self, *, fast: bool = True) -> dict[str, Any]:
        status = verify_doctr_assets(self.det_arch, self.reco_arch, fast=fast)
        return {"engine": self.name, "version": self.version, **status}

    def warmup(self) -> None:
        with self._lock:
            if self._predictor is not None:
                return
            status = verify_doctr_assets(self.det_arch, self.reco_arch, fast=False)
            if not status["ready"]:
                code = {
                    "runtime_unavailable": "ocr_unavailable",
                    "missing_weights": "ocr_model_missing",
                    "corrupt_weights": "ocr_model_corrupt",
                }.get(status["status"], "ocr_unavailable")
                raise OcrEngineError(code)
            try:
                import torch
                from doctr.models import detection, ocr_predictor, recognition
                from doctr.models.detection.fast import reparameterize
            except ImportError as exc:
                raise OcrEngineError("ocr_unavailable") from exc
            if not torch.cuda.is_available():
                torch.set_num_threads(max(1, min(4, torch.get_num_threads())))

            det_model = detection.__dict__[self.det_arch](
                pretrained=False,
                pretrained_backbone=False,
                assume_straight_pages=self.assume_straight_pages,
            )
            det_state = torch.load(status["paths"]["det"], map_location="cpu", weights_only=True)
            det_model.load_state_dict(det_state)
            if isinstance(det_model, detection.FAST):
                det_model = reparameterize(det_model)

            reco_model = recognition.__dict__[self.reco_arch](
                pretrained=False,
                pretrained_backbone=False,
            )
            reco_state = torch.load(status["paths"]["reco"], map_location="cpu", weights_only=True)
            reco_model.load_state_dict(reco_state)

            self._predictor = ocr_predictor(
                det_arch=det_model,
                reco_arch=reco_model,
                pretrained=False,
                pretrained_backbone=False,
                assume_straight_pages=self.assume_straight_pages,
            )

    def recognize_page(self, image: np.ndarray, *, page_index: int = 0) -> list[dict[str, Any]]:
        if image.ndim == 2:
            rgb = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)
        elif image.shape[2] == 4:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
        else:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        img_h, img_w = rgb.shape[:2]
        self.warmup()
        with self._lock:
            doc = self._predictor([rgb])
        raw_words: list[dict[str, Any]] = []
        for page in doc.pages:
            for block in page.blocks:
                for line in block.lines:
                    for word in line.words:
                        geom = word.geometry
                        if self.assume_straight_pages:
                            (xmin, ymin), (xmax, ymax) = geom
                        else:
                            xs = [pt[0] for pt in geom]
                            ys = [pt[1] for pt in geom]
                            xmin, xmax = min(xs), max(xs)
                            ymin, ymax = min(ys), max(ys)
                        x1 = int(round(float(xmin) * img_w))
                        y1 = int(round(float(ymin) * img_h))
                        x2 = int(round(float(xmax) * img_w))
                        y2 = int(round(float(ymax) * img_h))
                        raw_words.append(
                            {
                                "text": word.value,
                                "box": [x1, y1, max(1, x2 - x1), max(1, y2 - y1)],
                                "confidence": float(word.confidence) * 100.0,
                            }
                        )
        return group_tokens_by_y(raw_words, page_index=page_index, image_size=(img_w, img_h))


@lru_cache(maxsize=1)
def default_ocr_engine() -> DoctrOcrEngine:
    """Return the process-wide default docTR OCR engine loaded once per worker."""
    return DoctrOcrEngine()
