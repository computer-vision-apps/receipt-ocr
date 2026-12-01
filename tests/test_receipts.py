import csv
import hashlib
import json
import sys
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pytest
from PIL import Image

from backend.app import Review
from backend.application import csv_cell, export_csv, export_data
from backend.domain import difference, money, normalize_review, proposal, redact_tokens
from backend.geometry import page_quad, rectify
from backend.media import MediaError, decode
from backend.pipeline import Pipeline, PipelineError, run_worker
from backend.store import Store, StoreError
from evaluation.compare import distance

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "evaluation/images/grocer-01.jpg"


def tokens_for(lines):
    return [
        {
            "id": f"{line}-{index}",
            "page": 0,
            "line": [1, 1, line],
            "text": word,
            "confidence": 91.0,
            "box": [index * 95 + 1, line * 40 + 1, 90, 38],
        }
        for line, words in enumerate(lines)
        for index, word in enumerate(words.split())
    ]


@pytest.mark.parametrize(("locale", "dot"), [("en-US", "."), ("de-DE", ",")])
def test_misread_stays_in_proposal_with_box_and_confirmation_is_required(locale, dot):
    tokens = tokens_for(
        [
            "Birch Market",
            "2026-06-10",
            f"Apples 3{dot}25",
            f"Oat Milk 4{dot}75",
            f"Tax 0{dot}64",
            f"Total 8{dot}84",
        ]
    )
    extracted = proposal(tokens, locale)
    assert extracted["differenceMinor"] == 20
    assert extracted["values"]["total"] == 884
    assert "total_discrepancy" in extracted["warnings"]
    source = extracted["sources"]["total"]
    assert source["text"] == f"8{dot}84"
    assert source["tokenIds"] == [tokens[-1]["id"]]
    assert tokens[-1]["box"] == [96, 201, 90, 38]

    review = Review(
        version=0,
        merchant="Birch Market",
        date=date(2026, 6, 10),
        tax=f"0{dot}64",
        total=f"8{dot}64",
        items=[{"name": "Apples", "amount": f"3{dot}25"}, {"name": "Oat Milk", "amount": f"4{dot}75"}],
        confirmed=False,
    )
    with pytest.raises(ValueError, match="confirmation_required"):
        normalize_review(review, locale)

    finalized, delta = normalize_review(review.model_copy(update={"confirmed": True}), locale)
    assert (finalized["total"], delta) == (864, 0)

    wrong = review.model_copy(update={"confirmed": True, "total": f"8{dot}84"})
    with pytest.raises(ValueError, match="discrepancy_confirmation_required"):
        normalize_review(wrong, locale)

    assert normalize_review(wrong.model_copy(update={"acceptDiscrepancy": True}), locale)[1] == 20
    assert extracted["values"]["total"] == 884


def test_number_forms_and_separators_are_exact():
    assert money("$1,234.05", "en-US") == 123405
    assert money("1.234,05 €", "de-DE") == 123405
    assert money("-0,01", "de-DE") == -1
    for text in ["8,64", "8.640", "8.6", "1,2.03", "1000000.00", "NaN", "8.64e0"]:
        with pytest.raises(ValueError):
            money(text, "en-US")


def test_discount_ambiguity_and_summary_labels():
    evidence = tokens_for(
        [
            "Shop",
            "2026-06-10",
            "Item 8.00",
            "Subtotal 8.00",
            "Coupon -0.50",
            "Sales Tax 0.64",
            "Total 8.14",
            "Grand Total 8.21",
            "Cash 10.00",
        ]
    )
    extracted = proposal(evidence, "en-US")
    assert extracted["values"]["discount"] == 50
    assert extracted["values"]["total"] == 821
    assert extracted["differenceMinor"] == 7
    assert "ambiguous_total" in extracted["warnings"]
    assert len(extracted["values"]["items"]) == 1
    assert difference({"total": 100, "items": []}) is None
    missing = proposal(tokens_for(["Receipt", "2026-02-30"]), "en-US")
    assert "missing_date" in missing["warnings"]


def test_redaction_retains_boxes_and_csv_neutralizes_formulas():
    found = tokens_for(["Visa 4111 1111 1111 1111", "fake@example.invalid", "TOTAL 8.64"])
    clean = redact_tokens(found)
    assert [token["text"] for token in clean] == ["Visa"] + ["[redacted]"] * 5 + ["TOTAL", "8.64"]
    assert [token["box"] for token in found] == [token["box"] for token in clean]

    data = export_data(
        {
            "version": 1,
            "currency": "USD",
            "locale": "en-US",
            "rawText": "private",
            "review": {
                "values": {
                    "merchant": " =1+1",
                    "total": 864,
                    "date": None,
                    "discount": None,
                    "tax": 64,
                    "items": [{"name": "fake@example.invalid", "amount": 800}],
                },
                "differenceMinor": 0,
                "acceptedDiscrepancy": False,
            },
        }
    )
    assert "rawText" not in data
    assert data["items"][0]["name"] == "[redacted]"
    assert list(csv.DictReader(StringIO(export_csv(data))))[0]["merchant"] == "'=1+1"
    assert csv_cell(-22) == -22


def test_edit_distance():
    assert distance("kitten", "sitting") == 3
    assert distance(["a", "b"], ["a", "c", "d"]) == 2


def test_bad_input_page_and_pixel_limit():
    for raw, expected in [
        (b"%PDF-invalid", "corrupt_input"),
        (b"plain text", "unsupported"),
        (b"\xff\xd8\xffBAD", "corrupt_input"),
        (b"\x89PNG\r\n\x1a\nBAD", "corrupt_input"),
    ]:
        with pytest.raises(MediaError, match=expected):
            decode(raw)

    image = Image.new("RGB", (5001, 40), "white")
    content = BytesIO()
    image.save(content, "PNG")
    with pytest.raises(MediaError, match="pixel_limit"):
        decode(content.getvalue())

    card = Image.new("RGB", (80, 80), "white")
    for pages in (1, 2, 3):
        content = BytesIO()
        card.save(content, "PDF", save_all=True, append_images=[card] * (pages - 1))
        if pages <= 2:
            assert len(decode(content.getvalue())) == pages
        else:
            with pytest.raises(MediaError, match="page_limit"):
                decode(content.getvalue())


def test_transform_preserves_page_vertex_coordinates():
    source = (ROOT / "evaluation/images/grocer-02.jpg").read_bytes()
    image = decode(source)[0]
    gray = image[:, :, 0]
    quad = page_quad(gray)
    corrected, matrix, found = rectify(gray)
    assert found
    points = np.column_stack((quad, np.ones(4))) @ matrix.T
    points = points[:, :2] / points[:, 2:]
    np.testing.assert_allclose(points[0], [12, 12], atol=0.01)
    assert corrected.shape[1] == round(points[1, 0]) + 12
    assert not rectify(np.zeros((120, 120), dtype=np.uint8))[2]


@pytest.mark.anyio
async def test_output_limit_and_deadline():
    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as cwd:
        with pytest.raises(PipelineError, match="test_output_limit"):
            await run_worker(
                [sys.executable, "-c", "import sys; sys.stdout.write('a'*200000)"],
                b"",
                cwd=cwd,
                timeout=5,
                limit=32000,
                stage="test",
            )
        with pytest.raises(PipelineError, match="test_timeout"):
            await run_worker(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                b"",
                cwd=cwd,
                timeout=0.1,
                limit=32000,
                stage="test",
            )


@pytest.mark.anyio
async def test_two_page_pdf_has_separate_ocr_coordinates():
    (ROOT / ".local").mkdir(exist_ok=True)
    with Image.open(FIXTURE) as receipt:
        page = receipt.convert("RGB")
    buffer = BytesIO()
    page.save(buffer, "PDF", save_all=True, append_images=[page])
    with TemporaryDirectory(dir=ROOT / ".local") as folder:
        scratch = Path(folder)
        result = await Pipeline(scratch).run(buffer.getvalue())
        assert len(result["pages"]) == 2
        amounts = [token for token in result["tokens"] if token["text"] == "8.64"]
        assert [token["page"] for token in amounts] == [0, 1]
        assert len({token["id"] for token in amounts}) == 2
        assert list(scratch.iterdir()) == []


@pytest.mark.anyio
async def test_ocr_timeout_corrupt_and_success_all_clear_worker_directory():
    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as directory:
        scratch = Path(directory)
        with pytest.raises(PipelineError, match="ocr_timeout"):
            await Pipeline(scratch, ocr_timeout=0.001).run(FIXTURE.read_bytes())
        assert list(scratch.iterdir()) == []
        with pytest.raises(PipelineError, match="corrupt_input"):
            await Pipeline(scratch).run(b"%PDF-corrupt")
        assert list(scratch.iterdir()) == []
        result = await Pipeline(scratch).run(FIXTURE.read_bytes())
        assert proposal(result["tokens"], "en-US")["values"]["total"] == 864
        assert list(scratch.iterdir()) == []


def test_version_conflict_delete_cascade_and_expiry():
    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as directory:
        store = Store(Path(directory) / "test.sqlite3")
        store.initialize()
        document_id = store.create(b"synthetic", "en-US")
        kept = {"merchant": "Shop"}
        assert store.finish(document_id, [], [], {"values": kept}, 2, "test")
        store.review(document_id, 0, kept, 0, False)
        with pytest.raises(StoreError, match="version_conflict"):
            store.review(document_id, 0, kept, 0, False)
        store.review(document_id, 1, {"merchant": "Updated"}, 0, False)
        assert store.get(document_id)["version"] == 2
        with store.connect() as db:
            assert db.execute("SELECT count(*) FROM user_corrections").fetchone()[0] == 2
        store.delete(document_id)
        with store.connect() as db:
            for table in ("documents", "ocr_runs", "extracted_fields", "user_corrections"):
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0  # noqa: S608
        expiring = store.create(b"other", "de-DE")
        with store.connect() as db:
            db.execute("UPDATE documents SET expires_at=0 WHERE id=?", (expiring,))
        store.expire()
        assert store.list() == []
        interrupted = store.create(b"interrupt", "en-US")
        store.initialize()
        assert store.get(interrupted)["errorCode"] == "interrupted"


def test_split_truth_and_checksums():
    manifest = json.loads((ROOT / "evaluation/manifest.json").read_bytes())
    fixtures = manifest["fixtures"]
    assert len(fixtures) >= 20
    assert len({fixture["id"] for fixture in fixtures}) == len(fixtures)
    development = {f["template"] for f in fixtures if f["split"] == "development"}
    evaluation = {f["template"] for f in fixtures if f["split"] == "evaluation"}
    assert development and evaluation
    assert development.isdisjoint(evaluation)
    for fixture in fixtures:
        raw = (ROOT / "evaluation" / fixture["path"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == fixture["sha256"]
        assert difference(fixture["fields"]) == 0
