import csv
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from backend.app import Review
from backend.application import csv_cell, export_csv, export_data
from backend.domain import (
    LOCALES,
    MONEY_LIMIT,
    difference,
    format_money,
    money,
    normalize_review,
    proposal,
    redact_tokens,
)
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
    assert money("Rp 45.000", "id-ID") == 45000
    assert money("45,000", "id-ID") == 45000
    assert money("Rp. 1.234.567", "id-ID") == 1234567
    assert money("7 700", "id-ID") == 7700
    assert money("-9,545", "id-ID") == -9545
    assert money("Rp 58000.00", "id-ID") == 58000
    assert money("0", "id-ID") == 0
    assert money("RM 12.50", "ms-MY") == 1250
    assert money("RM1,234.50", "ms-MY") == 123450
    assert money("-RM 0.50", "ms-MY") == -50
    for text in ["8,64", "8.640", "8.6", "1,2.03", "1000000.00", "NaN", "8.64e0"]:
        with pytest.raises(ValueError):
            money(text, "en-US")
    for text in ["45.12", "45.000.00", "1,2.03", "0123", "100000000", ""]:
        with pytest.raises(ValueError):
            money(text, "id-ID")
    for text in ["RM 12,50", "12.5", "RM 1000000.00"]:
        with pytest.raises(ValueError):
            money(text, "ms-MY")


@given(
    locale=st.sampled_from(tuple(LOCALES.keys())),
    amount=st.integers(min_value=-MONEY_LIMIT, max_value=MONEY_LIMIT),
    grouping=st.booleans(),
)
def test_money_format_parse_roundtrip_property(locale, amount, grouping):
    formatted = format_money(amount, locale, grouping=grouping)
    assert money(formatted, locale) == amount


@given(
    items=st.lists(st.integers(min_value=0, max_value=1_000_000), min_size=1, max_size=20),
    tax=st.one_of(st.none(), st.integers(min_value=0, max_value=200_000)),
    discount=st.one_of(st.none(), st.integers(min_value=0, max_value=200_000)),
    err=st.integers(min_value=-50_000, max_value=50_000),
)
def test_exact_reconciliation_difference_property(items, tax, discount, err):
    total = sum(items) + (tax or 0) - (discount or 0) + err
    values = {
        "items": [{"name": f"i{i}", "amount": amt} for i, amt in enumerate(items)],
        "tax": tax,
        "discount": discount,
        "total": total,
    }
    assert difference(values) == err


def test_indonesian_and_malaysian_proposal_extraction():
    idr_tokens = tokens_for(
        [
            "20/11/2026",
            "1 REAL GANACHE 16,500",
            "2 EGG TART 26.000",
            "Service Charge 2.000",
            "Diskon -2,500",
            "PB1 10% Rp 4.000",
            "Total Bayar Rp 46.000",
            "Cash 50,000",
            "Change 4,000",
        ]
    )
    idr_prop = proposal(idr_tokens, "id-ID")
    assert idr_prop["values"]["date"] == "2026-11-20"
    assert idr_prop["values"]["items"] == [
        {"name": "1 REAL GANACHE", "amount": 16500},
        {"name": "2 EGG TART", "amount": 26000},
    ]
    assert idr_prop["values"]["discount"] == 2500
    assert idr_prop["values"]["tax"] == 4000
    assert idr_prop["values"]["total"] == 46000
    assert idr_prop["differenceMinor"] == 2000  # excludes service charge

    myr_tokens = tokens_for(["Kopitiam", "15/08/2026", "Kaya Toast RM 5.50", "SST 6% RM 0.33", "Total RM 5.83"])
    myr_prop = proposal(myr_tokens, "ms-MY")
    assert myr_prop["values"]["total"] == 583
    assert myr_prop["values"]["tax"] == 33
    assert myr_prop["differenceMinor"] == 0


@pytest.mark.parametrize(
    ("locale", "printed", "total"),
    [("id-ID", "Rp. 35 . 000", 35000), ("en-US", "8 . 64", 864), ("de-DE", "8 , 64", 864)],
)
def test_split_printed_total_punctuation_keeps_every_source_token(locale, printed, total):
    words = tokens_for(["Example Shop", f"Total {printed}"])
    result = proposal(words, locale)
    assert result["values"]["total"] == total
    assert result["sources"]["total"]["text"] == printed
    assert result["sources"]["total"]["tokenIds"] == [word["id"] for word in words[3:]]


def test_missing_total_punctuation_or_digits_are_not_inferred_from_other_lines():
    printed = proposal(tokens_for(["Kaya Toast 5.83", "Total 5 83"]), "ms-MY")
    assert printed["values"]["total"] is None
    assert "missing_total" in printed["warnings"]
    creased = proposal(tokens_for(["Coffee 88.000", "Total 88", "000"]), "id-ID")
    assert creased["values"]["total"] == 88
    assert "total_discrepancy" in creased["warnings"]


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


def test_store_migrates_v1_database_to_v2():
    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as directory:
        db_path = Path(directory) / "v1.sqlite3"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript(
                """
                CREATE TABLE documents (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL CHECK(owner = 'local'),
                    source_hash TEXT NOT NULL,
                    locale TEXT NOT NULL CHECK(locale IN ('en-US', 'de-DE')),
                    status TEXT NOT NULL CHECK(status IN ('processing', 'needs_review', 'confirmed', 'failed')),
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0 CHECK(version BETWEEN 0 AND 40),
                    error_code TEXT
                );
                CREATE TABLE ocr_runs (
                    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                    engine_version TEXT NOT NULL,
                    preprocessing_version TEXT NOT NULL,
                    latency_ms REAL NOT NULL,
                    pages TEXT NOT NULL,
                    tokens TEXT NOT NULL
                );
                CREATE TABLE extracted_fields (
                    document_id TEXT PRIMARY KEY REFERENCES ocr_runs(document_id) ON DELETE CASCADE,
                    proposal TEXT NOT NULL
                );
                CREATE TABLE user_corrections (
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    actor TEXT NOT NULL CHECK(actor = 'local'),
                    reviewed_at INTEGER NOT NULL,
                    values_json TEXT NOT NULL,
                    difference_minor INTEGER,
                    accepted_discrepancy INTEGER NOT NULL CHECK(accepted_discrepancy IN (0, 1)),
                    PRIMARY KEY(document_id, version)
                );
                INSERT INTO documents VALUES (
                    'doc-1', 'local', 'abc', 'en-US', 'needs_review', 1000, 9999999999, 0, NULL
                );
                INSERT INTO ocr_runs VALUES ('doc-1', 'eng', 'geo', 10.0, '[]', '[]');
                INSERT INTO extracted_fields VALUES ('doc-1', '{"values":{"merchant":"Shop"}}');
                PRAGMA user_version = 1;
                """
            )
        store = Store(db_path)
        store.initialize()
        with store.connect() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        idr_id = store.create(b"idr", "id-ID")
        assert store.get(idr_id)["currency"] == "IDR"
        store.delete("doc-1")
        with store.connect() as db:
            assert db.execute("SELECT count(*) FROM ocr_runs WHERE document_id='doc-1'").fetchone()[0] == 0


def test_store_v2_migration_and_owner_isolation():
    from contextlib import closing
    from time import time

    with TemporaryDirectory(dir=ROOT / ".local") as folder:
        db_path = Path(folder) / "v2.sqlite3"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript(
                """
                CREATE TABLE documents (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL CHECK(owner = 'local'),
                    source_hash TEXT NOT NULL,
                    locale TEXT NOT NULL CHECK(locale IN ('en-US', 'de-DE', 'id-ID', 'ms-MY')),
                    status TEXT NOT NULL CHECK(status IN ('processing', 'needs_review', 'confirmed', 'failed')),
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0 CHECK(version BETWEEN 0 AND 40),
                    error_code TEXT
                );
                CREATE TABLE ocr_runs (
                    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                    engine_version TEXT NOT NULL,
                    preprocessing_version TEXT NOT NULL,
                    latency_ms REAL NOT NULL,
                    pages TEXT NOT NULL,
                    tokens TEXT NOT NULL
                );
                CREATE TABLE extracted_fields (
                    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                    proposal TEXT NOT NULL
                );
                CREATE TABLE user_corrections (
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    actor TEXT NOT NULL CHECK(actor = 'local'),
                    reviewed_at INTEGER NOT NULL,
                    values_json TEXT NOT NULL,
                    difference_minor INTEGER,
                    accepted_discrepancy INTEGER NOT NULL CHECK(accepted_discrepancy IN (0, 1)),
                    PRIMARY KEY(document_id, version)
                );
                INSERT INTO documents VALUES
                    ('doc-v2', 'local', 'abc', 'en-US', 'needs_review', 1, 9999999999, 0, NULL);
                INSERT INTO ocr_runs VALUES ('doc-v2', 'doctr', 'geo', 5.0, '[]', '[]');
                INSERT INTO extracted_fields VALUES ('doc-v2', '{"values":{"merchant":"V2 Shop"}}');
                PRAGMA user_version = 2;
                """
            )
        store = Store(db_path, retention_seconds=60)
        store.initialize()
        with store.connect() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 4

        doc_a = store.create(b"img-a", "en-US", owner="demo-a")
        doc_b = store.create(b"img-b", "de-DE", owner="demo-b")
        sample_fields = {
            "values": {"merchant": "Shop", "date": None, "tax": None, "discount": None, "total": 100, "items": []}
        }
        pages = [{"page": 0, "width": 100, "height": 100}]
        assert store.finish(doc_a, pages, [], sample_fields, 1.0, "v1", owner="demo-a")
        assert store.finish(doc_b, pages, [], sample_fields, 1.0, "v1", owner="demo-b")
        assert not store.finish(doc_b, [], [], sample_fields, 1.0, "v1", owner="demo-a")

        assert [d["documentId"] for d in store.list(owner="demo-a")] == [doc_a]
        assert [d["documentId"] for d in store.list(owner="demo-b")] == [doc_b]
        for op in (
            lambda: store.get(doc_a, owner="demo-b"),
            lambda: store.review(doc_a, 0, sample_fields["values"], 0, False, owner="demo-b"),
            lambda: store.delete(doc_a, owner="demo-b"),
        ):
            with pytest.raises(StoreError, match="not_found"):
                op()

        store.review(doc_a, 0, {**sample_fields["values"], "merchant": "Edited"}, 0, False, owner="demo-a")
        with store.connect() as db:
            actor = db.execute("SELECT actor FROM user_corrections WHERE document_id=?", (doc_a,)).fetchone()[0]
            assert actor == "demo-a"

        store.clear(owner="demo-a")
        assert store.list(owner="demo-a") == []
        assert [d["documentId"] for d in store.list(owner="demo-b")] == [doc_b]
        assert store.get(doc_b, owner="demo-b")["documentId"] == doc_b
        assert store.get("doc-v2", owner="local")["merchant"] == "V2 Shop"

        with store.connect() as db:
            db.execute("UPDATE documents SET expires_at=? WHERE id=?", (int(time()) - 5, doc_b))
        store.expire()
        assert store.list(owner="demo-b") == []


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
