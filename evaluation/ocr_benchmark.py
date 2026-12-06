"""Benchmark OCR engines on real CORD v2 receipts: CER, WER, field accuracy, latency, and peak RAM."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from typing import Any

import cv2
import numpy as np

from backend.domain import proposal, token_lines
from backend.geometry import preprocess
from backend.ocr.base import OcrEngineError
from backend.ocr.doctr_engine import DoctrOcrEngine
from evaluation.blind_scoring import (
    BLIND_SPLIT,
    load_blind_manifest,
    load_merge_base,
    require_full_scoring,
    resolve_cache_dir,
    resolve_destinations,
    sha256_hex,
    write_json_atomic,
    write_ocr_cache,
)
from evaluation.paddle_adapter import PaddleOcrWorkerEngine

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = ROOT / ".local" / "datasets" / "cord-v2" / "manifest.json"
DEFAULT_OUTPUT = ROOT / "evaluation" / "ocr_comparison.json"
DEFAULT_BLIND_OUTPUT = ROOT / "evaluation" / "ocr_blind_comparison.json"


def edit_distance(reference: Any, prediction: Any) -> int:
    row = list(range(len(prediction) + 1))
    for left_index, left in enumerate(reference, 1):
        next_row = [left_index]
        for right_index, right in enumerate(prediction, 1):
            next_row.append(
                min(
                    next_row[-1] + 1,
                    row[right_index] + 1,
                    row[right_index - 1] + (left != right),
                )
            )
        row = next_row
    return row[-1]


def invert_point(point: tuple[float, float], matrix: np.ndarray) -> tuple[float, float]:
    """Map an OCR-grid pixel coordinate back to original preview coordinates using inv(originalToOcr)."""
    inv = np.linalg.inv(matrix)
    vec = inv @ np.array([point[0], point[1], 1.0], dtype=np.float64)
    if abs(vec[2]) < 1e-8:
        return point
    return float(vec[0] / vec[2]), float(vec[1] / vec[2])


def filter_tokens_to_valid_regions(
    tokens: list[dict[str, Any]],
    valid_boxes: list[list[int]],
    original_to_ocr: np.ndarray,
    pad: int = 12,
) -> list[dict[str, Any]]:
    """Keep OCR tokens whose center maps into annotated CORD valid_line regions."""
    if not valid_boxes:
        return tokens
    is_identity = bool(np.allclose(original_to_ocr, np.eye(3)))
    inv_matrix = np.eye(3) if is_identity else np.linalg.inv(original_to_ocr)
    kept: list[dict[str, Any]] = []
    for token in tokens:
        x, y, w, h = token["box"]
        cx, cy = x + w / 2.0, y + h / 2.0
        if not is_identity:
            vec = inv_matrix @ np.array([cx, cy, 1.0], dtype=np.float64)
            if abs(vec[2]) >= 1e-8:
                cx, cy = float(vec[0] / vec[2]), float(vec[1] / vec[2])
        if any(
            (bx - pad) <= cx <= (bx + bw + pad) and (by - pad) <= cy <= (by + bh + pad)
            for bx, by, bw, bh in valid_boxes
        ):
            kept.append(token)
    return kept


def item_f1(truth_items: list[dict[str, Any]], pred_items: list[dict[str, Any]]) -> tuple[float, float, float]:
    """Compute bag-of-items F1 matching normalized item name and exact amount."""
    if not truth_items and not pred_items:
        return 1.0, 1.0, 1.0
    if not truth_items or not pred_items:
        return 0.0, 0.0, 0.0

    def norm_name(s: str) -> str:
        # CORD separates menu.cnt from menu.nm, while OCR lines include leading counts like "1 " or "2x ".
        cleaned = re.sub(r"^\d+\s*[xX]?\s+", "", " ".join(s.casefold().split()))
        return cleaned or " ".join(s.casefold().split())

    remaining = list(truth_items)
    tp = 0
    for pred in pred_items:
        p_name = norm_name(pred["name"])
        p_amt = pred["amount"]
        match_idx = None
        for idx, gt in enumerate(remaining):
            if gt["amount"] == p_amt and (
                norm_name(gt["name"]) == p_name
                or edit_distance(norm_name(gt["name"]), p_name) <= max(2, len(norm_name(gt["name"])) // 4)
            ):
                match_idx = idx
                break
        if match_idx is not None:
            tp += 1
            remaining.pop(match_idx)
    prec = tp / len(pred_items)
    rec = tp / len(truth_items)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return prec, rec, f1


def measure_cold_and_ram(engine_name: str, sample_path: Path) -> dict[str, float]:
    """Measure cold startup + single-image inference latency and peak RSS in a fresh subprocess."""
    if engine_name == "paddleocr":
        from evaluation.paddle_adapter import DEFAULT_PADDLE_PYTHON

        code = f"""
import json, psutil, os
from time import perf_counter
import cv2
from evaluation.paddle_adapter import PaddleOcrEngine

p = psutil.Process(os.getpid())
img = cv2.imread({str(sample_path)!r})
t0 = perf_counter()
eng = PaddleOcrEngine()
eng.warmup()
t_warm = perf_counter()
eng.recognize_page(img, page_index=0)
t_cold = perf_counter()
eng.recognize_page(img, page_index=0)
t_second = perf_counter()
mem = p.memory_info()
peak_mib = getattr(mem, "peak_wset", mem.rss) / (1024 * 1024)
rss_mib = mem.rss / (1024 * 1024)
print(json.dumps({{
    "warmupMs": round((t_warm - t0) * 1000, 1),
    "coldTotalMs": round((t_cold - t0) * 1000, 1),
    "warmSingleMs": round((t_second - t_cold) * 1000, 1),
    "rssMiB": round(rss_mib, 1),
    "peakMiB": round(peak_mib, 1),
}}))
"""
        env = dict(os.environ, PYTHONPATH=str(ROOT), PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True")
        proc = subprocess.run(
            [str(DEFAULT_PADDLE_PYTHON), "-c", code],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
            check=True,
        )
        return dict(json.loads(proc.stdout.strip().splitlines()[-1]))

    if engine_name == "tesseract":
        try:
            import pytesseract  # type: ignore[import-untyped]

            t0 = perf_counter()
            img = cv2.imread(str(sample_path))
            pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
            t1 = perf_counter()
            ms = round((t1 - t0) * 1000, 1)
            return {"warmupMs": 0.0, "coldTotalMs": ms, "warmSingleMs": ms, "rssMiB": 0.0, "peakMiB": 0.0}
        except Exception as exc:  # noqa: BLE001
            raise OcrEngineError("tesseract_unavailable_after_removal") from exc

    code = f"""
import json, psutil, os
from time import perf_counter
import cv2
from backend.ocr.doctr_engine import DoctrOcrEngine

p = psutil.Process(os.getpid())
img = cv2.imread({str(sample_path)!r})
t0 = perf_counter()
if {engine_name!r} == "doctr":
    eng = DoctrOcrEngine(det_arch="db_resnet50", reco_arch="crnn_vgg16_bn")
else:
    eng = DoctrOcrEngine(det_arch="fast_tiny", reco_arch="crnn_mobilenet_v3_small")
eng.warmup()
t_warm = perf_counter()
eng.recognize_page(img, page_index=0)
t_cold = perf_counter()
eng.recognize_page(img, page_index=0)
t_second = perf_counter()
mem = p.memory_info()
peak_mib = getattr(mem, "peak_wset", mem.rss) / (1024 * 1024)
rss_mib = mem.rss / (1024 * 1024)
print(json.dumps({{
    "warmupMs": round((t_warm - t0) * 1000, 1),
    "coldTotalMs": round((t_cold - t0) * 1000, 1),
    "warmSingleMs": round((t_second - t_cold) * 1000, 1),
    "rssMiB": round(rss_mib, 1),
    "peakMiB": round(peak_mib, 1),
}}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=True,
    )
    return dict(json.loads(proc.stdout.strip().splitlines()[-1]))


def make_engine(engine_name: str) -> Any:
    if engine_name == "doctr":
        return DoctrOcrEngine(det_arch="db_resnet50", reco_arch="crnn_vgg16_bn")
    if engine_name == "doctr-fast":
        return DoctrOcrEngine(det_arch="fast_tiny", reco_arch="crnn_mobilenet_v3_small")
    if engine_name == "paddleocr":
        return PaddleOcrWorkerEngine()
    raise ValueError(f"Unknown or removed engine: {engine_name}")


def evaluate_engine(
    engine_name: str,
    fixtures: list[dict[str, Any]],
    dataset_root: Path,
    *,
    corrected: bool,
    limit: int | None = None,
    cache_dir: Path | None = None,
    cache_identity: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Score one engine and mode; ``cache_identity`` (split, manifest_sha256) binds any cache it writes."""
    engine = make_engine(engine_name)
    engine.warmup()
    rows = []
    cached_records = []
    subset = fixtures[:limit] if limit else fixtures
    mode_name = "corrected" if corrected else "raw"
    timings_prep: list[float] = []
    timings_ocr: list[float] = []
    for fixture in subset:
        img_path = dataset_root / fixture["path"]
        image = cv2.imread(str(img_path))
        if image is None:
            raise RuntimeError(f"Could not read {img_path}")
        max_side = max(image.shape[:2])
        scale = 1.0
        if max_side > 1500:
            scale = 1500.0 / max_side
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

        t0 = perf_counter()
        if corrected:
            ocr_img, matrix, _ = preprocess(image)
        else:
            ocr_img, matrix = image, np.eye(3)
        t_prep = perf_counter()
        # Scale validLineBoxes to preview coordinates if resized.
        valid_boxes = [
            [round(b[0] * scale), round(b[1] * scale), max(1, round(b[2] * scale)), max(1, round(b[3] * scale))]
            for b in fixture.get("validLineBoxes", [])
        ]
        try:
            tokens = engine.recognize_page(ocr_img, page_index=0)
            failure = None
        except Exception as exc:  # noqa: BLE001
            tokens = []
            failure = str(exc)
        t_done = perf_counter()
        prep_ms = round((t_prep - t0) * 1000, 1)
        ocr_ms = round((t_done - t_prep) * 1000, 1)
        latency_ms = round((t_done - t0) * 1000, 1)
        timings_prep.append(prep_ms)
        timings_ocr.append(ocr_ms)

        expect = " ".join((fixture.get("expectedText") or "").split())
        full_recognized = " ".join(" ".join(tok["text"] for tok in line) for line in token_lines(tokens))
        full_recognized = " ".join(full_recognized.split())
        scoped = filter_tokens_to_valid_regions(tokens, valid_boxes, matrix) if valid_boxes else tokens
        recognized = " ".join(" ".join(tok["text"] for tok in line) for line in token_lines(scoped))
        recognized = " ".join(recognized.split())
        prop = proposal(tokens, fixture["locale"])
        pred = prop["values"]
        truth = fixture["fields"]

        prec, rec, f1 = item_f1(truth["items"], pred["items"])
        row = {
            "id": fixture["id"],
            "hasValidLineBoxes": bool(valid_boxes),
            "charEdits": edit_distance(expect, recognized) if valid_boxes and expect else None,
            "fullPageCharEdits": edit_distance(expect, full_recognized) if expect else None,
            "chars": len(expect),
            "wordEdits": edit_distance(expect.split(), recognized.split()) if valid_boxes and expect else None,
            "fullPageWordEdits": edit_distance(expect.split(), full_recognized.split()) if expect else None,
            "words": len(expect.split()),
            "merchantExact": truth.get("merchant") == pred.get("merchant")
            if truth.get("merchant") is not None
            else None,
            "dateExact": truth.get("date") == pred.get("date") if truth.get("date") is not None else None,
            "totalExact": truth["total"] == pred["total"] if truth["total"] is not None else None,
            "taxExact": truth["tax"] == pred["tax"] if truth["tax"] is not None else None,
            "discountExact": truth["discount"] == pred["discount"] if truth["discount"] is not None else None,
            "itemPrecision": prec,
            "itemRecall": rec,
            "itemF1": f1,
            "discrepancy": bool(prop["differenceMinor"]),
            "prepMs": prep_ms,
            "ocrMs": ocr_ms,
            "latencyMs": latency_ms,
            "failure": failure,
        }
        rows.append(row)
        if cache_dir is not None:
            cached_records.append(
                {
                    "id": fixture["id"],
                    "imageSha256": fixture.get("sha256"),
                    "prepMs": prep_ms,
                    "ocrMs": ocr_ms,
                    "latencyMs": latency_ms,
                    "failure": failure,
                    "charEdits": row["charEdits"],
                    "fullPageCharEdits": row["fullPageCharEdits"],
                    "chars": row["chars"],
                    "wordEdits": row["wordEdits"],
                    "fullPageWordEdits": row["fullPageWordEdits"],
                    "words": row["words"],
                    "tokens": tokens,
                }
            )

    if cache_dir is not None:
        spec = f"{engine_name}_{mode_name}"
        write_ocr_cache(cache_dir / f"{spec}.json", cached_records, spec=spec, **(cache_identity or {}))

    timings = [r["latencyMs"] for r in rows]
    scoped_rows = [r for r in rows if r["charEdits"] is not None and r["chars"]]
    full_rows = [r for r in rows if r["fullPageCharEdits"] is not None and r["chars"]]
    region_cer = (
        round(sum(r["charEdits"] for r in scoped_rows) / max(1, sum(r["chars"] for r in scoped_rows)), 4)
        if scoped_rows
        else None
    )
    region_wer = (
        round(sum(r["wordEdits"] for r in scoped_rows) / max(1, sum(r["words"] for r in scoped_rows)), 4)
        if scoped_rows
        else None
    )
    full_cer = (
        round(sum(r["fullPageCharEdits"] for r in full_rows) / max(1, sum(r["chars"] for r in full_rows)), 4)
        if full_rows
        else None
    )
    full_wer = (
        round(sum(r["fullPageWordEdits"] for r in full_rows) / max(1, sum(r["words"] for r in full_rows)), 4)
        if full_rows
        else None
    )
    merchant_hits = [r["merchantExact"] for r in rows if r["merchantExact"] is not None]
    date_hits = [r["dateExact"] for r in rows if r["dateExact"] is not None]
    total_hits = [r["totalExact"] for r in rows if r["totalExact"] is not None]
    tax_hits = [r["taxExact"] for r in rows if r["taxExact"] is not None]
    disc_hits = [r["discountExact"] for r in rows if r["discountExact"] is not None]
    if hasattr(engine, "close"):
        engine.close()
    cold_stats = measure_cold_and_ram(engine_name, dataset_root / subset[0]["path"])

    return {
        "engine": engine.name,
        "version": engine.version,
        "mode": "corrected" if corrected else "raw",
        "receipts": len(rows),
        "failures": sum(1 for r in rows if r["failure"]),
        "cer": region_cer if region_cer is not None else full_cer,
        "wer": region_wer if region_wer is not None else full_wer,
        "regionScopedCer": region_cer,
        "regionScopedWer": region_wer,
        "fullPageCer": full_cer,
        "fullPageWer": full_wer,
        "merchantAccuracy": round(sum(1 for x in merchant_hits if x) / len(merchant_hits), 4)
        if merchant_hits
        else None,
        "merchantDenominator": len(merchant_hits),
        "dateAccuracy": round(sum(1 for x in date_hits if x) / len(date_hits), 4) if date_hits else None,
        "dateDenominator": len(date_hits),
        "totalAccuracy": round(sum(1 for x in total_hits if x) / len(total_hits), 4) if total_hits else None,
        "totalCorrect": sum(1 for x in total_hits if x),
        "totalDenominator": len(total_hits),
        "taxExact": round(sum(1 for x in tax_hits if x) / len(tax_hits), 4) if tax_hits else None,
        "taxCorrect": sum(1 for x in tax_hits if x),
        "taxDenominator": len(tax_hits),
        "discountExact": round(sum(1 for x in disc_hits if x) / len(disc_hits), 4) if disc_hits else None,
        "discountCorrect": sum(1 for x in disc_hits if x),
        "discountDenominator": len(disc_hits),
        "itemF1": round(sum(r["itemF1"] for r in rows) / len(rows), 4),
        "itemsDenominator": len(rows),
        "prepP50Ms": round(median(timings_prep), 1),
        "ocrP50Ms": round(median(timings_ocr), 1),
        "ocrP95Ms": round(quantiles(timings_ocr, n=20, method="inclusive")[18], 1)
        if len(timings_ocr) > 1
        else timings_ocr[0],
        "warmP50Ms": round(median(timings), 1),
        "warmP95Ms": round(quantiles(timings, n=20, method="inclusive")[18], 1) if len(timings) > 1 else timings[0],
        **cold_stats,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--split", choices=("validation", "test", "blind_test"), default="test")
    parser.add_argument("--engines", nargs="+", default=["doctr-fast", "doctr"])
    parser.add_argument("--modes", nargs="+", choices=("raw", "corrected"), default=["raw", "corrected"])
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="where OCR results are saved for evaluation.extractor_benchmark; blind_test defaults to the shared "
        "blind cache, other splits save nothing unless given",
    )
    parser.add_argument("--merge", action="store_true", help="extend an earlier report scored from the same manifest")
    parser.add_argument("--output", type=Path, default=None, help="blind_test defaults to ocr_blind_comparison.json")
    args = parser.parse_args()

    if args.split == BLIND_SPLIT:
        # A blind score is only evidence if the manifest, its sidecar and every image still match the freeze.
        manifest, manifest_bytes = load_blind_manifest(args.manifest)
    else:
        manifest_bytes = args.manifest.read_bytes()
        sidecar = args.manifest.with_suffix(".sha256")
        if sidecar.is_file():
            expected_sha = sidecar.read_text(encoding="utf-8").strip().split()[0]
            actual_sha = hashlib.sha256(manifest_bytes).hexdigest()
            if actual_sha != expected_sha:
                raise RuntimeError(f"Frozen manifest SHA-256 mismatch for {args.manifest}")
        manifest = json.loads(manifest_bytes)
    manifest_sha = sha256_hex(manifest_bytes)
    require_full_scoring(args.split, args.limit)
    cache_dir = resolve_cache_dir(args.split, args.cache_dir, cord_default=None)
    output = resolve_destinations(
        args.split,
        {"output": args.output},
        cord_defaults={"output": DEFAULT_OUTPUT},
        blind_defaults={"output": DEFAULT_BLIND_OUTPUT},
        manifest_path=args.manifest,
        cache_dir=cache_dir,
    )["output"]
    fixtures = [f for f in manifest["fixtures"] if f["split"] == args.split]
    if args.split == "validation":
        fixtures = [f for f in fixtures if not f.get("excludedFromTuning")]

    results = []
    if args.merge and output.is_file():
        base = load_merge_base(output, split=args.split, manifest_sha256=manifest_sha, receipts=len(fixtures))
        results = list(base["results"])

    for engine_name in args.engines:
        for mode in args.modes:
            count = len(fixtures[: args.limit])
            print(f"Benchmarking {engine_name} ({mode}) on {count} {args.split} receipts...", flush=True)
            res = evaluate_engine(
                engine_name,
                fixtures,
                args.manifest.parent,
                corrected=(mode == "corrected"),
                limit=args.limit,
                cache_dir=cache_dir,
                cache_identity={"split": args.split, "manifest_sha256": manifest_sha},
            )
            results = [r for r in results if not (r["version"] == res["version"] and r["mode"] == res["mode"])]
            results.append(res)
            print(json.dumps(res), flush=True)

    payload = {
        "dataset": manifest.get("dataset"),
        "manifestSha256": manifest_sha,
        "split": args.split,
        **(
            {"labelProvenance": manifest["provenanceCounts"], "disjointFrom": manifest["disjointFrom"]}
            if args.split == "blind_test"
            else {}
        ),
        "hardware": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "python": platform.python_version(),
            "gpuUsed": False,
        },
        "normalization": (
            "Whitespace collapsed, case-sensitive. Reports both oracle region-scoped CER/WER (tokens inside "
            "annotated valid_line boxes + 12 px padding) and unfiltered full-page CER/WER against expectedText."
        ),
        "splitDisclosure": (
            "CORD v2 test split was inspected during round-2 geometry and parser development (post-inspection "
            "evaluation, not blind); see docs/dataset-register.md and evaluation/freeze_blind.py."
        ),
        "results": results,
    }
    write_json_atomic(output, payload)
    print(f"Wrote {output}")


if __name__ == "__main__":
    main()
