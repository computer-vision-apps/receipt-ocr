"""CLI to download, SHA-256 verify, and warm pinned local OCR and optional Donut weights."""

from __future__ import annotations

import argparse
import json
import sys

from backend.extractors.donut_extractor import DonutExtractor
from backend.model_assets import (
    prepare_doctr_assets,
    prepare_donut_assets,
    verify_doctr_assets,
    verify_donut_assets,
)
from backend.ocr.doctr_engine import DoctrOcrEngine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify cached assets only without downloading.")
    parser.add_argument("--include-donut", action="store_true", help="Also prepare optional Donut weights (~810 MB).")
    parser.add_argument("--all-ocr", action="store_true", help="Also prepare comparison db_resnet50 + crnn_vgg16_bn.")
    parser.add_argument("--no-load", action="store_true", help="Verify SHA-256 digests without loading weights in RAM.")
    args = parser.parse_args(argv)

    if not args.check:
        arches: tuple[str, ...] = (
            ("fast_tiny", "crnn_mobilenet_v3_small", "db_resnet50", "crnn_vgg16_bn")
            if args.all_ocr
            else ("fast_tiny", "crnn_mobilenet_v3_small")
        )
        prepare_doctr_assets(arches)
        if args.include_donut:
            prepare_donut_assets()

    ocr_status = verify_doctr_assets(fast=False)
    comp_status = verify_doctr_assets("db_resnet50", "crnn_vgg16_bn", fast=False) if args.all_ocr else None
    donut_status = verify_donut_assets(fast=False)

    if ocr_status["ready"] and not args.no_load:
        DoctrOcrEngine().warmup()
    if args.include_donut and donut_status["ready"] and not args.no_load:
        DonutExtractor().warmup()

    summary: dict[str, object] = {"ocr": ocr_status, "donut": donut_status}
    if comp_status is not None:
        summary["ocrComparison"] = comp_status
    print(json.dumps(summary, indent=2))

    ok = bool(ocr_status["ready"])
    if args.all_ocr and comp_status is not None:
        ok = ok and bool(comp_status["ready"])
    if args.include_donut:
        ok = ok and bool(donut_status["ready"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
