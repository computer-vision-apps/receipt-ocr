"""[OCR-P0-3] Output files are validated together, the report and its rows are published as one pair, and the
published CORD results survive every refused or interrupted run.

The CORD-split tests at the end pin what the blind work must not change for the published CORD flow.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from blind_lab import TOKENS, Lab, refused, snapshot

from evaluation import ocr_benchmark


def _leftovers(folder: Path) -> list[Path]:
    return [p for p in folder.iterdir() if p.suffix == ".tmp"]


@pytest.mark.parametrize(
    ("scorer", "option", "target"),
    [
        ("extract", "--rows-output", "extractor"),
        ("extract", "--output", "rows"),
        ("extract", "--output", "ocr"),
        ("extract", "--rows-output", "ocr"),
        ("ocr", "--output", "extractor"),
        ("ocr", "--output", "rows"),
    ],
)
def test_no_output_option_may_name_a_published_cord_file(
    lab: Lab, capsys: pytest.CaptureFixture[str], scorer: str, option: str, target: str
) -> None:
    lab.ocr()
    before = snapshot(*lab.published.values())
    refused(lambda: getattr(lab, scorer)(option, str(lab.published[target])), capsys, "cord")
    assert snapshot(*lab.published.values()) == before


def test_outputs_may_not_share_a_file_or_overwrite_the_frozen_set(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    lab.ocr()
    frozen_files = snapshot(lab.manifest, lab.manifest.with_suffix(".sha256"))
    same = str(lab.tmp / "same.json")
    refused(lambda: lab.extract("--output", same, "--rows-output", same), capsys, "same file")
    refused(lambda: lab.extract("--output", str(lab.manifest)), capsys, "frozen")
    refused(lambda: lab.ocr("--output", str(lab.manifest.parent / "images" / "report.json")), capsys, "frozen")
    refused(lambda: lab.extract("--output", str(lab.cache / "doctr-fast_raw.json")), capsys, "cache")
    assert snapshot(lab.manifest, lab.manifest.with_suffix(".sha256")) == frozen_files
    assert not (lab.tmp / "same.json").exists()


@pytest.mark.parametrize("fault", [OSError, KeyboardInterrupt])
def test_a_failed_publish_restores_the_previous_summary_and_rows_and_a_retry_works(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: type[BaseException]
) -> None:
    lab.ocr()
    lab.extract("--ocr-specs", "doctr-fast_raw")  # an earlier, valid one-group pair
    before = snapshot(lab.blind["extractor"], lab.blind["rows"], *lab.published.values())
    real_replace, failures = os.replace, []

    def flaky(src: Any, dst: Any) -> None:
        if Path(dst) == lab.blind["extractor"] and not failures:
            failures.append(dst)
            raise fault("publish interrupted")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    if fault is OSError:
        refused(lab.extract, capsys, "restored")
    else:
        with pytest.raises(KeyboardInterrupt):
            lab.extract()
    assert failures
    from subprocess import check_output
    from sys import executable

    expected = [value.hex() for value in before.values() if value is not None]
    actual = check_output([
        executable, "-c",
        "import json, pathlib, sys; print(json.dumps([pathlib.Path(p).read_bytes().hex() for p in sys.argv[1:]]))",
        *map(str, before),
    ])
    assert json.loads(actual) == expected
    assert _leftovers(lab.blind["extractor"].parent) == []
    monkeypatch.setattr(os, "replace", real_replace)
    lab.extract()
    summary, rows = lab.report("extractor"), lab.blind["rows"].read_bytes()
    assert len(summary["results"]) == 2
    assert summary["rowsSha256"] == hashlib.sha256(rows).hexdigest()


def test_a_publish_that_cannot_be_rolled_back_names_the_file_to_recover(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.ocr()
    lab.extract("--ocr-specs", "doctr-fast_raw")
    real_replace, swaps = os.replace, []

    def dying(src: Any, dst: Any) -> None:
        swaps.append(dst)
        if len(swaps) > 1:  # the rows swap succeeds; the summary swap and the rollback both fail
            raise OSError("disk gone")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", dying)
    refused(lab.extract, capsys, f"could not restore {lab.blind['rows']}".lower())
    assert _leftovers(lab.blind["extractor"].parent) == []


def test_a_failed_first_publish_leaves_no_rows_behind(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.ocr()
    real_replace = os.replace

    def flaky(src: Any, dst: Any) -> None:
        if Path(dst) == lab.blind["extractor"]:
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    refused(lab.extract, capsys, "restored")
    assert not lab.blind["rows"].exists()  # the rows were new, so the earlier state is "no file"
    assert not lab.blind["extractor"].exists()
    assert _leftovers(lab.blind["extractor"].parent) == []


def test_a_merge_needs_the_receipt_count_of_the_frozen_set(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    manifest_sha = hashlib.sha256(lab.manifest.read_bytes()).hexdigest()
    partial = {"split": "blind_test", "manifestSha256": manifest_sha, "results": [{"mode": "raw", "receipts": 1}]}
    lab.blind["ocr"].parent.mkdir(exist_ok=True)
    lab.blind["ocr"].write_text(json.dumps(partial), encoding="utf-8")
    before = snapshot(lab.blind["ocr"])
    refused(lambda: lab.ocr("--merge"), capsys, "different number of receipts")
    assert snapshot(lab.blind["ocr"]) == before


def test_a_cord_summary_without_a_rows_hash_can_still_be_merged(lab: Lab) -> None:
    """Older CORD summaries never recorded their rows' hash, so there is nothing to compare."""
    cord = lab.as_cord_set()
    lab.ocr("--cache-dir", str(lab.tmp / "cord-cache"), manifest=cord, split="test")
    lab.extract("--ocr-specs", "doctr-fast_raw", manifest=cord, split="test")
    output = lab.published["extractor"]
    summary = json.loads(output.read_bytes())
    del summary["rowsSha256"]
    output.write_text(json.dumps(summary), encoding="utf-8")
    lab.extract("--ocr-specs", "doctr-fast_corrected", "--merge", manifest=cord, split="test")
    assert {item["mode"] for item in json.loads(output.read_bytes())["results"]} == {"raw", "corrected"}


@pytest.mark.parametrize("damage", ["missing_hash", "partial", "duplicate", "wrong_id", "missing_summary"])
def test_blind_merge_requires_a_complete_bound_pair(lab: Lab, capsys: pytest.CaptureFixture[str], damage: str) -> None:
    lab.ocr()
    lab.extract("--ocr-specs", "doctr-fast_raw")
    summary_path, rows_path = lab.blind["extractor"], lab.blind["rows"]
    summary, rows = lab.report("extractor"), lab.report("rows")
    group = rows["doctr-fast/raw/deterministic"]
    if damage == "partial":
        group.pop()
    elif damage == "duplicate":
        group[-1] = group[0]
    elif damage == "wrong_id":
        group[-1]["id"] = "wrong"
    rows_path.write_text(json.dumps(rows), encoding="utf-8")
    summary["rowsSha256"] = hashlib.sha256(rows_path.read_bytes()).hexdigest()
    if damage == "missing_hash":
        del summary["rowsSha256"]
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    if damage == "missing_summary":
        summary_path.unlink()
    before = snapshot(summary_path, rows_path, *lab.published.values())
    refused(lambda: lab.extract("--ocr-specs", "doctr-fast_corrected", "--merge"), capsys, "cannot merge")
    assert snapshot(*before) == before


def test_a_direct_cache_write_without_an_identity_keeps_the_legacy_list(lab: Lab) -> None:
    fixtures = json.loads(lab.manifest.read_text(encoding="utf-8"))["fixtures"]
    ocr_benchmark.evaluate_engine(
        "doctr-fast", fixtures, lab.manifest.parent, corrected=False, cache_dir=lab.tmp / "direct"
    )
    saved = json.loads((lab.tmp / "direct" / "doctr-fast_raw.json").read_text(encoding="utf-8"))
    assert isinstance(saved, list)
    assert [record["id"] for record in saved] == ["blind-01", "blind-02"]


def test_merging_onto_a_summary_that_no_longer_matches_its_rows_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.ocr()
    lab.extract("--ocr-specs", "doctr-fast_raw")
    lab.blind["rows"].write_bytes(lab.blind["rows"].read_bytes() + b" ")
    before = snapshot(lab.blind["extractor"], lab.blind["rows"])
    refused(lambda: lab.extract("--ocr-specs", "doctr-fast_corrected", "--merge"), capsys, "matching")
    assert snapshot(lab.blind["extractor"], lab.blind["rows"]) == before


def _legacy_cord_cache(folder: Path, spec: str, ids: list[str]) -> None:
    """A CORD cache as the published flow wrote it before this change: a bare list with no identity."""
    folder.mkdir(exist_ok=True)
    records = [{"id": fid, "tokens": TOKENS, "latencyMs": 3.0, "ocrMs": 3.0, "prepMs": 0.0} for fid in ids]
    (folder / f"{spec}.json").write_text(json.dumps(records), encoding="utf-8")


def test_the_cord_flow_still_reads_a_legacy_bare_list_cache(lab: Lab) -> None:
    cord = lab.as_cord_set()
    for mode in ("raw", "corrected"):
        _legacy_cord_cache(lab.tmp / "cord-cache", f"doctr-fast_{mode}", ["blind-01", "blind-02"])
    lab.extract(manifest=cord, split="test")  # default CORD cache folder, default CORD outputs
    scored = json.loads(lab.published["extractor"].read_text(encoding="utf-8"))
    assert scored["split"] == "test"
    assert [item["receipts"] for item in scored["results"]] == [2, 2]


def test_the_cord_flow_round_trips_through_an_explicit_bound_cache(lab: Lab) -> None:
    cord = lab.as_cord_set()
    shared = str(lab.tmp / "chosen-cache")
    lab.ocr("--cache-dir", shared, modes=("raw",), manifest=cord, split="test")
    lab.extract("--cache-dir", shared, "--ocr-specs", "doctr-fast_raw", manifest=cord, split="test")
    assert json.loads(lab.published["extractor"].read_text(encoding="utf-8"))["results"][0]["receipts"] == 2


def test_a_missing_cord_cache_now_fails_instead_of_publishing_an_empty_report(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    before = snapshot(*lab.published.values())
    refused(lambda: lab.extract(manifest=lab.as_cord_set(), split="test"), capsys, "cache")
    assert snapshot(*lab.published.values()) == before


def test_a_cord_merge_needs_the_same_manifest_too(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    cord = lab.as_cord_set()
    lab.published["ocr"].write_text(json.dumps({"split": "test", "manifestSha256": "0" * 64, "results": []}), "utf-8")
    before = snapshot(lab.published["ocr"])
    refused(lambda: lab.ocr("--merge", manifest=cord, split="test"), capsys, "different")
    assert snapshot(lab.published["ocr"]) == before
