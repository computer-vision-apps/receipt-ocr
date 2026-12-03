"""Freeze an immutable blind receipt evaluation manifest from redacted photos and JSON labels."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from PIL import Image

from backend.domain import LOCALES
from evaluation.prepare_cord import dhash

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = ROOT / ".local" / "owner-receipts"
DEFAULT_OUT = ROOT / ".local" / "datasets" / "blind-v1"
DEFAULT_CORD = ROOT / ".local" / "datasets" / "cord-v2" / "manifest.json"
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
ALLOWED_PROVENANCE = {"independent_human", "author_draft"}


class BlindFreezeError(Exception):
    """Raised when blind receipts fail privacy, deduplication, or immutability checks."""


def _find_image(label_path: Path) -> Path:
    for ext in IMAGE_EXTS:
        candidate = label_path.with_suffix(ext)
        if candidate.is_file():
            return candidate
    raise BlindFreezeError(f"Missing receipt image matching {label_path.name}")


def _check_no_exif(image_path: Path) -> tuple[int, int]:
    with Image.open(image_path) as im:
        exif = im.getexif()
        if len(exif) > 0 or im.info.get("exif"):
            raise BlindFreezeError(f"Refusing image with EXIF/GPS metadata: {image_path.name}")
        w, h = im.size
        if not (32 <= min(w, h) <= max(w, h) <= 5000 and w * h <= 6_000_000):
            raise BlindFreezeError(f"Image dimensions out of bounds for {image_path.name}: {w}x{h}")
        return w, h


def _load_cord_fingerprints(cord_manifest: Path) -> tuple[set[str], set[str]]:
    if not cord_manifest.is_file():
        return set(), set()
    data = json.loads(cord_manifest.read_text(encoding="utf-8"))
    shas = {str(item["sha256"]) for item in data.get("fixtures", []) if item.get("sha256")}
    dhashes = {str(item["dhash"]) for item in data.get("fixtures", []) if item.get("dhash")}
    return shas, dhashes


def freeze_blind_set(
    input_dir: Path,
    out_dir: Path,
    *,
    cord_manifest: Path = DEFAULT_CORD,
    allow_author_draft: bool = False,
) -> Path:
    """Validate redacted receipts and lock an immutable blind_test manifest with a SHA-256 sidecar."""
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        raise BlindFreezeError(f"Refusing to overwrite frozen blind manifest: {manifest_path}")
    if not input_dir.is_dir():
        raise BlindFreezeError(f"No blind receipt directory found at {input_dir}")

    labels = sorted(input_dir.glob("*.json"))
    if not labels:
        raise BlindFreezeError(f"No blind label JSON files found in {input_dir}")

    cord_shas, cord_dhashes = _load_cord_fingerprints(cord_manifest)
    seen_shas: set[str] = set()
    seen_dhashes: set[str] = set()
    fixtures: list[dict[str, Any]] = []
    img_out = out_dir / "images"
    img_out.mkdir(parents=True, exist_ok=True)

    for label_path in labels:
        entry = json.loads(label_path.read_text(encoding="utf-8"))
        fid = str(entry.get("id") or label_path.stem)
        locale = str(entry.get("locale") or "")
        if locale not in LOCALES:
            raise BlindFreezeError(f"Unsupported locale {locale!r} in {label_path.name}")
        provenance = str(entry.get("labelProvenance") or "independent_human")
        if provenance not in ALLOWED_PROVENANCE:
            raise BlindFreezeError(f"Invalid labelProvenance {provenance!r} in {label_path.name}")
        if provenance == "author_draft" and not allow_author_draft:
            raise BlindFreezeError(f"Author-draft label rejected for blind freeze: {label_path.name}")

        img_src = _find_image(label_path)
        width, height = _check_no_exif(img_src)
        raw = img_src.read_bytes()
        img_sha = hashlib.sha256(raw).hexdigest()
        img_dhash = dhash(raw)
        if img_sha in seen_shas or img_sha in cord_shas or img_dhash in seen_dhashes or img_dhash in cord_dhashes:
            raise BlindFreezeError(f"Duplicate or overlapping image detected for {img_src.name}")
        seen_shas.add(img_sha)
        seen_dhashes.add(img_dhash)

        rel_path = f"images/{fid}{img_src.suffix.lower()}"
        (out_dir / rel_path).write_bytes(raw)
        fields = entry["fields"]
        fixtures.append(
            {
                "id": fid,
                "split": "blind_test",
                "frozen": True,
                "storeGroup": str(entry.get("storeGroup") or fid),
                "condition": str(entry.get("condition") or "unknown"),
                "locale": locale,
                "currency": LOCALES[locale],
                "labelProvenance": provenance,
                "path": rel_path,
                "sha256": img_sha,
                "dhash": img_dhash,
                "width": width,
                "height": height,
                "expectedText": str(entry.get("expectedText") or ""),
                "validLineBoxes": [],
                "fields": fields,
            }
        )

    manifest = {
        "version": 1,
        "dataset": "blind-receipts",
        "split": "blind_test",
        "frozen": True,
        "provenanceCounts": {
            kind: sum(1 for item in fixtures if item["labelProvenance"] == kind) for kind in sorted(ALLOWED_PROVENANCE)
        },
        "fixtures": fixtures,
    }
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    manifest_path.write_bytes(encoded)
    sidecar = manifest_path.with_suffix(".sha256")
    sidecar.write_text(f"{hashlib.sha256(encoded).hexdigest()}  manifest.json\n", encoding="utf-8")
    return manifest_path


def verify_frozen_manifest(manifest_path: Path) -> dict[str, Any]:
    """Verify immutable SHA-256 sidecar before running blind evaluation."""
    sidecar = manifest_path.with_suffix(".sha256")
    if not manifest_path.is_file() or not sidecar.is_file():
        raise BlindFreezeError(f"Missing frozen blind manifest or checksum sidecar: {manifest_path}")
    expected = sidecar.read_text(encoding="utf-8").strip().split()[0]
    raw = manifest_path.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise BlindFreezeError(f"Frozen manifest tampered: expected {expected}, got {actual}")
    return dict(json.loads(raw))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--cord-manifest", type=Path, default=DEFAULT_CORD)
    parser.add_argument("--allow-author-draft", action="store_true")
    parser.add_argument("--verify-only", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        if args.verify_only is not None:
            manifest = verify_frozen_manifest(args.verify_only)
            print(json.dumps({"verified": True, "fixtures": len(manifest.get("fixtures", []))}))
            return 0
        out = freeze_blind_set(
            args.input_dir,
            args.out_dir,
            cord_manifest=args.cord_manifest,
            allow_author_draft=args.allow_author_draft,
        )
        print(f"Froze blind manifest: {out}")
        return 0
    except BlindFreezeError as exc:
        print(f"Blind freeze blocked: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
