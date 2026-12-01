"""Generate cross-platform (Windows x64 + Linux x86_64, Python 3.13) SHA-256 lockfiles from PyPI."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import urllib.request
from pathlib import Path

WHEEL_TAGS = (
    "py3-none-any.whl",
    "py2.py3-none-any.whl",
    "cp313-cp313-win_amd64.whl",
    "cp313-abi3-win_amd64.whl",
    "cp311-abi3-win_amd64.whl",
    "cp39-abi3-win_amd64.whl",
    "py3-none-win_amd64.whl",
    "cp313-cp313-manylinux_2_17_x86_64",
    "cp313-cp313-manylinux2014_x86_64",
    "cp313-cp313-manylinux_2_28_x86_64",
    "cp313-cp313-manylinux_2_27_x86_64",
    "cp313-abi3-manylinux",
    "cp311-abi3-manylinux",
    "cp39-abi3-manylinux",
    "py3-none-manylinux",
)


def matching_hashes(pkg: str, version: str) -> list[str]:
    url = f"https://pypi.org/pypi/{pkg}/{version}/json"
    with urllib.request.urlopen(url, timeout=20) as resp:  # noqa: S310
        data = json.load(resp)
    hashes: list[str] = []
    for file_info in data.get("urls", []):
        filename = file_info["filename"]
        if not filename.endswith(".whl"):
            continue
        if any(tag in filename for tag in WHEEL_TAGS) or (
            ("win_amd64" in filename or "x86_64" in filename)
            and ("manylinux" in filename or "win_amd64" in filename)
            and ("cp313" in filename or "abi3" in filename or "py3-none" in filename)
            and "musllinux" not in filename
        ):
            digest = file_info["digests"]["sha256"]
            if digest not in hashes:
                hashes.append(digest)
    if not hashes:
        raise RuntimeError(f"No matching wheels found on PyPI for {pkg}=={version}")
    return hashes


def render_lock(packages: list[str], header: str) -> str:
    installed = {
        dist.metadata["Name"].lower().replace("_", "-"): (dist.metadata["Name"], dist.version)
        for dist in importlib.metadata.distributions()
    }
    lines = [header]
    for raw_name in packages:
        key = raw_name.lower().replace("_", "-")
        name, version = installed[key]
        digests = matching_hashes(name, version)
        joined = " \\\n    ".join(f"--hash=sha256:{h}" for h in digests)
        lines.append(f"{name}=={version} \\\n    {joined}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--header", required=True)
    parser.add_argument("packages", nargs="+")
    args = parser.parse_args()
    args.out.write_text(render_lock(args.packages, args.header), encoding="utf-8", newline="\n")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
