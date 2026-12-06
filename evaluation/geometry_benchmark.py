"""Evaluate and tune page-quad corner detection and OCR preprocessing against CORD GT ROI polygons."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from backend.domain import token_lines
from backend.geometry import order_quad, page_quad, preprocess
from backend.ocr.doctr_engine import DoctrOcrEngine
from evaluation.ocr_benchmark import edit_distance, filter_tokens_to_valid_regions

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = ROOT / ".local" / "datasets" / "cord-v2" / "manifest.json"


def polygon_iou(pred: np.ndarray, truth: np.ndarray, shape: tuple[int, int]) -> float:
    h, w = shape
    mask_p = np.zeros((h, w), dtype=np.uint8)
    mask_t = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask_p, [np.round(pred).astype(np.int32)], 1)
    cv2.fillPoly(mask_t, [np.round(truth).astype(np.int32)], 1)
    inter = int(np.logical_and(mask_p, mask_t).sum())
    union = int(np.logical_or(mask_p, mask_t).sum())
    return inter / max(1, union)


def corner_error_norm(pred: np.ndarray, truth: np.ndarray, shape: tuple[int, int]) -> float:
    diag = float(np.hypot(shape[1], shape[0]))
    p = order_quad(pred.astype(np.float32))
    t = order_quad(truth.astype(np.float32))
    if p is None or t is None:
        return 1.0
    return float(np.mean(np.linalg.norm(p - t, axis=1)) / max(1.0, diag))


def evaluate_geometry(
    fixtures: list[dict[str, Any]],
    dataset_root: Path,
    *,
    run_ocr: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    subset = fixtures[:limit] if limit else fixtures
    roi_ious: list[float] = []
    roi_errs: list[float] = []
    detected_with_roi = 0
    roi_total = 0
    detected_no_roi = 0
    no_roi_total = 0

    engine = DoctrOcrEngine(det_arch="fast_tiny", reco_arch="crnn_mobilenet_v3_small") if run_ocr else None
    raw_ce = raw_ch = raw_we = raw_w = 0
    raw_full_ce = raw_full_we = 0
    cor_ce = cor_ch = cor_we = cor_w = 0
    cor_full_ce = cor_full_we = 0

    for item in subset:
        img = cv2.imread(str(dataset_root / item["path"]))
        if img is None:
            continue
        max_side = max(img.shape[:2])
        scale = 1.0
        if max_side > 1500:
            scale = 1500.0 / max_side
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        quad = page_quad(img)
        roi = item.get("roi")
        if roi:
            roi_total += 1
            truth = np.array(roi, dtype=np.float32) * scale
            if quad is not None:
                detected_with_roi += 1
                roi_ious.append(polygon_iou(quad, truth, gray.shape))
                roi_errs.append(corner_error_norm(quad, truth, gray.shape))
        else:
            no_roi_total += 1
            if quad is not None:
                detected_no_roi += 1

        if engine is not None:
            valid_boxes = [
                [round(b[0] * scale), round(b[1] * scale), max(1, round(b[2] * scale)), max(1, round(b[3] * scale))]
                for b in item.get("validLineBoxes", [])
            ]
            expect = " ".join(item["expectedText"].split())

            t_raw = engine.recognize_page(img, page_index=0)
            full_raw = " ".join(" ".join(tok["text"] for tok in line) for line in token_lines(t_raw))
            full_raw = " ".join(full_raw.split())
            s_raw = filter_tokens_to_valid_regions(t_raw, valid_boxes, np.eye(3))
            rec_raw = " ".join(" ".join(tok["text"] for tok in line) for line in token_lines(s_raw))
            rec_raw = " ".join(rec_raw.split())
            raw_ce += edit_distance(expect, rec_raw)
            raw_full_ce += edit_distance(expect, full_raw)
            raw_ch += len(expect)
            raw_we += edit_distance(expect.split(), rec_raw.split())
            raw_full_we += edit_distance(expect.split(), full_raw.split())
            raw_w += len(expect.split())

            cor_img, matrix, _ = preprocess(img)
            t_cor = engine.recognize_page(cor_img, page_index=0)
            full_cor = " ".join(" ".join(tok["text"] for tok in line) for line in token_lines(t_cor))
            full_cor = " ".join(full_cor.split())
            s_cor = filter_tokens_to_valid_regions(t_cor, valid_boxes, matrix)
            rec_cor = " ".join(" ".join(tok["text"] for tok in line) for line in token_lines(s_cor))
            rec_cor = " ".join(rec_cor.split())
            cor_ce += edit_distance(expect, rec_cor)
            cor_full_ce += edit_distance(expect, full_cor)
            cor_ch += len(expect)
            cor_we += edit_distance(expect.split(), rec_cor.split())
            cor_full_we += edit_distance(expect.split(), full_cor.split())
            cor_w += len(expect.split())

    summary: dict[str, Any] = {
        "total": len(subset),
        "roiTotal": roi_total,
        "detectedWithRoi": detected_with_roi,
        "roiRecall": round(detected_with_roi / max(1, roi_total), 4),
        "iouGe70Share": round(sum(1 for x in roi_ious if x >= 0.70) / max(1, roi_total), 4),
        "meanIouDetected": round(sum(roi_ious) / len(roi_ious), 4) if roi_ious else None,
        "meanNormCornerErr": round(sum(roi_errs) / len(roi_errs), 4) if roi_errs else None,
        "noRoiTotal": no_roi_total,
        "detectedNoRoi": detected_no_roi,
    }
    if engine is not None:
        summary.update(
            {
                "rawRegionScopedCer": round(raw_ce / max(1, raw_ch), 4),
                "rawRegionScopedWer": round(raw_we / max(1, raw_w), 4),
                "rawFullPageCer": round(raw_full_ce / max(1, raw_ch), 4),
                "rawFullPageWer": round(raw_full_we / max(1, raw_w), 4),
                "correctedRegionScopedCer": round(cor_ce / max(1, cor_ch), 4),
                "correctedRegionScopedWer": round(cor_we / max(1, cor_w), 4),
                "correctedFullPageCer": round(cor_full_ce / max(1, cor_ch), 4),
                "correctedFullPageWer": round(cor_full_we / max(1, cor_w), 4),
            }
        )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--split", choices=("validation", "test"), default="validation")
    parser.add_argument("--run-ocr", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_bytes())
    fixtures = [f for f in manifest["fixtures"] if f["split"] == args.split]
    if args.split == "validation":
        fixtures = [f for f in fixtures if not f.get("excludedFromTuning")]
    res = evaluate_geometry(fixtures, args.manifest.parent, run_ocr=args.run_ocr, limit=args.limit)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
