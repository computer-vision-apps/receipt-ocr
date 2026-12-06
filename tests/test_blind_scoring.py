"""[OCR-P0-3] The printed blind commands must work together and keep scores tied to the receipts that made them.

Every receipt is synthetic noise and a fake OCR engine stands in for docTR (see ``blind_lab``), so the real scoring
entry points run end to end without model weights.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from blind_lab import SENTINEL, Lab, refused, snapshot


def _edit_cache(lab: Lab, spec: str, edit: Callable[[dict[str, Any]], object]) -> None:
    cache_file = lab.cache / f"{spec}.json"
    envelope = json.loads(cache_file.read_text(encoding="utf-8"))
    edit(envelope)
    cache_file.write_text(json.dumps(envelope), encoding="utf-8")


def test_the_printed_commands_score_every_receipt_in_every_requested_mode(lab: Lab) -> None:
    lab.ocr()  # exactly the printed OCR command: no --cache-dir, no --output
    lab.extract()  # exactly the printed extractor command: no --cache-dir, no --ocr-specs
    assert {item["mode"]: item["receipts"] for item in lab.report("ocr")["results"]} == {"raw": 2, "corrected": 2}
    summary = lab.report("extractor")
    assert summary["split"] == "blind_test"
    groups = {(item["ocr"], item["mode"]): item["receipts"] for item in summary["results"]}
    assert groups == {("doctr-fast", "raw"): 2, ("doctr-fast", "corrected"): 2}
    rows = json.loads(lab.blind["rows"].read_text(encoding="utf-8"))
    for mode in ("raw", "corrected"):
        cached = {r["id"]: r for r in json.loads((lab.cache / f"doctr-fast_{mode}.json").read_text("utf-8"))["records"]}
        scored = {row["id"]: row for row in rows[f"doctr-fast/{mode}/deterministic"]}
        assert sorted(scored) == ["blind-01", "blind-02"]
        assert all(scored[i]["ocrMs"] == cached[i]["ocrMs"] > 0 for i in scored)  # each receipt keeps its own OCR time
    assert {key: path.read_bytes() for key, path in lab.published.items()} == SENTINEL


def test_a_missing_cache_fails_clearly_and_keeps_the_last_valid_report(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.ocr()
    lab.extract()
    before = snapshot(lab.blind["extractor"], lab.blind["rows"])
    for cached in lab.cache.iterdir():
        cached.unlink()
    refused(lab.extract, capsys, "cache")
    assert snapshot(lab.blind["extractor"], lab.blind["rows"]) == before


@pytest.mark.parametrize(
    ("edit", "words"),
    [
        pytest.param(lambda e: e.update(records=e["records"][:1]), "no result for receipt blind-02", id="missing"),
        pytest.param(lambda e: e["records"][0].update(imageSha256="f" * 64), "different pixels", id="pixels"),
        pytest.param(
            lambda e: e["records"].append({**e["records"][0], "id": "stranger"}), "holds receipt stranger", id="extra"
        ),  # fmt: skip
        pytest.param(lambda e: e["records"].append(dict(e["records"][0])), "repeated", id="repeated"),
        pytest.param(lambda e: e.update(spec="doctr-fast_corrected"), "different", id="other-mode"),
        pytest.param(lambda e: e.update(split="test"), "different", id="other-split"),
        pytest.param(lambda e: e.update(version=1), "different", id="old-format"),
    ],
)
def test_a_cache_that_does_not_match_the_frozen_receipts_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str], edit: Callable[[dict[str, Any]], object], words: str
) -> None:
    lab.ocr()
    _edit_cache(lab, "doctr-fast_raw", edit)
    refused(lab.extract, capsys, words)
    assert not lab.blind["extractor"].exists()
    assert not lab.blind["rows"].exists()


def test_a_cache_without_a_freeze_binding_is_refused(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    lab.ocr()
    cache_file = lab.cache / "doctr-fast_raw.json"
    cache_file.write_text(json.dumps(json.loads(cache_file.read_text("utf-8"))["records"]), encoding="utf-8")
    refused(lab.extract, capsys, "frozen")
    assert not lab.blind["extractor"].exists()


def test_an_unreadable_cache_and_a_malformed_spec_are_refused(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    lab.ocr()
    (lab.cache / "doctr-fast_raw.json").write_text("{broken", encoding="utf-8")
    refused(lab.extract, capsys, "unreadable")
    refused(lambda: lab.extract("--ocr-specs", "nounderscore"), capsys, "must look like")
    assert not lab.blind["extractor"].exists()


@pytest.mark.parametrize("scorer", ["ocr", "extract"])
def test_a_blind_split_is_scored_in_full(lab: Lab, capsys: pytest.CaptureFixture[str], scorer: str) -> None:
    refused(lambda: getattr(lab, scorer)("--limit", "1"), capsys, "--limit")
    assert not lab.blind["ocr"].exists()
    assert not lab.blind["extractor"].exists()


def test_a_cache_from_another_freeze_is_refused_even_when_a_receipt_id_repeats(
    lab: Lab, register: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.ocr(manifest=lab.freeze_other(register, "a", [("blind-01", 7)]))  # same id as the live set, other pixels
    refused(lab.extract, capsys, "different")  # the live set has two receipts; the cache belongs to set A
    assert not lab.blind["extractor"].exists()
    lab.ocr()  # a matching-cache retry succeeds once the live set has its own OCR results
    lab.extract()
    assert {item["receipts"] for item in lab.report("extractor")["results"]} == {2}


def test_merging_within_one_freeze_keeps_both_modes(lab: Lab) -> None:
    lab.ocr("--merge", modes=("raw",))  # nothing to merge into yet: an ordinary first run
    lab.ocr("--merge", modes=("corrected",))
    assert {item["mode"] for item in lab.report("ocr")["results"]} == {"raw", "corrected"}
    lab.extract("--ocr-specs", "doctr-fast_raw")
    lab.extract("--ocr-specs", "doctr-fast_corrected", "--merge")
    assert {item["mode"] for item in lab.report("extractor")["results"]} == {"raw", "corrected"}
    assert set(json.loads(lab.blind["rows"].read_text(encoding="utf-8"))) == {
        "doctr-fast/raw/deterministic",
        "doctr-fast/corrected/deterministic",
    }


def test_an_ocr_merge_into_another_freezes_report_is_refused_and_writes_nothing(
    lab: Lab, register: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Same ids and the same number of receipts, different pixels: only the manifest identity tells them apart.
    lab.ocr(manifest=lab.freeze_other(register, "a", [("blind-01", 7), ("blind-02", 8)]))
    before = snapshot(lab.blind["ocr"], *sorted(lab.cache.iterdir()))
    refused(lambda: lab.ocr("--merge"), capsys, "different")
    assert snapshot(lab.blind["ocr"], *sorted(lab.cache.iterdir())) == before


def test_an_extractor_merge_into_another_freezes_report_is_refused(
    lab: Lab, register: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = lab.freeze_other(register, "a", [("blind-01", 7), ("blind-02", 8)])  # same ids and count, other pixels
    lab.ocr(manifest=other)
    lab.extract(manifest=other)
    before = snapshot(lab.blind["extractor"], lab.blind["rows"])
    lab.ocr()  # the live set has valid OCR results, so only the merge itself can be refused
    refused(lambda: lab.extract("--merge"), capsys, "different")
    assert snapshot(lab.blind["extractor"], lab.blind["rows"]) == before


def test_a_merge_into_a_corrupt_report_is_refused_and_leaves_it_alone(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.blind["ocr"].parent.mkdir(exist_ok=True)
    lab.blind["ocr"].write_bytes(b"{not json")
    refused(lambda: lab.ocr("--merge"), capsys, "cannot merge")
    assert lab.blind["ocr"].read_bytes() == b"{not json"
