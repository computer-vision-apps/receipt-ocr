"""The blind receipt evaluation must refuse anything that would overstate its evidence.

[OCR-P0-1] Importing the freeze tool must not need the optional CORD preparation dependencies.
[OCR-P0-3] Provenance, the CORD comparison register, unique and confined paths, and the manifest and image
checksums are all required before a blind split is frozen or scored.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from blind_support import label as _label
from blind_support import png as _png
from blind_support import receipt as _receipt
from blind_support import register_file as _register
from PIL import Image

from evaluation import extractor_benchmark, freeze_blind, ocr_benchmark
from evaluation.fingerprint import dhash
from evaluation.freeze_blind import BlindFreezeError, freeze_blind_set, verify_frozen_manifest

ROOT = Path(__file__).resolve().parent.parent


def test_freeze_tool_imports_without_the_cord_preparation_dependencies() -> None:
    """A clean development environment has no pyarrow; the blind-freeze test must still import the tool."""
    code = (
        "import sys; sys.modules['pyarrow'] = None; sys.modules['pyarrow.parquet'] = None; "
        "import evaluation.freeze_blind"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-600:]


def test_the_shared_fingerprint_keeps_the_original_algorithm(tmp_path: Path) -> None:
    """Known answer produced by the dhash that lived in prepare_cord.py before it moved, so CORD overlap checks hold."""
    raw = _png(tmp_path / "probe.png", 7)
    assert dhash(raw) == "92b3021228695c73"


def test_missing_provenance_is_refused_not_assumed_independent(tmp_path: Path, register: Path) -> None:
    _receipt(tmp_path / "raw", "a", 1)
    label = _label()
    del label["labelProvenance"]
    (tmp_path / "raw" / "a.json").write_text(json.dumps(label), encoding="utf-8")
    with pytest.raises(BlindFreezeError, match="labelProvenance"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)
    assert not (tmp_path / "out" / "manifest.json").exists()


def test_a_missing_comparison_register_is_refused(tmp_path: Path) -> None:
    _receipt(tmp_path / "raw", "a", 1)
    with pytest.raises(BlindFreezeError, match="comparison register"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=tmp_path / "missing.json")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("content", ["{broken", json.dumps({"fixtures": []}), json.dumps({"fixtures": [{"x": 1}]})])
def test_an_unusable_comparison_register_is_refused(tmp_path: Path, content: str) -> None:
    _receipt(tmp_path / "raw", "a", 1)
    register = tmp_path / "cord.json"
    register.write_text(content, encoding="utf-8")
    with pytest.raises(BlindFreezeError, match="comparison register"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)


def test_an_image_already_in_the_register_is_refused(tmp_path: Path) -> None:
    raw_bytes = _receipt(tmp_path / "raw", "a", 1)
    register = _register(tmp_path / "cord.json", sha256=hashlib.sha256(raw_bytes).hexdigest())
    with pytest.raises(BlindFreezeError, match="overlapping"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)


def test_the_register_that_proved_disjointness_is_recorded(frozen: Path, register: Path) -> None:
    manifest = verify_frozen_manifest(frozen)
    assert manifest["disjointFrom"]["manifestSha256"] == hashlib.sha256(register.read_bytes()).hexdigest()
    assert manifest["disjointFrom"]["fingerprints"] == 1


def test_a_repeated_id_is_refused_and_nothing_is_written(tmp_path: Path, register: Path) -> None:
    _receipt(tmp_path / "raw", "a", 1, id="same")
    _receipt(tmp_path / "raw", "b", 2, id="same")
    with pytest.raises(BlindFreezeError, match="Duplicate id"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)
    assert not (tmp_path / "out").exists()


def test_ids_that_differ_only_by_case_are_repeats(tmp_path: Path, register: Path) -> None:
    _receipt(tmp_path / "raw", "a", 1, id="Receipt")
    _receipt(tmp_path / "raw", "b", 2, id="receipt")
    with pytest.raises(BlindFreezeError, match="Duplicate id"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)


@pytest.mark.parametrize("bad", ["../escape", "a/b", "a\\b", ".hidden", "x" * 80, "con:ads"])
def test_an_id_that_could_leave_the_output_folder_is_refused(tmp_path: Path, register: Path, bad: str) -> None:
    _receipt(tmp_path / "raw", "a", 1, id=bad)
    with pytest.raises(BlindFreezeError, match="id"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)
    assert not (tmp_path / "escape.png").exists()


def test_two_images_for_one_label_are_ambiguous(tmp_path: Path, register: Path) -> None:
    _receipt(tmp_path / "raw", "a", 1)
    Image.new("RGB", (64, 64)).save(tmp_path / "raw" / "a.jpg")
    with pytest.raises(BlindFreezeError, match="more than one image"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)


def test_a_valid_freeze_verifies(frozen: Path) -> None:
    manifest = verify_frozen_manifest(frozen)
    assert [f["id"] for f in manifest["fixtures"]] == ["blind-01", "blind-02"]
    assert manifest["provenanceCounts"] == {"author_draft": 0, "independent_human": 2}


def test_a_missing_checksum_sidecar_is_refused(frozen: Path) -> None:
    frozen.with_suffix(".sha256").unlink()
    with pytest.raises(BlindFreezeError, match="checksum sidecar"):
        verify_frozen_manifest(frozen)


def test_a_changed_image_fails_verification(frozen: Path) -> None:
    image = frozen.parent / "images" / "blind-01.png"
    _png(image, 99)  # same name and size class, different pixels
    with pytest.raises(BlindFreezeError, match="blind-01.*changed"):
        verify_frozen_manifest(frozen)


def test_a_missing_image_fails_verification(frozen: Path) -> None:
    (frozen.parent / "images" / "blind-02.png").unlink()
    with pytest.raises(BlindFreezeError, match="blind-02"):
        verify_frozen_manifest(frozen)


def _rewrite(frozen: Path, edit: Any) -> None:
    """Edit the manifest and refresh the sidecar, as someone who controls both files could."""
    manifest = json.loads(frozen.read_text(encoding="utf-8"))
    edit(manifest)
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    frozen.write_bytes(encoded)
    digest = hashlib.sha256(encoded).hexdigest()
    frozen.with_suffix(".sha256").write_text(f"{digest}  manifest.json\n", encoding="utf-8")


def test_an_image_path_that_leaves_the_folder_fails_verification(frozen: Path) -> None:
    outside = frozen.parent.parent / "outside.png"
    raw = _png(outside, 5)

    def edit(m: dict[str, Any]) -> None:
        m["fixtures"][0]["path"] = "../outside.png"
        m["fixtures"][0]["sha256"] = hashlib.sha256(raw).hexdigest()

    _rewrite(frozen, edit)
    with pytest.raises(BlindFreezeError, match="outside"):
        verify_frozen_manifest(frozen)


def test_a_provenance_tally_that_disagrees_with_the_fixtures_fails_verification(frozen: Path) -> None:
    def edit(m: dict[str, Any]) -> None:
        m["fixtures"][0]["labelProvenance"] = "author_draft"

    _rewrite(frozen, edit)
    with pytest.raises(BlindFreezeError, match="provenanceCounts"):
        verify_frozen_manifest(frozen)


def test_scoring_refuses_a_blind_split_without_the_checksum_sidecar(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen.with_suffix(".sha256").unlink()
    scored: list[str] = []
    monkeypatch.setattr(ocr_benchmark, "evaluate_engine", lambda *a, **k: scored.append("scored") or {})
    monkeypatch.setattr(sys, "argv", ["x", "--manifest", str(frozen), "--split", "blind_test", "--output",
                                      str(tmp_path / "r.json")])  # fmt: skip
    with pytest.raises(SystemExit) as stop:
        ocr_benchmark.main()
    assert stop.value.code == 1
    assert scored == []


def test_scoring_refuses_a_blind_split_whose_image_changed(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _png(frozen.parent / "images" / "blind-01.png", 99)
    scored: list[str] = []
    monkeypatch.setattr(ocr_benchmark, "evaluate_engine", lambda *a, **k: scored.append("scored") or {})
    monkeypatch.setattr(sys, "argv", ["x", "--manifest", str(frozen), "--split", "blind_test", "--output",
                                      str(tmp_path / "r.json")])  # fmt: skip
    with pytest.raises(SystemExit) as stop:
        ocr_benchmark.main()
    assert stop.value.code == 1
    assert scored == []
    assert not (tmp_path / "r.json").exists()


def test_scoring_a_verified_blind_split_reports_its_provenance(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scored: list[str] = []
    monkeypatch.setattr(ocr_benchmark, "evaluate_engine",
                        lambda *a, **k: scored.append("scored") or {"version": "v", "mode": "raw"})  # fmt: skip
    out = tmp_path / "r.json"
    argv = ["x", "--manifest", str(frozen), "--split", "blind_test", "--engines", "doctr-fast", "--modes", "raw"]
    monkeypatch.setattr(sys, "argv", [*argv, "--output", str(out)])
    ocr_benchmark.main()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert scored == ["scored"]
    assert payload["labelProvenance"] == {"author_draft": 0, "independent_human": 2}
    assert payload["manifestSha256"] == hashlib.sha256(frozen.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("sha256", "image_dhash"),
    [("unknown", "unknown"), ("0" * 63, "1" * 16), ("0" * 64, "1" * 15), ("G" * 64, "1" * 16), ("0" * 64, "zz" * 8)],
)
def test_a_register_with_malformed_fingerprints_is_refused(tmp_path: Path, sha256: str, image_dhash: str) -> None:
    _receipt(tmp_path / "raw", "a", 1)
    register = _register(tmp_path / "cord.json", sha256=sha256, image_dhash=image_dhash)
    with pytest.raises(BlindFreezeError, match="malformed"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)
    assert not (tmp_path / "out").exists()


def test_a_failed_save_publishes_nothing_and_a_retry_succeeds(
    tmp_path: Path, register: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, out = tmp_path / "raw", tmp_path / "out"
    _receipt(raw, "a", 1)
    real = freeze_blind._write_sidecar
    attempts: list[Path] = []

    def flaky(manifest_path: Path, encoded: bytes) -> None:
        attempts.append(manifest_path)
        if len(attempts) == 1:
            raise OSError("disk full")
        real(manifest_path, encoded)

    monkeypatch.setattr(freeze_blind, "_write_sidecar", flaky)
    with pytest.raises(BlindFreezeError, match="nothing was published"):
        freeze_blind_set(raw, out, cord_manifest=register)
    assert not out.exists()
    assert [p.name for p in tmp_path.iterdir() if "staging" in p.name] == []
    retried = freeze_blind_set(raw, out, cord_manifest=register)
    assert verify_frozen_manifest(retried)["provenanceCounts"]["independent_human"] == 1


def test_a_refused_freeze_leaves_a_previously_valid_set_intact(frozen: Path, register: Path) -> None:
    before = {p.relative_to(frozen.parent): p.read_bytes() for p in frozen.parent.rglob("*") if p.is_file()}
    with pytest.raises(BlindFreezeError, match="overwrite"):
        freeze_blind_set(frozen.parent.parent / "raw", frozen.parent, cord_manifest=register)
    after = {p.relative_to(frozen.parent): p.read_bytes() for p in frozen.parent.rglob("*") if p.is_file()}
    assert after == before
    verify_frozen_manifest(frozen)


def test_a_non_empty_output_folder_without_a_manifest_is_refused(tmp_path: Path, register: Path) -> None:
    _receipt(tmp_path / "raw", "a", 1)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "notes.txt").write_text("keep me", encoding="utf-8")
    with pytest.raises(BlindFreezeError, match="not empty"):
        freeze_blind_set(tmp_path / "raw", tmp_path / "out", cord_manifest=register)
    assert (tmp_path / "out" / "notes.txt").read_text(encoding="utf-8") == "keep me"


def test_the_blind_split_has_its_own_default_destinations() -> None:
    assert ocr_benchmark.DEFAULT_BLIND_OUTPUT != ocr_benchmark.DEFAULT_OUTPUT
    assert extractor_benchmark.DEFAULT_BLIND_OUTPUT != extractor_benchmark.DEFAULT_OUTPUT
    assert extractor_benchmark.DEFAULT_BLIND_ROWS != extractor_benchmark.DEFAULT_ROWS


def test_a_blind_score_without_output_leaves_the_cord_report_untouched(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cord_report = tmp_path / "ocr_comparison.json"
    cord_report.write_bytes(b'{"split": "test", "results": ["published"]}\n')
    blind_report = tmp_path / "ocr_blind_comparison.json"
    monkeypatch.setattr(ocr_benchmark, "DEFAULT_OUTPUT", cord_report)
    monkeypatch.setattr(ocr_benchmark, "DEFAULT_BLIND_OUTPUT", blind_report)
    monkeypatch.setattr(ocr_benchmark, "evaluate_engine", lambda *a, **k: {"version": "v", "mode": "raw"})
    argv = ["x", "--manifest", str(frozen), "--split", "blind_test", "--engines", "doctr-fast", "--modes", "raw"]
    monkeypatch.setattr(sys, "argv", argv)
    ocr_benchmark.main()
    assert cord_report.read_bytes() == b'{"split": "test", "results": ["published"]}\n'
    assert json.loads(blind_report.read_text(encoding="utf-8"))["split"] == "blind_test"


def test_a_blind_score_pointed_at_the_cord_report_is_refused(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cord_report = tmp_path / "ocr_comparison.json"
    cord_report.write_bytes(b"published")
    monkeypatch.setattr(ocr_benchmark, "DEFAULT_OUTPUT", cord_report)
    monkeypatch.setattr(ocr_benchmark, "evaluate_engine", lambda *a, **k: {"version": "v", "mode": "raw"})
    argv = ["x", "--manifest", str(frozen), "--split", "blind_test", "--output", str(cord_report)]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as stop:
        ocr_benchmark.main()
    assert stop.value.code == 1
    assert cord_report.read_bytes() == b"published"


# The extractor's "blind score without --output leaves the CORD files untouched" check moved to
# test_blind_scoring.py::test_the_printed_commands_score_every_receipt_in_every_requested_mode. It used to pass only
# because an empty cache folder made the extractor skip every OCR mode and publish an empty report (OCR-P0-3).


def _extractor_argv(manifest: Path, tmp_path: Path, *extra: str) -> list[str]:
    cache = tmp_path / "empty-cache"
    cache.mkdir(exist_ok=True)
    return ["x", "--manifest", str(manifest), "--split", "blind_test", "--extractors", "deterministic",
            "--cache-dir", str(cache), *extra]  # fmt: skip


def test_the_extractor_scorer_refuses_a_blind_split_without_the_checksum_sidecar(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen.with_suffix(".sha256").unlink()
    out, rows = tmp_path / "r.json", tmp_path / "rows.json"
    argv = _extractor_argv(frozen, tmp_path, "--output", str(out), "--rows-output", str(rows))
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as stop:
        extractor_benchmark.main()
    assert stop.value.code == 1
    assert not out.exists()
    assert not rows.exists()


def test_the_extractor_scorer_refuses_a_blind_split_whose_image_changed(
    frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _png(frozen.parent / "images" / "blind-01.png", 99)
    out = tmp_path / "r.json"
    monkeypatch.setattr(sys, "argv", _extractor_argv(frozen, tmp_path, "--output", str(out)))
    with pytest.raises(SystemExit) as stop:
        extractor_benchmark.main()
    assert stop.value.code == 1
    assert not out.exists()

