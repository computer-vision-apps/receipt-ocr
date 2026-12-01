"""Optional PaddleOCR engine adapter (Apache-2.0) used in M3 benchmark comparison."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from backend.ocr.base import OcrEngineError, group_tokens_by_y

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PADDLE_PYTHON = ROOT / ".local" / "paddle-bench-venv" / (
    "Scripts/python.exe" if os.name == "nt" else "bin/python"
)


class PaddleOcrEngine:
    """In-process PaddleOCR adapter (Apache-2.0)."""

    def __init__(self, lang: str = "en", ocr_version: str = "PP-OCRv4") -> None:
        self.lang = lang
        self.ocr_version = ocr_version
        self.name = "paddleocr"
        self.version = f"paddleocr 3.7.0 / {ocr_version} ({lang})"
        self._lock = threading.Lock()
        self._ocr: Any = None

    def warmup(self) -> None:
        with self._lock:
            if self._ocr is not None:
                return
            try:
                from paddleocr import PaddleOCR
            except ImportError as exc:
                raise OcrEngineError("ocr_unavailable") from exc
            self._ocr = PaddleOCR(
                ocr_version=self.ocr_version,
                lang=self.lang,
                enable_mkldnn=False,
                use_textline_orientation=False,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
            )

    def recognize_page(self, image: np.ndarray, *, page_index: int = 0) -> list[dict[str, Any]]:
        if image.ndim == 2:
            bgr = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        elif image.shape[2] == 4:
            bgr = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        else:
            bgr = image
        img_h, img_w = bgr.shape[:2]
        self.warmup()
        with self._lock:
            results = list(self._ocr.predict(bgr))
        raw_words: list[dict[str, Any]] = []
        for res in results:
            rec_texts = res.get("rec_texts", []) if isinstance(res, dict) else getattr(res, "rec_texts", [])
            rec_scores = res.get("rec_scores", []) if isinstance(res, dict) else getattr(res, "rec_scores", [])
            rec_polys = res.get("dt_polys", []) if isinstance(res, dict) else getattr(res, "dt_polys", [])
            for text, score, poly in zip(rec_texts, rec_scores, rec_polys, strict=False):
                xs = [int(round(pt[0])) for pt in poly]
                ys = [int(round(pt[1])) for pt in poly]
                x1, x2 = min(xs), max(xs)
                y1, y2 = min(ys), max(ys)
                line_w = max(1, x2 - x1)
                line_h = max(1, y2 - y1)
                parts = str(text).split()
                if not parts:
                    continue
                total_chars = max(1, sum(len(part) for part in parts))
                cursor = 0
                for part in parts:
                    px1 = x1 + int(round(line_w * (cursor / total_chars)))
                    cursor += len(part)
                    px2 = x1 + int(round(line_w * (cursor / total_chars)))
                    raw_words.append(
                        {
                            "text": part,
                            "box": [px1, y1, max(1, px2 - px1), line_h],
                            "confidence": float(score) * 100.0,
                        }
                    )
        return group_tokens_by_y(raw_words, page_index=page_index, image_size=(img_w, img_h))


class PaddleOcrWorkerEngine:
    """Benchmark bridge calling PaddleOCR inside an isolated comparison venv."""

    def __init__(
        self,
        python_path: Path = DEFAULT_PADDLE_PYTHON,
        lang: str = "en",
        ocr_version: str = "PP-OCRv4",
    ) -> None:
        self.python_path = python_path
        self.lang = lang
        self.ocr_version = ocr_version
        self.name = "paddleocr"
        self.version = f"paddleocr 3.7.0 / {ocr_version} ({lang})"
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def warmup(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            if not self.python_path.is_file():
                raise OcrEngineError("ocr_unavailable")
            env = dict(
                os.environ,
                PYTHONPATH=str(ROOT),
                PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True",
                FLAGS_use_mkldnn="0",
            )
            self._proc = subprocess.Popen(
                [str(self.python_path), "-m", "evaluation.paddle_adapter", self.lang, self.ocr_version],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                env=env,
                cwd=str(ROOT),
            )
            assert self._proc.stdout is not None
            ready_line = self._proc.stdout.readline()
            if not ready_line:
                raise OcrEngineError("ocr_unavailable")

    def recognize_page(self, image: np.ndarray, *, page_index: int = 0) -> list[dict[str, Any]]:
        self.warmup()
        ok, buf = cv2.imencode(".png", image)
        if not ok:
            raise OcrEngineError("ocr_failed")
        payload = json.dumps({"png": __import__("base64").b64encode(buf.tobytes()).decode("ascii"), "page": page_index})
        with self._lock:
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(payload + "\n")
            self._proc.stdin.flush()
            out = self._proc.stdout.readline()
        if not out:
            raise OcrEngineError("ocr_failed")
        return list(json.loads(out)["tokens"])

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.write(json.dumps({"stop": True}) + "\n")
                        self._proc.stdin.flush()
                    self._proc.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    self._proc.kill()
            self._proc = None


def _worker_main() -> None:
    import base64

    lang = sys.argv[1] if len(sys.argv) > 1 else "en"
    ocr_version = sys.argv[2] if len(sys.argv) > 2 else "PP-OCRv4"
    real_stdout = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        eng = PaddleOcrEngine(lang=lang, ocr_version=ocr_version)
        eng.warmup()
    print(json.dumps({"ready": True}), file=real_stdout, flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        if req.get("stop"):
            break
        arr = np.frombuffer(base64.b64decode(req["png"]), np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        assert img is not None
        with contextlib.redirect_stdout(sys.stderr):
            toks = eng.recognize_page(img, page_index=int(req.get("page", 0)))
        print(json.dumps({"tokens": toks}), file=real_stdout, flush=True)


if __name__ == "__main__":
    _worker_main()
