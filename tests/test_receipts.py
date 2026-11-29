import asyncio
import csv
from datetime import date
from io import BytesIO, StringIO
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
import numpy as np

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
    return [{"id": f"{line}-{index}", "page": 0, "line": [1, 1, line], "text": word, "confidence": 91.0,
             "box": [index * 95 + 1, line * 40 + 1, 90, 38]}
            for line, words in enumerate(lines) for index, word in enumerate(words.split())]


class MoneyTests(unittest.TestCase):
    def test_misread_stays_in_proposal_with_box_and_confirmation_is_required(self):
        for locale, dot in (("en-US", "."), ("de-DE", ",")):
            with self.subTest(locale=locale):
                tokens = tokens_for(["Birch Market", "2026-06-10", f"Apples 3{dot}25", f"Oat Milk 4{dot}75",
                                     f"Tax 0{dot}64", f"Total 8{dot}84"])
                extracted = proposal(tokens, locale)
                self.assertEqual(extracted["differenceMinor"], 20)
                self.assertEqual(extracted["values"]["total"], 884)
                self.assertIn("total_discrepancy", extracted["warnings"])
                source = extracted["sources"]["total"]
                self.assertEqual(source["text"], f"8{dot}84")
                self.assertEqual(source["tokenIds"], [tokens[-1]["id"]])
                self.assertEqual(tokens[-1]["box"], [96, 201, 90, 38])
                review = Review(version=0, merchant="Birch Market", date=date(2026, 6, 10), tax=f"0{dot}64",
                                total=f"8{dot}64", items=[{"name": "Apples", "amount": f"3{dot}25"},
                                                         {"name": "Oat Milk", "amount": f"4{dot}75"}],
                                confirmed=False)
                with self.assertRaisesRegex(ValueError, "confirmation_required"):
                    normalize_review(review, locale)
                finalized, delta = normalize_review(review.model_copy(update={"confirmed": True}), locale)
                self.assertEqual((finalized["total"], delta), (864, 0))
                wrong = review.model_copy(update={"confirmed": True, "total": f"8{dot}84"})
                with self.assertRaisesRegex(ValueError, "discrepancy_confirmation_required"):
                    normalize_review(wrong, locale)
                self.assertEqual(normalize_review(wrong.model_copy(update={"acceptDiscrepancy": True}), locale)[1], 20)
                self.assertEqual(extracted["values"]["total"], 884)

    def test_number_forms_and_separators_are_exact(self):
        self.assertEqual(money("$1,234.05", "en-US"), 123405)
        self.assertEqual(money("1.234,05 €", "de-DE"), 123405)
        self.assertEqual(money("-0,01", "de-DE"), -1)
        for text in ["8,64", "8.640", "8.6", "1,2.03", "1000000.00", "NaN", "8.64e0"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                money(text, "en-US")

    def test_discount_ambiguity_and_summary_labels(self):
        evidence = tokens_for(["Shop", "2026-06-10", "Item 8.00", "Subtotal 8.00", "Coupon -0.50",
                               "Sales Tax 0.64", "Total 8.14", "Grand Total 8.21", "Cash 10.00"])
        extracted = proposal(evidence, "en-US")
        self.assertEqual(extracted["values"]["discount"], 50)
        self.assertEqual(extracted["values"]["total"], 821)
        self.assertEqual(extracted["differenceMinor"], 7)
        self.assertIn("ambiguous_total", extracted["warnings"])
        self.assertEqual(len(extracted["values"]["items"]), 1)
        self.assertIsNone(difference({"total": 100, "items": []}))
        missing = proposal(tokens_for(["Receipt", "2026-02-30"]), "en-US")
        self.assertIn("missing_date", missing["warnings"])

    def test_redaction_retains_boxes_and_csv_neutralizes_formulas(self):
        found = tokens_for(["Visa 4111 1111 1111 1111", "fake@example.invalid", "TOTAL 8.64"])
        clean = redact_tokens(found)
        self.assertEqual([token["text"] for token in clean], ["Visa"] + ["[redacted]"] * 5 + ["TOTAL", "8.64"])
        self.assertEqual([token["box"] for token in found], [token["box"] for token in clean])
        data = export_data({"version": 1, "currency": "USD", "locale": "en-US", "rawText": "private",
                            "review": {"values": {"merchant": " =1+1", "total": 864, "date": None,
                                                  "discount": None, "tax": 64,
                                                  "items": [{"name": "fake@example.invalid", "amount": 800}]},
                                       "differenceMinor": 0, "acceptedDiscrepancy": False}})
        self.assertNotIn("rawText", data)
        self.assertEqual(data["items"][0]["name"], "[redacted]")
        self.assertEqual(list(csv.DictReader(StringIO(export_csv(data))))[0]["merchant"], "'=1+1")
        self.assertEqual(csv_cell(-22), -22)

    def test_edit_distance(self):
        self.assertEqual(distance("kitten", "sitting"), 3)
        self.assertEqual(distance("a b".split(), "a c d".split()), 2)


class MediaTests(unittest.TestCase):
    def test_bad_input_page_and_pixel_limit(self):
        for raw, expected in [(b"%PDF-invalid", "corrupt_input"), (b"plain text", "unsupported"),
                              (b"\xff\xd8\xffBAD", "corrupt_input"),
                              (b"\x89PNG\r\n\x1a\nBAD", "corrupt_input")]:
            with self.subTest(expected=expected), self.assertRaisesRegex(MediaError, expected):
                decode(raw)
        image = Image.new("RGB", (5001, 40), "white")
        content = BytesIO()
        image.save(content, "PNG")
        with self.assertRaisesRegex(MediaError, "pixel_limit"):
            decode(content.getvalue())
        card = Image.new("RGB", (80, 80), "white")
        for pages in (1, 2, 3):
            content = BytesIO()
            card.save(content, "PDF", save_all=True, append_images=[card] * (pages - 1))
            if pages <= 2:
                self.assertEqual(len(decode(content.getvalue())), pages)
            else:
                with self.assertRaisesRegex(MediaError, "page_limit"):
                    decode(content.getvalue())

    def test_transform_preserves_page_vertex_coordinates(self):
        source = Path(ROOT / "evaluation/images/grocer-02.jpg").read_bytes()
        image = decode(source)[0]
        gray = image[:, :, 0]
        quad = page_quad(gray)
        corrected, matrix, found = rectify(gray)
        self.assertTrue(found)
        points = np.column_stack((quad, np.ones(4))) @ matrix.T
        points = points[:, :2] / points[:, 2:]
        np.testing.assert_allclose(points[0], [12, 12], atol=0.01)
        self.assertEqual(corrected.shape[1], round(points[1, 0]) + 12)
        self.assertFalse(rectify(np.zeros((120, 120), dtype=np.uint8))[2])


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_output_limit_and_deadline(self):
        with TemporaryDirectory(dir=ROOT / ".local") as cwd:
            with self.assertRaisesRegex(PipelineError, "test_output_limit"):
                await run_worker([sys._base_executable, "-c", "import sys; sys.stdout.write('a'*200000)"],
                                 b"", cwd=cwd, timeout=5, limit=32000, stage="test")
            with self.assertRaisesRegex(PipelineError, "test_timeout"):
                await run_worker([sys._base_executable, "-c", "import time; time.sleep(10)"],
                                 b"", cwd=cwd, timeout=0.1, limit=32000, stage="test")

    async def test_two_page_pdf_has_separate_ocr_coordinates(self):
        with Image.open(FIXTURE) as receipt:
            page = receipt.convert("RGB")
        buffer = BytesIO()
        page.save(buffer, "PDF", save_all=True, append_images=[page])
        with TemporaryDirectory(dir=ROOT / ".local") as folder:
            scratch = Path(folder)
            result = await Pipeline(scratch).run(buffer.getvalue())
            self.assertEqual(len(result["pages"]), 2)
            amounts = [token for token in result["tokens"] if token["text"] == "8.64"]
            self.assertEqual([token["page"] for token in amounts], [0, 1])
            self.assertEqual(len({token["id"] for token in amounts}), 2)
            self.assertEqual(list(scratch.iterdir()), [])

    async def test_ocr_timeout_corrupt_and_success_all_clear_worker_directory(self):
        with TemporaryDirectory(dir=ROOT / ".local") as directory:
            scratch = Path(directory)
            with self.assertRaisesRegex(PipelineError, "ocr_timeout"):
                await Pipeline(scratch, ocr_timeout=0.001).run(FIXTURE.read_bytes())
            self.assertEqual(list(scratch.iterdir()), [])
            with self.assertRaisesRegex(PipelineError, "corrupt_input"):
                await Pipeline(scratch).run(b"%PDF-corrupt")
            self.assertEqual(list(scratch.iterdir()), [])
            result = await Pipeline(scratch).run(FIXTURE.read_bytes())
            self.assertEqual(proposal(result["tokens"], "en-US")["values"]["total"], 864)
            self.assertEqual(list(scratch.iterdir()), [])


class StoreTests(unittest.TestCase):
    def test_version_conflict_delete_cascade_and_expiry(self):
        with TemporaryDirectory(dir=ROOT / ".local") as directory:
            store = Store(Path(directory) / "test.sqlite3")
            store.initialize()
            document_id = store.create(b"synthetic", "en-US")
            kept = {"merchant": "Shop"}
            self.assertTrue(store.finish(document_id, [], [], {"values": kept}, 2, "test"))
            store.review(document_id, 0, kept, 0, False)
            with self.assertRaisesRegex(StoreError, "version_conflict"):
                store.review(document_id, 0, kept, 0, False)
            store.review(document_id, 1, {"merchant": "Updated"}, 0, False)
            self.assertEqual(store.get(document_id)["version"], 2)
            with store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM user_corrections").fetchone()[0], 2)
            store.delete(document_id)
            with store.connect() as db:
                for table in ("documents", "ocr_runs", "extracted_fields", "user_corrections"):
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            expiring = store.create(b"other", "de-DE")
            with store.connect() as db:
                db.execute("UPDATE documents SET expires_at=0 WHERE id=?", (expiring,))
            store.expire()
            self.assertEqual(store.list(), [])
            interrupted = store.create(b"interrupt", "en-US")
            store.initialize()
            self.assertEqual(store.get(interrupted)["errorCode"], "interrupted")

    def test_split_truth_and_checksums(self):
        manifest = json.loads((ROOT / "evaluation/manifest.json").read_bytes())
        fixtures = manifest["fixtures"]
        self.assertGreaterEqual(len(fixtures), 20)
        self.assertEqual(len({fixture["id"] for fixture in fixtures}), len(fixtures))
        development = {f["template"] for f in fixtures if f["split"] == "development"}
        evaluation = {f["template"] for f in fixtures if f["split"] == "evaluation"}
        self.assertTrue(development and evaluation)
        self.assertTrue(development.isdisjoint(evaluation))
        for fixture in fixtures:
            raw = (ROOT / "evaluation" / fixture["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), fixture["sha256"])
            self.assertEqual(difference(fixture["fields"]), 0)
