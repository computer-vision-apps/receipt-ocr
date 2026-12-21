"""Guards shared by every command that scores a receipt split.

A blind score is only evidence if the freeze still verifies, every derived file is tied to the receipts that produced
it, and a failed run cannot replace a published result. Both scoring commands go through these helpers instead of
repeating the checks:

* the OCR cache carries the frozen set's identity, so the extractor scorer only reads results made for the same images;
* ``--merge`` only extends a report that was scored from the same manifest;
* every output file is chosen together, and the report and its per-receipt rows are published as one unit.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

from evaluation.freeze_blind import BlindFreezeError, verify_frozen_manifest

BLIND_SPLIT = "blind_test"
EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
# One shared home for the OCR results the extractor scorer reads back, so the two printed commands meet by default.
DEFAULT_BLIND_CACHE = ROOT / ".local" / "blind_ocr_cache"
# Published CORD results: no blind run may name any of these through any output option.
PUBLISHED_CORD_PATHS = (
    EVAL_DIR / "ocr_comparison.json",
    EVAL_DIR / "extractor_comparison.json",
    ROOT / ".local" / "extractor_rows.json",
)
CACHE_VERSION = 2


def refuse(message: str) -> NoReturn:
    """Stop the run with a clear reason and status 1, before anything has been replaced."""
    print(f"Scoring refused: {message}", file=sys.stderr)
    raise SystemExit(1)


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_blind_manifest(manifest_path: Path) -> tuple[dict[str, Any], bytes]:
    """Return the verified manifest and the exact bytes that were checked, or exit with status 1.

    The checksum sidecar, the manifest's own claims and every image's stored SHA-256 are all required.
    """
    try:
        raw = manifest_path.read_bytes()
        return verify_frozen_manifest(manifest_path, raw=raw), raw
    except (BlindFreezeError, OSError) as exc:
        refuse(str(exc))


def require_full_scoring(split: str, limit: int | None) -> None:
    """A blind score must cover every frozen receipt; a partial run would pass as the whole set."""
    if split == BLIND_SPLIT and limit:
        refuse("a blind split is scored in full; --limit would publish a partial score as the frozen set's result")


def resolve_cache_dir[D: (Path, None)](split: str, requested: Path | None, *, cord_default: D) -> Path | D:
    """The OCR cache folder: the one both blind commands share unless ``--cache-dir`` names another."""
    if requested is not None:
        return requested
    return DEFAULT_BLIND_CACHE if split == BLIND_SPLIT else cord_default


def _key(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _same_file(first: Path, second: Path) -> bool:
    if _key(first) == _key(second):
        return True
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _is_inside(path: Path, folder: Path) -> bool:
    return Path(_key(path)).is_relative_to(Path(_key(folder)))


def resolve_destinations(
    split: str,
    requested: Mapping[str, Path | None],
    *,
    cord_defaults: Mapping[str, Path],
    blind_defaults: Mapping[str, Path],
    manifest_path: Path,
    cache_dir: Path | None,
) -> dict[str, Path]:
    """Choose every output file together and refuse any choice that could damage evidence.

    Keys are option names (``output``, ``rows-output``). Outputs must be distinct files. A blind run also may not name
    a published CORD result, anything inside the frozen set, or anything inside the OCR cache folder, whichever
    option names it.
    """
    defaults = blind_defaults if split == BLIND_SPLIT else cord_defaults
    chosen = {name: requested.get(name) or default for name, default in defaults.items()}
    names = list(chosen)
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            if _same_file(chosen[first], chosen[second]):
                refuse(f"--{first} and --{second} name the same file ({chosen[first]})")
    if split != BLIND_SPLIT:
        return chosen
    protected = [*PUBLISHED_CORD_PATHS, *cord_defaults.values()]
    for name, target in chosen.items():
        if any(_same_file(target, path) for path in protected):
            refuse(f"--{name} {target} is a published CORD result; choose another file for the blind score")
        if _is_inside(target, manifest_path.parent):
            refuse(f"--{name} {target} is inside the frozen blind set; choose a folder outside it")
        if cache_dir is not None and _is_inside(target, cache_dir):
            refuse(f"--{name} {target} is inside the OCR cache folder; choose another folder")
    return chosen


def encode_json(payload: Any, *, compact: bool = False) -> bytes:
    """The exact bytes a result file will hold, so a hash taken here matches the published file."""
    if compact:
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def _stage(path: Path, data: bytes) -> Path:
    handle, name = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as tmp:
            tmp.write(data)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def _restore(published: Sequence[Path], previous: Mapping[Path, bytes | None]) -> list[Path]:
    """Put back what each already-replaced file held before; return any file that could not be put back."""
    failed: list[Path] = []
    for path in reversed(published):
        old = previous[path]
        staged: Path | None = None
        try:
            if old is None:
                path.unlink(missing_ok=True)
            else:
                staged = _stage(path, old)
                os.replace(staged, path)
        except OSError:
            failed.append(path)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
    return failed


def publish_files(files: Sequence[tuple[Path, bytes]]) -> None:
    """Replace every file with its new bytes, or leave all of them exactly as they were.

    All new content is written beside its target first. Only then are the files swapped in, in the given order, and a
    failure part-way puts the earlier ones back, so a report is never left beside rows from a different run.
    """
    previous = {path: path.read_bytes() if path.is_file() else None for path, _ in files}
    staged: list[tuple[Path, Path]] = []
    published: list[Path] = []
    try:
        for path, data in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            staged.append((path, _stage(path, data)))
        for path, temp in staged:
            published.append(path)
            os.replace(temp, path)
    except (OSError, KeyboardInterrupt) as exc:
        # A signal can arrive after replace succeeds but before Python executes the next line.
        replaced = [path for path, temp in staged if path in published and not temp.exists()]
        failed = _restore(replaced, previous)
        if failed:
            refuse(f"could not publish results ({exc}) and could not restore {', '.join(map(str, failed))}")
        if isinstance(exc, KeyboardInterrupt):
            raise
        refuse(f"could not publish results ({exc}); the previous files were restored")
    finally:
        for _, temp in staged:
            temp.unlink(missing_ok=True)


def write_json_atomic(path: Path, payload: Any) -> None:
    """Replace ``path`` with the complete payload or leave the previous file untouched."""
    publish_files([(path, encode_json(payload))])


def write_ocr_cache(
    cache_file: Path,
    records: list[dict[str, Any]],
    *,
    spec: str,
    split: str | None = None,
    manifest_sha256: str | None = None,
) -> None:
    """Save OCR results; with an identity they are bound to the manifest they were computed for.

    Without one (a direct caller outside the benchmark commands) the legacy bare list is written, which the
    extractor scorer accepts for CORD but never for a blind split.
    """
    if manifest_sha256 is None:
        publish_files([(cache_file, encode_json(records, compact=True))])
        return
    envelope = {
        "version": CACHE_VERSION,
        "spec": spec,
        "split": split,
        "manifestSha256": manifest_sha256,
        "records": records,
    }
    publish_files([(cache_file, encode_json(envelope, compact=True))])


def _cache_records(data: Any, cache_file: Path, spec: str, split: str, manifest_sha256: str) -> list[Any]:
    """The records of a cache that is known to belong to this split, manifest and OCR mode."""
    if isinstance(data, list):
        if split == BLIND_SPLIT:
            refuse(f"OCR cache {cache_file} has no frozen-set binding; rerun evaluation.ocr_benchmark first")
        return data
    bound = (
        isinstance(data, dict)
        and data.get("version") == CACHE_VERSION
        and (data.get("spec"), data.get("split"), data.get("manifestSha256")) == (spec, split, manifest_sha256)
        and isinstance(data.get("records"), list)
    )
    if not bound:
        refuse(
            f"OCR cache {cache_file} was made for a different frozen set, split or OCR mode; "
            "rerun evaluation.ocr_benchmark for this manifest"
        )
    return list(data["records"])


def read_ocr_cache(
    cache_file: Path,
    *,
    spec: str,
    split: str,
    manifest_sha256: str,
    fixtures: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Return the cached OCR record for each of ``fixtures``, or refuse with the reason.

    A blind cache must be bound to this manifest, hold exactly the frozen receipts and agree with each image's
    SHA-256, so a stale or partial cache can never be credited to the wrong receipt.
    """
    hint = "run evaluation.ocr_benchmark for this split first"
    if not cache_file.is_file():
        refuse(f"OCR cache {cache_file} is missing; {hint}")
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        refuse(f"OCR cache {cache_file} is unreadable ({exc}); {hint}")
    by_id: dict[str, dict[str, Any]] = {}
    for record in _cache_records(data, cache_file, spec, split, manifest_sha256):
        if not isinstance(record, dict) or not isinstance(record.get("id"), str) or record["id"] in by_id:
            refuse(f"OCR cache {cache_file} has a malformed or repeated receipt entry; {hint}")
        by_id[record["id"]] = record
    wanted = {str(item["id"]): item for item in fixtures}
    missing = sorted(set(wanted) - set(by_id))
    if missing:
        refuse(f"OCR cache {cache_file} has no result for receipt {', '.join(missing[:5])}; {hint}")
    if split == BLIND_SPLIT:
        extra = sorted(set(by_id) - set(wanted))
        if extra:
            refuse(f"OCR cache {cache_file} holds receipt {', '.join(extra[:5])} that is not in the frozen set")
        for fid, item in wanted.items():
            if by_id[fid].get("imageSha256") != item.get("sha256"):
                refuse(f"OCR cache {cache_file} was computed from different pixels for receipt {fid}; {hint}")
    return by_id


def load_merge_base(path: Path, *, split: str, manifest_sha256: str, receipts: int) -> dict[str, Any]:
    """The report a ``--merge`` run extends; refuse one that was scored from other inputs."""
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        refuse(f"cannot merge into {path}: {exc}")
    same_inputs = (
        isinstance(existing, dict)
        and existing.get("split") == split
        and existing.get("manifestSha256") == manifest_sha256
        and isinstance(existing.get("results"), list)
    )
    if not same_inputs:
        refuse(f"cannot merge into {path}: it was scored from a different manifest or split; rerun without --merge")
    if split == BLIND_SPLIT and any(
        not isinstance(item, dict) or item.get("receipts") != receipts for item in existing["results"]
    ):
        refuse(f"cannot merge into {path}: it holds results over a different number of receipts than the frozen set")
    return dict(existing)


def check_matching_pair(summary: Mapping[str, Any], summary_path: Path, rows_path: Path) -> dict[str, Any]:
    """Read the verified bytes once. Only historical CORD summaries can omit the rows digest."""
    try:
        raw = rows_path.read_bytes() if rows_path.is_file() else None
    except OSError as exc:
        refuse(f"cannot merge into {rows_path}: {exc}")
    expected = summary.get("rowsSha256")
    blind = summary.get("split") == BLIND_SPLIT
    actual = sha256_hex(raw) if raw is not None else None
    if (blind and actual is None) or ((blind or expected is not None) and actual != expected):
        refuse(f"cannot merge: {summary_path} and {rows_path} are not a matching pair; rerun without --merge")
    try:
        rows = json.loads(raw) if raw is not None else {}
    except ValueError as exc:
        refuse(f"cannot merge into {rows_path}: {exc}")
    if not isinstance(rows, dict):
        refuse(f"cannot merge into {rows_path}: expected receipt groups")
    return dict(rows)


def check_blind_rows(results: list[dict[str, Any]], rows: Mapping[str, Any], wanted_ids: set[str]) -> None:
    groups = []
    for result in results:
        ocr, mode, extractor = (result.get(key) for key in ("ocr", "mode", "extractor"))
        if not all(isinstance(value, str) and value for value in (ocr, mode, extractor)):
            refuse("cannot merge: malformed extractor group in the blind summary")
        groups.append(f"{'none' if ocr == 'none (OCR-free)' else ocr}/{mode}/{extractor}")
    if not groups or len(set(groups)) != len(groups) or set(groups) != set(rows):
        refuse("cannot merge: blind rows and summary name different or repeated extractor groups")
    for group in groups:
        records = rows[group]
        ids = [row.get("id") for row in records if isinstance(row, dict)] if isinstance(records, list) else []
        if (not isinstance(records, list) or len(records) != len(wanted_ids)
                or any(not isinstance(fid, str) for fid in ids) or set(ids) != wanted_ids):
            refuse(f"cannot merge: {group} must contain every frozen receipt ID exactly once")
