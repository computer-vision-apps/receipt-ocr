"""Freeze an immutable blind receipt evaluation manifest from redacted photos and JSON labels.

A blind split is only worth scoring if its claims can be checked later, so the freeze refuses to guess: every label
names its provenance, a CORD comparison register must be available to back the "disjoint from CORD" claim, ids are
unique and cannot leave the output folder, and verification re-hashes the manifest and every image.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from backend.domain import LOCALES
from evaluation.fingerprint import dhash

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = ROOT / ".local" / "owner-receipts"
DEFAULT_OUT = ROOT / ".local" / "datasets" / "blind-v1"
DEFAULT_CORD = ROOT / ".local" / "datasets" / "cord-v2" / "manifest.json"
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
ALLOWED_PROVENANCE = {"independent_human", "author_draft"}
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
DHASH_PATTERN = re.compile(r"^[0-9a-f]{16}$")
MAX_IMAGE_BYTES = 25_000_000


class BlindFreezeError(Exception):
    """Raised when blind receipts fail privacy, deduplication, or immutability checks."""


def _find_image(label_path: Path) -> Path:
    found = [label_path.with_suffix(ext) for ext in IMAGE_EXTS if label_path.with_suffix(ext).is_file()]
    if not found:
        raise BlindFreezeError(f"Missing receipt image matching {label_path.name}")
    if len(found) > 1:
        names = ", ".join(sorted(p.name for p in found))
        raise BlindFreezeError(f"{label_path.name} matches more than one image ({names}); keep exactly one")
    return found[0]


def _check_no_exif(image_path: Path) -> tuple[int, int]:
    with Image.open(image_path) as im:
        exif = im.getexif()
        if len(exif) > 0 or im.info.get("exif"):
            raise BlindFreezeError(f"Refusing image with EXIF/GPS metadata: {image_path.name}")
        w, h = im.size
        if not (32 <= min(w, h) <= max(w, h) <= 5000 and w * h <= 6_000_000):
            raise BlindFreezeError(f"Image dimensions out of bounds for {image_path.name}: {w}x{h}")
        return w, h


def _load_comparison_register(path: Path) -> tuple[set[str], set[str], str]:
    """Return the CORD image fingerprints a blind set must not share, plus the register's own SHA-256.

    The register is what makes "disjoint from CORD" checkable, so a missing or unusable one is an error rather than
    an empty set.
    """
    hint = "prepare it with `python -m evaluation.prepare_cord` or pass --cord-manifest"
    if not path.is_file():
        raise BlindFreezeError(f"CORD comparison register not found at {path}; {hint}")
    raw = path.read_bytes()
    try:
        fixtures = json.loads(raw).get("fixtures")
    except (ValueError, AttributeError) as exc:
        raise BlindFreezeError(f"CORD comparison register at {path} is not valid manifest JSON; {hint}") from exc
    if not isinstance(fixtures, list) or not fixtures:
        raise BlindFreezeError(f"CORD comparison register at {path} lists no fingerprints; {hint}")
    for number, item in enumerate(fixtures, 1):
        valid = (
            isinstance(item, dict)
            and SHA256_PATTERN.fullmatch(str(item.get("sha256", "")))
            and DHASH_PATTERN.fullmatch(str(item.get("dhash", "")))
        )
        if not valid:
            raise BlindFreezeError(
                f"CORD comparison register at {path} has a malformed fingerprint (entry {number}): "
                f"expected a 64-digit lowercase SHA-256 and a 16-digit lowercase dHash; {hint}"
            )
    shas = {str(item["sha256"]) for item in fixtures}
    dhashes = {str(item["dhash"]) for item in fixtures}
    return shas, dhashes, hashlib.sha256(raw).hexdigest()


def _label_id(entry: dict[str, Any], label_path: Path) -> str:
    fid = str(entry.get("id") or label_path.stem)
    if not ID_PATTERN.fullmatch(fid):
        raise BlindFreezeError(f"Invalid id {fid!r} in {label_path.name}: use letters, digits, '-' and '_' only")
    return fid


def _label_provenance(entry: dict[str, Any], label_path: Path, allow_author_draft: bool) -> str:
    provenance = entry.get("labelProvenance")
    if provenance is None:
        raise BlindFreezeError(f"Missing labelProvenance in {label_path.name}; it is never assumed")
    if provenance not in ALLOWED_PROVENANCE:
        raise BlindFreezeError(f"Invalid labelProvenance {provenance!r} in {label_path.name}")
    if provenance == "author_draft" and not allow_author_draft:
        raise BlindFreezeError(f"Author-draft label rejected for blind freeze: {label_path.name}")
    return str(provenance)


def _tally(fixtures: list[dict[str, Any]]) -> dict[str, int]:
    return {kind: sum(1 for item in fixtures if item["labelProvenance"] == kind) for kind in sorted(ALLOWED_PROVENANCE)}


def freeze_blind_set(
    input_dir: Path,
    out_dir: Path,
    *,
    cord_manifest: Path = DEFAULT_CORD,
    allow_author_draft: bool = False,
) -> Path:
    """Validate redacted receipts and lock an immutable blind_test manifest with a SHA-256 sidecar.

    Everything is checked before anything is written, so a refused freeze leaves no partial output.
    """
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        raise BlindFreezeError(f"Refusing to overwrite frozen blind manifest: {manifest_path}")
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise BlindFreezeError(f"Output folder {out_dir} is not empty and holds no frozen manifest; use a new folder")
    if not input_dir.is_dir():
        raise BlindFreezeError(f"No blind receipt directory found at {input_dir}")

    labels = sorted(input_dir.glob("*.json"))
    if not labels:
        raise BlindFreezeError(f"No blind label JSON files found in {input_dir}")

    cord_shas, cord_dhashes, register_sha = _load_comparison_register(cord_manifest)
    seen_shas: set[str] = set()
    seen_dhashes: set[str] = set()
    seen_ids: set[str] = set()
    fixtures: list[dict[str, Any]] = []
    images: list[tuple[str, bytes]] = []

    for label_path in labels:
        entry = json.loads(label_path.read_text(encoding="utf-8"))
        fid = _label_id(entry, label_path)
        if fid.lower() in seen_ids:
            raise BlindFreezeError(f"Duplicate id {fid!r} in {label_path.name}")
        seen_ids.add(fid.lower())
        locale = str(entry.get("locale") or "")
        if locale not in LOCALES:
            raise BlindFreezeError(f"Unsupported locale {locale!r} in {label_path.name}")
        provenance = _label_provenance(entry, label_path, allow_author_draft)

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
        images.append((rel_path, raw))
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
                "fields": entry["fields"],
            }
        )

    manifest = {
        "version": 1,
        "dataset": "blind-receipts",
        "split": "blind_test",
        "frozen": True,
        "provenanceCounts": _tally(fixtures),
        "disjointFrom": {"dataset": "cord-v2", "manifestSha256": register_sha, "fingerprints": len(cord_shas)},
        "fixtures": fixtures,
    }
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _publish_staged(out_dir, images, encoded)
    return manifest_path


def _write_sidecar(manifest_path: Path, encoded: bytes) -> None:
    sidecar = manifest_path.with_suffix(".sha256")
    sidecar.write_text(f"{hashlib.sha256(encoded).hexdigest()}  manifest.json\n", encoding="utf-8")


def _publish_staged(out_dir: Path, images: list[tuple[str, bytes]], encoded_manifest: bytes) -> None:
    """Write the whole set beside ``out_dir`` and move it into place with one rename.

    A failure at any point removes the staging folder and leaves ``out_dir`` as it was, so a retry starts clean and
    a set that was already valid is never replaced or half-written.
    """
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}-staging-", dir=out_dir.parent))
    try:
        (staging / "images").mkdir()
        for rel_path, raw in images:
            with (staging / rel_path).open("xb") as handle:  # "x": never replace a file that is already there
                handle.write(raw)
        (staging / "manifest.json").write_bytes(encoded_manifest)
        _write_sidecar(staging / "manifest.json", encoded_manifest)
        if out_dir.is_dir():
            out_dir.rmdir()  # only an empty folder gets here; the check above refused anything else
        staging.rename(out_dir)
    except OSError as exc:
        raise BlindFreezeError(f"Could not save the blind set to {out_dir}; nothing was published ({exc})") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _read_expected_checksum(manifest_path: Path) -> str:
    sidecar = manifest_path.with_suffix(".sha256")
    if not manifest_path.is_file() or not sidecar.is_file():
        raise BlindFreezeError(f"Missing frozen blind manifest or checksum sidecar: {manifest_path}")
    parts = sidecar.read_text(encoding="utf-8").strip().split()
    if not parts or not SHA256_PATTERN.fullmatch(parts[0]):
        raise BlindFreezeError(f"Checksum sidecar for {manifest_path.name} does not hold a SHA-256")
    return parts[0]


def _verify_fixture_image(base: Path, item: dict[str, Any]) -> None:
    fid = str(item.get("id"))
    target = (base / str(item.get("path", ""))).resolve()
    if not target.is_relative_to(base):
        raise BlindFreezeError(f"Image path for {fid} points outside the frozen folder")
    if not target.is_file():
        raise BlindFreezeError(f"Image for {fid} is missing: {item.get('path')}")
    if target.stat().st_size > MAX_IMAGE_BYTES:
        raise BlindFreezeError(f"Image for {fid} is larger than {MAX_IMAGE_BYTES} bytes")
    if not SHA256_PATTERN.fullmatch(str(item.get("sha256", ""))):
        raise BlindFreezeError(f"Fixture {fid} has no SHA-256 for its image")
    if hashlib.sha256(target.read_bytes()).hexdigest() != item["sha256"]:
        raise BlindFreezeError(f"Image for {fid} changed since the freeze: {item.get('path')}")


def verify_frozen_manifest(manifest_path: Path, *, raw: bytes | None = None) -> dict[str, Any]:
    """Verify the SHA-256 sidecar, the manifest's own claims and every image before blind evaluation.

    Pass ``raw`` (the manifest bytes already read) so the bytes that were checked are the bytes that are used.
    """
    expected = _read_expected_checksum(manifest_path)
    raw = manifest_path.read_bytes() if raw is None else raw
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise BlindFreezeError(f"Frozen manifest tampered: expected {expected}, got {actual}")
    manifest: dict[str, Any] = dict(json.loads(raw))
    fixtures = manifest.get("fixtures")
    if manifest.get("split") != "blind_test" or manifest.get("frozen") is not True or not isinstance(fixtures, list):
        raise BlindFreezeError(f"{manifest_path.name} is not a frozen blind_test manifest")
    if not fixtures:
        raise BlindFreezeError(f"{manifest_path.name} holds no receipts")
    disjoint = manifest.get("disjointFrom")
    if not isinstance(disjoint, dict) or not SHA256_PATTERN.fullmatch(str(disjoint.get("manifestSha256", ""))):
        raise BlindFreezeError(f"{manifest_path.name} does not record the CORD register used for disjointness")
    ids = [str(item.get("id")).lower() for item in fixtures]
    if len(set(ids)) != len(ids):
        raise BlindFreezeError(f"{manifest_path.name} repeats a receipt id")
    if any(item.get("labelProvenance") not in ALLOWED_PROVENANCE or item.get("split") != "blind_test"
           for item in fixtures):  # fmt: skip
        raise BlindFreezeError(f"{manifest_path.name} has a fixture with unknown provenance or split")
    if manifest.get("provenanceCounts") != _tally(fixtures):
        raise BlindFreezeError(f"provenanceCounts in {manifest_path.name} disagree with its fixtures")
    base = manifest_path.parent.resolve()
    for item in fixtures:
        _verify_fixture_image(base, item)
    return manifest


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
