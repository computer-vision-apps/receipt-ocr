"""Generate cross-platform (Windows x64 + Linux x86_64, Python 3.13) SHA-256 lockfiles from PyPI."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import re
import urllib.request
from pathlib import Path

WHEEL_TAGS = (
    "py3-none-any.whl",
    "py2.py3-none-any.whl",
    "cp313-cp313-win_amd64.whl",
    "cp313-abi3-win_amd64.whl",
    "cp311-abi3-win_amd64.whl",
    "cp39-abi3-win_amd64.whl",
    "cp38-abi3-win_amd64.whl",
    "cp37-abi3-win_amd64.whl",
    "py3-none-win_amd64.whl",
    "cp313-cp313-manylinux_2_17_x86_64",
    "cp313-cp313-manylinux2014_x86_64",
    "cp313-cp313-manylinux_2_28_x86_64",
    "cp313-cp313-manylinux_2_27_x86_64",
    "cp313-abi3-manylinux",
    "cp311-abi3-manylinux",
    "cp39-abi3-manylinux",
    "cp38-abi3-manylinux",
    "cp37-abi3-manylinux",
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
        for file_info in data.get("urls", []):
            if file_info["filename"].endswith(".tar.gz"):
                hashes.append(file_info["digests"]["sha256"])
    if not hashes:
        raise RuntimeError(f"No matching distributions found on PyPI for {pkg}=={version}")
    return hashes


def pytorch_cpu_linux_hash(pkg: str, version: str) -> str:
    url = f"https://download.pytorch.org/whl/cpu/{pkg}/"
    with urllib.request.urlopen(url, timeout=20) as resp:  # noqa: S310
        html = resp.read().decode("utf-8", "replace")
    q = chr(34)
    hits = [
        m
        for m in re.findall(q + "([^" + q + r"]+\.whl#sha256=[0-9a-f]+)" + q, html)
        if f"{version}%2Bcpu" in m and "x86_64" in m and ("cp313-" in m or "py3-none" in m)
    ]
    if not hits:
        raise RuntimeError(f"No PyTorch CPU Linux wheel found for {pkg}=={version}")
    return str(hits[-1].split("#sha256=")[1])


def render_lock(packages: list[str], header: str, *, include_torch_cpu: bool = False) -> str:
    installed = {
        dist.metadata["Name"].lower().replace("_", "-"): (dist.metadata["Name"], dist.version)
        for dist in importlib.metadata.distributions()
    }
    lines = [header]
    if include_torch_cpu:
        lines.append("--extra-index-url https://download.pytorch.org/whl/cpu")
    for raw_name in packages:
        if "==" in raw_name:
            name, version = raw_name.split("==", 1)
        else:
            key = raw_name.lower().replace("_", "-")
            name, version = installed[key]
        if include_torch_cpu and name.lower() in {"torch", "torchvision"}:
            win_hashes = matching_hashes(name, version)
            linux_cpu_hash = pytorch_cpu_linux_hash(name.lower(), version)
            win_joined = " \\\n    ".join(f"--hash=sha256:{h}" for h in win_hashes)
            lines.append(f'{name}=={version}; sys_platform == "win32" \\\n    {win_joined}')
            lines.append(f'{name}=={version}+cpu; sys_platform == "linux" \\\n    --hash=sha256:{linux_cpu_hash}')
            continue
        digests = matching_hashes(name, version)
        joined = " \\\n    ".join(f"--hash=sha256:{h}" for h in digests)
        lines.append(f"{name}=={version} \\\n    {joined}")
    return "\n".join(lines) + "\n"


def parse_locked_names(lock_paths: list[Path]) -> set[str]:
    names: set[str] = set()
    for path in lock_paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("--"):
                continue
            if not line.startswith(" ") and "==" in s:
                pkg = s.split(";", 1)[0].split("==", 1)[0].strip().lower().replace("_", "-")
                names.add(pkg)
    return names


def missing_transitive_packages(lock_paths: list[Path]) -> list[str]:
    """Return non-extra dependency names required on Windows/Linux Python 3.13 CPU but absent from lockfiles."""
    from packaging.requirements import Requirement

    locked = parse_locked_names(lock_paths)
    envs = (
        {
            "sys_platform": "win32",
            "platform_system": "Windows",
            "python_version": "3.13",
            "platform_python_implementation": "CPython",
            "platform_machine": "AMD64",
        },
        {
            "sys_platform": "linux",
            "platform_system": "Linux",
            "python_version": "3.13",
            "platform_python_implementation": "CPython",
            "platform_machine": "x86_64",
        },
    )
    linux_cpu_omits = {"cuda-bindings", "cuda-toolkit", "triton"}
    missing: set[str] = set()
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"].lower().replace("_", "-")
        if name not in locked:
            continue
        for req_text in dist.requires or []:
            req = Requirement(req_text)
            if req.marker and "extra" in str(req.marker):
                continue
            req_name = req.name.lower().replace("_", "-")
            for env in envs:
                if req.marker and not req.marker.evaluate(env):
                    continue
                if env["sys_platform"] == "linux" and name == "torch" and (
                    req_name in linux_cpu_omits or req_name.startswith("nvidia-")
                ):
                    continue
                if req_name not in locked:
                    missing.add(req_name)
    return sorted(missing)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--header", default="# Python 3.13 cross-platform SHA-256 lockfile.")
    parser.add_argument("--torch-cpu-linux", action="store_true")
    parser.add_argument("--verify-closure", nargs="+", type=Path, default=None)
    parser.add_argument("packages", nargs="*")
    args = parser.parse_args()
    if args.verify_closure:
        missing = missing_transitive_packages(args.verify_closure)
        if missing:
            raise SystemExit(f"Missing locked dependencies: {', '.join(missing)}")
        print("Lockfile dependency closure verified.")
        return
    if not args.out or not args.packages:
        parser.error("--out and packages are required unless --verify-closure is set")
    args.out.write_text(
        render_lock(args.packages, args.header, include_torch_cpu=args.torch_cpu_linux),
        encoding="utf-8",
        newline="\n",
    )
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
