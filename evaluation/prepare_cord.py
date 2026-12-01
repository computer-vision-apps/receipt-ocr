"""Prepare verified CORD v2 validation and frozen test splits into .local/datasets/cord-v2."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
from PIL import Image

from evaluation.download_cord import CORD_V2_FILES, sha256_file

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RAW = ROOT / ".local" / "datasets" / "cord-v2" / "raw"
DEFAULT_OUT = ROOT / ".local" / "datasets" / "cord-v2"


def dhash(image_bytes: bytes) -> str:
    """Compute a 64-bit difference hash to check cross-split near-duplicate photos."""
    with Image.open(BytesIO(image_bytes)) as img:
        gray = np.asarray(img.convert("L").resize((9, 8), Image.Resampling.BILINEAR))
    diff = gray[:, 1:] > gray[:, :-1]
    bits = "".join("1" if val else "0" for val in diff.ravel())
    return f"{int(bits, 2):016x}"


def parse_cord_idr(raw: Any) -> int | None:
    """Parse CORD ground-truth Rupiah string (or list of strings) into integer Rupiah."""
    if raw is None:
        return None
    if isinstance(raw, list):
        parts = [parse_cord_idr(item) for item in raw]
        nums = [p for p in parts if p is not None]
        return sum(nums) if nums else None
    text = str(raw).strip()
    if not text or "%" in text:
        return None
    cleaned = re.sub(r"(?:rp\.?|idr|[()\s])", "", text, flags=re.IGNORECASE)
    if not cleaned:
        return None
    # Handle trailing .00 or fractional .73 vs Indonesian thousands separators.
    neg = cleaned.startswith("-")
    cleaned = cleaned.lstrip("-+")
    if re.fullmatch(r"\d+[.,]\d{2}", cleaned) and not re.fullmatch(r"\d{1,3}[.,]\d{3}", cleaned):
        normalized = cleaned.replace(",", ".")
    else:
        # Remove thousands separators (dots or commas in 3-digit groups or mixed).
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
            normalized = re.sub(r"[.,]", "", cleaned)
        elif re.fullmatch(r"\d+(?:[.,]\d{2})?", cleaned):
            normalized = cleaned.replace(",", ".")
        else:
            digits = re.sub(r"[^0-9]", "", cleaned)
            if not digits:
                return None
            normalized = digits
    try:
        val = int(Decimal(normalized).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return None
    return -val if neg and val != 0 else val


def quad_to_points(quad: dict[str, Any]) -> list[list[float]] | None:
    keys = ("x1", "y1", "x2", "y2", "x3", "y3", "x4", "y4")
    if not quad or not all(k in quad for k in keys):
        return None
    return [
        [float(quad["x1"]), float(quad["y1"])],
        [float(quad["x2"]), float(quad["y2"])],
        [float(quad["x3"]), float(quad["y3"])],
        [float(quad["x4"]), float(quad["y4"])],
    ]


def extract_lines(valid_line: list[dict[str, Any]]) -> tuple[str, list[list[int]]]:
    """Reconstruct reading-order text lines and word bounding boxes from CORD valid_line."""
    rows: dict[int, list[tuple[int, int, str, list[int]]]] = {}
    boxes: list[list[int]] = []
    for entry in valid_line:
        for word in entry.get("words", []):
            txt = (word.get("text") or "").strip()
            if not txt:
                continue
            q = word.get("quad") or {}
            xs = [int(q.get(k, 0)) for k in ("x1", "x2", "x3", "x4")]
            ys = [int(q.get(k, 0)) for k in ("y1", "y2", "y3", "y4")]
            left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
            w, h = max(1, right - left), max(1, bottom - top)
            box = [left, top, w, h]
            boxes.append(box)
            row_id = int(word.get("row_id", 0))
            rows.setdefault(row_id, []).append((top, left, txt, box))
    ordered_rows = sorted(rows.values(), key=lambda items: (min(i[0] for i in items), min(i[1] for i in items)))
    lines_text = [" ".join(item[2] for item in sorted(row, key=lambda x: x[1])) for row in ordered_rows]
    return "\n".join(lines_text), boxes


def extract_fields(gt_parse: dict[str, Any]) -> dict[str, Any]:
    raw_menu = gt_parse.get("menu", [])
    if isinstance(raw_menu, dict):
        raw_menu = [raw_menu]
    items: list[dict[str, Any]] = []
    item_discount = 0
    for item in raw_menu if isinstance(raw_menu, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("nm") or "").strip()
        amount = parse_cord_idr(item.get("price"))
        if amount is None:
            amount = parse_cord_idr(item.get("unitprice"))
        disc = parse_cord_idr(item.get("discountprice"))
        if disc is not None:
            item_discount += abs(disc)
        if name and amount is not None:
            items.append({"name": name, "amount": amount})

    sub = gt_parse.get("sub_total") or {}
    if not isinstance(sub, dict):
        sub = {}
    tot = gt_parse.get("total") or {}
    if not isinstance(tot, dict):
        tot = {}

    tax = parse_cord_idr(sub.get("tax_price"))
    sub_disc = parse_cord_idr(sub.get("discount_price"))
    total_disc = (abs(sub_disc) if sub_disc is not None else 0) + item_discount
    discount = total_disc if (sub_disc is not None or item_discount > 0) else None
    service = parse_cord_idr(sub.get("service_price"))
    total = parse_cord_idr(tot.get("total_price"))

    return {
        "merchant": None,
        "date": None,
        "tax": tax,
        "discount": discount,
        "service": service,
        "total": total,
        "items": items,
    }


def prepare(raw_dir: Path, out_dir: Path) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    split_hashes: dict[str, set[str]] = {"validation": set(), "test": set()}
    split_dhashes: dict[str, set[str]] = {"validation": set(), "test": set()}

    for split in ("validation", "test"):
        spec = CORD_V2_FILES[split]
        parquet_path = raw_dir / str(spec["filename"])
        if not parquet_path.is_file():
            raise FileNotFoundError(f"Missing {parquet_path}; run evaluation.download_cord first.")
        actual_hash = sha256_file(parquet_path)
        if actual_hash != spec["sha256"]:
            raise RuntimeError(f"Parquet SHA-256 mismatch for {split}: {actual_hash}")

        table = pq.read_table(parquet_path)
        images = table["image"].to_pylist()
        truths = table["ground_truth"].to_pylist()
        img_dir = out_dir / "images" / split
        img_dir.mkdir(parents=True, exist_ok=True)

        for idx, (img_rec, gt_json) in enumerate(zip(images, truths, strict=True)):
            img_bytes = img_rec["bytes"]
            img_sha = hashlib.sha256(img_bytes).hexdigest()
            img_dhash = dhash(img_bytes)
            split_hashes[split].add(img_sha)
            split_dhashes[split].add(img_dhash)

            ext = ".png" if img_bytes.startswith(b"\x89PNG") else ".jpg"
            rel_path = f"images/{split}/cord-{split}-{idx:03d}{ext}"
            target = out_dir / rel_path
            target.write_bytes(img_bytes)

            gt = json.loads(gt_json)
            expected_text, valid_boxes = extract_lines(gt.get("valid_line", []))
            fields = extract_fields(gt.get("gt_parse", {}))
            meta = gt.get("meta") or {}
            img_size = meta.get("image_size") or {}
            entries.append(
                {
                    "id": f"cord-{split}-{idx:03d}",
                    "split": split,
                    "frozen": split == "test",
                    "locale": "id-ID",
                    "currency": "IDR",
                    "imageId": meta.get("image_id", idx),
                    "path": rel_path,
                    "sha256": img_sha,
                    "dhash": img_dhash,
                    "width": int(img_size.get("width", 0)),
                    "height": int(img_size.get("height", 0)),
                    "roi": quad_to_points(gt.get("roi")),
                    "expectedText": expected_text,
                    "validLineBoxes": valid_boxes,
                    "fields": fields,
                }
            )

    exact_overlap = len(split_hashes["validation"] & split_hashes["test"])
    overlap_dhashes = split_dhashes["validation"] & split_dhashes["test"]
    dhash_overlap = len(overlap_dhashes)
    if exact_overlap != 0:
        raise RuntimeError(f"Detected {exact_overlap} overlapping images between validation and test splits!")

    excluded_val = 0
    for entry in entries:
        is_dup = entry["split"] == "validation" and entry["dhash"] in overlap_dhashes
        entry["excludedFromTuning"] = is_dup
        if is_dup:
            excluded_val += 1

    manifest = {
        "version": 1,
        "dataset": "naver-clova-ix/cord-v2",
        "license": "CC BY 4.0",
        "removedClasses": ["store_info", "payment_info", "etc"],
        "splitCheck": {
            "validationCount": sum(1 for e in entries if e["split"] == "validation"),
            "validationUsableCount": sum(
                1 for e in entries if e["split"] == "validation" and not e["excludedFromTuning"]
            ),
            "excludedValidationDuplicates": excluded_val,
            "testCount": sum(1 for e in entries if e["split"] == "test"),
            "exactImageOverlap": exact_overlap,
            "exactDhashOverlap": dhash_overlap,
            "testFrozen": True,
        },
        "parquetSha256": {split: CORD_V2_FILES[split]["sha256"] for split in ("validation", "test")},
        "fixtures": entries,
    }
    out_path = out_dir / "manifest.json"
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    manifest = prepare(args.raw, args.out)
    print(json.dumps(manifest["splitCheck"], indent=2))


if __name__ == "__main__":
    main()
