"""Download CORD v2 validation and test Parquet files with SHA-256 verification."""

from __future__ import annotations

import argparse
import hashlib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / ".local" / "datasets" / "cord-v2" / "raw"

CORD_V2_FILES = {
    "validation": {
        "filename": "validation-00000-of-00001-cc3c5779fe22e8ca.parquet",
        "url": (
            "https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/main/"
            "data/validation-00000-of-00001-cc3c5779fe22e8ca.parquet"
        ),
        "size": 242_080_800,
        "sha256": "0d0f6dac11fdcc549de2746aa9f53136a3bc22a2a1aff2b0b847f7622ad60c15",
    },
    "test": {
        "filename": "test-00000-of-00001-9c204eb3f4e11791.parquet",
        "url": (
            "https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/main/"
            "data/test-00000-of-00001-9c204eb3f4e11791.parquet"
        ),
        "size": 234_202_795,
        "sha256": "51c65f1788faff392abe2a0b55b023eb23e9be551c509138eaa3a832514224e7",
    },
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def download_split(split: str, out_dir: Path, force: bool = False) -> Path:
    spec = CORD_V2_FILES[split]
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / str(spec["filename"])
    if target.exists() and not force:
        actual = sha256_file(target)
        if actual == spec["sha256"]:
            print(f"Verified existing {split}: {target.name} ({actual[:12]}...)")
            return target
        print(f"Checksum mismatch on existing {target.name}; re-downloading.")

    temp = target.with_suffix(".part")
    url = str(spec["url"])
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS download URL: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "receipt-ocr-eval/2.0"})  # noqa: S310
    digest = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=120) as resp, temp.open("wb") as handle:  # noqa: S310
        while chunk := resp.read(1024 * 1024):
            handle.write(chunk)
            digest.update(chunk)
            total += len(chunk)

    actual = digest.hexdigest()
    if actual != spec["sha256"] or total != spec["size"]:
        temp.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 verification failed for {split}: expected {spec['sha256']} ({spec['size']}B), "
            f"got {actual} ({total}B)"
        )
    temp.replace(target)
    print(f"Downloaded & verified {split}: {target.name} ({total} bytes, sha256={actual[:12]}...)")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--splits", nargs="+", choices=("validation", "test"), default=["validation", "test"])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    for split in args.splits:
        download_split(split, args.out, force=args.force)


if __name__ == "__main__":
    main()
