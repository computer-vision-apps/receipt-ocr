"""Pinned model-weight manifest, SHA-256 verification, and offline cache readiness."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import urllib.request
from pathlib import Path
from typing import Any

OCR_MODELS: dict[str, dict[str, Any]] = {
    "fast_tiny": {
        "filename": "fast_tiny-1acac421.pt",
        "url": "https://doctr-static.mindee.com/models?id=v0.8.1/fast_tiny-1acac421.pt&src=0",
        "size": 54_392_859,
        "sha256": "1acac421f5a89fc8da8bbe241c7b289cceda4cc1237b57da430a4ba1c39454c4",
        "author": "Mindee (python-doctr)",
        "license": "Apache-2.0",
        "allowedUses": "Commercial and non-commercial OCR text detection",
    },
    "crnn_mobilenet_v3_small": {
        "filename": "crnn_mobilenet_v3_small_pt-3b919a02.pt",
        "url": "https://doctr-static.mindee.com/models?id=v0.3.1/crnn_mobilenet_v3_small_pt-3b919a02.pt&src=0",
        "size": 8_420_979,
        "sha256": "3b919a024482e79893bdc3819a1a5ae7003249f7b73fe0ea36ba9cebed02024b",
        "author": "Mindee (python-doctr)",
        "license": "Apache-2.0",
        "allowedUses": "Commercial and non-commercial OCR text recognition",
    },
    "db_resnet50": {
        "filename": "db_resnet50-79bd7d70.pt",
        "url": "https://doctr-static.mindee.com/models?id=v0.7.0/db_resnet50-79bd7d70.pt&src=0",
        "size": 102_021_912,
        "sha256": "79bd7d702506703b89cf11afa42d12aebf5cf25c3618e6ffd5f85772240ca483",
        "author": "Mindee (python-doctr)",
        "license": "Apache-2.0",
        "allowedUses": "Commercial and non-commercial OCR text detection",
    },
    "crnn_vgg16_bn": {
        "filename": "crnn_vgg16_bn-0417f351.pt",
        "url": "https://doctr-static.mindee.com/models?id=v0.12.0/crnn_vgg16_bn-0417f351.pt&src=0",
        "size": 63_303_144,
        "sha256": "0417f3511f5c75369bdcbe06539853b9c2d170aa3baceb2acc454c775ddac087",
        "author": "Mindee (python-doctr)",
        "license": "Apache-2.0",
        "allowedUses": "Commercial and non-commercial OCR text recognition",
    },
}

DONUT_REPO_ID = "naver-clova-ix/donut-base-finetuned-cord-v2"
DONUT_REVISION = "8003d433113256b4ce3a0f5bf604b29ff78a7451"
DONUT_AUTHOR = "NAVER Clova AI"
DONUT_LICENSE = "MIT"
DONUT_ALLOWED_USES = "Commercial and non-commercial receipt parsing (fine-tuned on CORD v2 CC BY 4.0)"
DONUT_FILES: dict[str, dict[str, Any]] = {
    "added_tokens.json": {
        "size": 1_516,
        "sha256": "f51dd68d1565c8fb24de0a93f0a98aaed273ff368908069219b74b091bebcbc5",
    },
    "config.json": {
        "size": 4_740,
        "sha256": "0f8a1ade73f7b695b6c192ff6c6c40d4a7787432d8a3e7221c45ff6f8a9465bf",
    },
    "preprocessor_config.json": {
        "size": 362,
        "sha256": "46a79191272663118d1d5d6f2eaf4c497bce40cc336bd55724daac33a34b250b",
    },
    "pytorch_model.bin": {
        "size": 806_248_251,
        "sha256": "31b78e3d3891072de8e2bf3553b71782242a1f3b589b914ec2b03feff7b14c54",
    },
    "special_tokens_map.json": {
        "size": 335,
        "sha256": "2475cc6ecad23f2c4d54911b95ca9432c9046c2bcc5954b0148e369fbe1dd4f8",
    },
    "tokenizer.json": {
        "size": 4_021_441,
        "sha256": "756fd46f7c829153e68d75ebac3e59fda91244f11c85d3498fe91b20dc5cdf59",
    },
    "tokenizer_config.json": {
        "size": 536,
        "sha256": "7304d2b31c70635ca38c01b54960f6baff74d516ce856484b63c5a7a5dc93761",
    },
}

_DIGEST_CACHE: dict[tuple[str, int, int], str] = {}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_file(path: Path, expected_size: int, expected_sha256: str, *, fast: bool = False) -> tuple[bool, str]:
    if not path.is_file():
        return False, "missing_weights"
    st = path.stat()
    if st.st_size != expected_size:
        return False, "corrupt_weights"
    cache_key = (str(path), st.st_size, st.st_mtime_ns)
    actual = _DIGEST_CACHE.get(cache_key) if fast else None
    if actual is None:
        actual = sha256_file(path)
        _DIGEST_CACHE[cache_key] = actual
    if actual != expected_sha256:
        return False, "corrupt_weights"
    return True, "ready"


def doctr_models_dir() -> Path:
    base = os.getenv("DOCTR_CACHE_DIR", "").strip()
    root = Path(base) if base else Path.home() / ".cache" / "doctr"
    return root / "models"


def hf_hub_cache_dir() -> Path:
    hub = os.getenv("HF_HUB_CACHE", "").strip()
    if hub:
        return Path(hub)
    hf_home = os.getenv("HF_HOME", "").strip()
    if hf_home:
        return Path(hf_home) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def donut_repo_dir() -> Path:
    return hf_hub_cache_dir() / f"models--{DONUT_REPO_ID.replace('/', '--')}"


def donut_snapshot_dir() -> Path:
    return donut_repo_dir() / "snapshots" / DONUT_REVISION


def verify_doctr_assets(
    det_arch: str = "fast_tiny",
    reco_arch: str = "crnn_mobilenet_v3_small",
    *,
    fast: bool = False,
) -> dict[str, Any]:
    """Verify docTR runtime availability, cached model presence, and SHA-256 integrity."""
    if importlib.util.find_spec("torch") is None or importlib.util.find_spec("doctr") is None:
        return {
            "ready": False,
            "status": "runtime_unavailable",
            "detArch": det_arch,
            "recoArch": reco_arch,
            "paths": {},
        }
    det_spec = OCR_MODELS.get(det_arch)
    reco_spec = OCR_MODELS.get(reco_arch)
    if det_spec is None or reco_spec is None:
        return {"ready": False, "status": "unknown_model", "detArch": det_arch, "recoArch": reco_arch, "paths": {}}

    models_dir = doctr_models_dir()
    det_path = models_dir / str(det_spec["filename"])
    reco_path = models_dir / str(reco_spec["filename"])
    paths = {"det": str(det_path), "reco": str(reco_path)}

    det_ok, det_status = _verify_file(det_path, int(det_spec["size"]), str(det_spec["sha256"]), fast=fast)
    reco_ok, reco_status = _verify_file(reco_path, int(reco_spec["size"]), str(reco_spec["sha256"]), fast=fast)
    if det_ok and reco_ok:
        return {"ready": True, "status": "ready", "detArch": det_arch, "recoArch": reco_arch, "paths": paths}
    status = "corrupt_weights" if "corrupt_weights" in {det_status, reco_status} else "missing_weights"
    return {"ready": False, "status": status, "detArch": det_arch, "recoArch": reco_arch, "paths": paths}


def verify_donut_assets(*, fast: bool = False) -> dict[str, Any]:
    """Verify Donut runtime availability, pinned snapshot files, and SHA-256 integrity."""
    if importlib.util.find_spec("torch") is None or importlib.util.find_spec("transformers") is None:
        return {"ready": False, "status": "runtime_unavailable", "repoId": DONUT_REPO_ID, "revision": DONUT_REVISION}
    snap = donut_snapshot_dir()
    statuses: list[str] = []
    for filename, spec in DONUT_FILES.items():
        ok, status = _verify_file(snap / filename, int(spec["size"]), str(spec["sha256"]), fast=fast)
        if not ok:
            statuses.append(status)
    if not statuses:
        return {
            "ready": True,
            "status": "ready",
            "repoId": DONUT_REPO_ID,
            "revision": DONUT_REVISION,
            "snapshotDir": str(snap),
        }
    status = "corrupt_weights" if "corrupt_weights" in statuses else "missing_weights"
    return {
        "ready": False,
        "status": status,
        "repoId": DONUT_REPO_ID,
        "revision": DONUT_REVISION,
        "snapshotDir": str(snap),
    }


def download_verified_file(url: str, target: Path, expected_size: int, expected_sha256: str) -> Path:
    """Download one HTTPS asset to a temporary file and atomically replace after SHA-256 check."""
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS model URL: {url}")
    if target.is_file():
        ok, _ = _verify_file(target, expected_size, expected_sha256, fast=False)
        if ok:
            return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "receipt-ocr-warmup/3.0"})  # noqa: S310
    digest = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, part.open("wb") as handle:  # noqa: S310
            while chunk := resp.read(1024 * 1024):
                handle.write(chunk)
                digest.update(chunk)
                total += len(chunk)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    actual = digest.hexdigest()
    if total != expected_size or actual != expected_sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 verification failed for {target.name}: "
            f"expected {expected_sha256} ({expected_size}B), got {actual} ({total}B)"
        )
    os.replace(part, target)
    return target


def prepare_doctr_assets(arches: tuple[str, ...] = ("fast_tiny", "crnn_mobilenet_v3_small")) -> dict[str, str]:
    """Download and verify pinned docTR model weights into DOCTR_CACHE_DIR/models."""
    models_dir = doctr_models_dir()
    resolved: dict[str, str] = {}
    for arch in arches:
        spec = OCR_MODELS[arch]
        path = download_verified_file(
            str(spec["url"]),
            models_dir / str(spec["filename"]),
            int(spec["size"]),
            str(spec["sha256"]),
        )
        resolved[arch] = str(path)
    return resolved


def prepare_donut_assets() -> Path:
    """Download and verify all pinned Donut snapshot files into HF_HOME/hub."""
    repo_dir = donut_repo_dir()
    snap = donut_snapshot_dir()
    for filename, spec in DONUT_FILES.items():
        url = f"https://huggingface.co/{DONUT_REPO_ID}/resolve/{DONUT_REVISION}/{filename}"
        download_verified_file(url, snap / filename, int(spec["size"]), str(spec["sha256"]))
    ref_main = repo_dir / "refs" / "main"
    ref_main.parent.mkdir(parents=True, exist_ok=True)
    ref_main.write_text(DONUT_REVISION, encoding="utf-8")
    return snap
