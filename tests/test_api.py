import base64
import time
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from backend.app import create_app
from backend.geometry import preprocess
from backend.media import prepare

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "evaluation/images/grocer-01.jpg"
WRITE_HEADERS = {"X-Receipt-Client": "1"}


class StubPipeline:
    async def run(self, raw: bytes, *, corrected: bool = True, corners=None):
        if raw == b"%PDF-corrupt":
            from backend.pipeline import PipelineError

            raise PipelineError("corrupt_input")
        pages = prepare(raw, corrected=corrected, corners=corners)
        tokens = [
            {
                "id": "p0t0",
                "page": 0,
                "line": [1, 1, 0],
                "text": "Birch",
                "box": [10, 10, 40, 20],
                "confidence": 95.0,
            },
            {
                "id": "p0t1",
                "page": 0,
                "line": [1, 1, 0],
                "text": "Market",
                "box": [55, 10, 50, 20],
                "confidence": 94.0,
            },
            {
                "id": "p0t2",
                "page": 0,
                "line": [1, 1, 1],
                "text": "Apples",
                "box": [10, 40, 50, 20],
                "confidence": 92.0,
            },
            {
                "id": "p0t3",
                "page": 0,
                "line": [1, 1, 1],
                "text": "8.00",
                "box": [80, 40, 40, 20],
                "confidence": 93.0,
            },
            {
                "id": "p0t4",
                "page": 0,
                "line": [1, 1, 2],
                "text": "Tax",
                "box": [10, 70, 30, 20],
                "confidence": 91.0,
            },
            {
                "id": "p0t5",
                "page": 0,
                "line": [1, 1, 2],
                "text": "0.64",
                "box": [80, 70, 40, 20],
                "confidence": 91.0,
            },
            {
                "id": "p0t6",
                "page": 0,
                "line": [1, 1, 3],
                "text": "Total",
                "box": [10, 100, 40, 20],
                "confidence": 96.0,
            },
            {
                "id": "p0t7",
                "page": 0,
                "line": [1, 1, 3],
                "text": "8.64",
                "box": [80, 100, 40, 20],
                "confidence": 96.0,
            },
        ]
        return {"pages": pages, "tokens": tokens, "latencyMs": 12.5}


def test_api_lifecycle_headers_limits_and_exports():
    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as folder:
        app = create_app(Path(folder), pipeline=StubPipeline())
        with TestClient(app, base_url="http://127.0.0.1:8050") as client:
            live = client.get("/health/live")
            assert live.status_code == 200
            assert live.json()["status"] == "ok"
            assert live.headers["x-frame-options"] == "DENY"
            assert live.headers["cache-control"] == "no-store"

            assert client.get("/samples/receipt.jpg").status_code == 200
            assert client.get("/favicon.ico").status_code == 204
            assert client.get("/health/live", headers={"Host": "evil.example"}).status_code == 403

            # Boundary checks: missing CSRF header, bad origin, invalid locale, bad content-length
            assert client.post("/api/v1/documents", content=b"123").status_code == 403
            assert (
                client.get("/api/v1/documents", headers={"Origin": "https://evil.example"}).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/documents?locale=xx-YY",
                    headers=WRITE_HEADERS,
                    content=b"123",
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/documents",
                    headers={**WRITE_HEADERS, "Content-Encoding": "gzip"},
                    content=b"123",
                ).status_code
                == 415
            )
            assert (
                client.post(
                    "/api/v1/documents",
                    headers={**WRITE_HEADERS, "Content-Length": "bad"},
                    content=b"123",
                ).status_code
                == 400
            )
            assert (
                client.post("/api/v1/documents", headers=WRITE_HEADERS, content=b"").status_code
                == 400
            )

            raw = FIXTURE.read_bytes()
            created = client.post("/api/v1/documents?locale=en-US", headers=WRITE_HEADERS, content=raw)
            assert created.status_code == 202
            doc_id = created.json()["documentId"]

            detail = None
            for _ in range(30):
                res = client.get(f"/api/v1/documents/{doc_id}")
                assert res.status_code == 200
                detail = res.json()
                if detail["status"] != "processing":
                    break
                time.sleep(0.02)
            assert detail is not None
            assert detail["status"] == "needs_review"
            assert detail["previewAvailable"] is True
            assert len(client.get("/api/v1/documents").json()["documents"]) == 1

            orig_png = client.get(f"/api/v1/documents/{doc_id}/pages/0/original")
            corr_png = client.get(f"/api/v1/documents/{doc_id}/pages/0/corrected")
            assert orig_png.status_code == 200 and orig_png.headers["content-type"] == "image/png"
            assert corr_png.status_code == 200 and corr_png.headers["content-type"] == "image/png"
            assert client.get(f"/api/v1/documents/{doc_id}/pages/1/original").status_code == 404
            assert client.get(f"/api/v1/documents/{doc_id}/export").status_code == 409

            invalid_review = client.patch(
                f"/api/v1/documents/{doc_id}/review",
                headers=WRITE_HEADERS,
                content=b"{not-json",
            )
            assert invalid_review.status_code == 422

            payload = {
                "version": 0,
                "merchant": "Birch Market",
                "date": "2026-06-10",
                "tax": "0.64",
                "discount": "",
                "total": "8.64",
                "items": [{"name": "Apples", "amount": "8.00"}],
                "confirmed": True,
                "acceptDiscrepancy": False,
            }
            saved = client.patch(f"/api/v1/documents/{doc_id}/review", headers=WRITE_HEADERS, json=payload)
            assert saved.status_code == 200
            assert saved.json()["status"] == "confirmed"
            assert saved.json()["version"] == 1

            conflict = client.patch(f"/api/v1/documents/{doc_id}/review", headers=WRITE_HEADERS, json=payload)
            assert conflict.status_code == 409

            exp_json = client.get(f"/api/v1/documents/{doc_id}/export?format=json")
            assert exp_json.status_code == 200
            assert exp_json.json()["totalMinor"] == 864
            exp_csv = client.get(f"/api/v1/documents/{doc_id}/export?format=csv")
            assert exp_csv.status_code == 200
            assert "Apples,800" in exp_csv.text

            deleted = client.delete(f"/api/v1/documents/{doc_id}", headers=WRITE_HEADERS)
            assert deleted.status_code == 204
            assert client.get(f"/api/v1/documents/{doc_id}").status_code == 404

            # Failed document path
            failed = client.post("/api/v1/documents", headers=WRITE_HEADERS, content=b"%PDF-corrupt")
            assert failed.status_code == 202
            fail_id = failed.json()["documentId"]
            for _ in range(30):
                row = client.get(f"/api/v1/documents/{fail_id}").json()
                if row["status"] == "failed":
                    assert row["errorCode"] == "corrupt_input"
                    break
                time.sleep(0.02)


def test_geometry_deskew_and_media_prepare_paths():
    canvas = np.full((320, 420, 3), 245, dtype=np.uint8)
    for row in range(60, 260, 32):
        cv2.putText(canvas, f"Item {row} 12.50", (40, row), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2)
    rot = cv2.getRotationMatrix2D((210, 160), 3.5, 1.0)
    tilted = cv2.warpAffine(canvas, rot, (420, 320), borderValue=(245, 245, 245))
    clean, matrix, metrics = preprocess(tilted)
    assert clean.shape[:2] == (320, 420)
    assert matrix.shape == (3, 3)
    assert abs(metrics["deskewDegrees"]) > 0.8

    buf = BytesIO()
    Image.fromarray(tilted).save(buf, format="PNG")
    prepared = prepare(buf.getvalue(), corrected=False)
    assert len(prepared) == 1
    assert prepared[0]["corrected"]["data"] == prepared[0]["original"]["data"]
    assert base64.b64decode(prepared[0]["original"]["data"]).startswith(b"\x89PNG")


def test_capabilities_and_extractor_routing():
    class UnsupportedStubExtractor:
        name = "llm"
        version = "stub"

        def extract(self, tokens, locale, *, image=None):
            from backend.extractors.base import reconcile_provenance

            return reconcile_provenance(
                {
                    "merchant": "Ghost Store",
                    "date": None,
                    "tax": 64,
                    "discount": None,
                    "total": 999,
                    "items": [{"name": "Apples", "amount": 800}],
                },
                tokens,
                locale,
                meta={"name": self.name, "version": self.version},
            )

    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as folder:
        app = create_app(Path(folder), pipeline=StubPipeline())
        with TestClient(app, base_url="http://127.0.0.1") as client:
            caps = client.get("/api/v1/capabilities")
            assert caps.status_code == 200
            body = caps.json()
            assert body["llmEnabled"] is False
            assert body["mode"] == "local"
            assert client.post(
                "/api/v1/documents?extractor=llm",
                headers=WRITE_HEADERS,
                content=FIXTURE.read_bytes(),
            ).status_code == 422

        app_with_stub = create_app(
            Path(folder),
            pipeline=StubPipeline(),
            extractors={"deterministic": UnsupportedStubExtractor(), "llm": UnsupportedStubExtractor()},
        )
        with TestClient(app_with_stub, base_url="http://127.0.0.1") as client:
            caps = client.get("/api/v1/capabilities").json()
            assert caps["llmEnabled"] is True
            res = client.post(
                "/api/v1/documents?extractor=llm",
                headers=WRITE_HEADERS,
                content=FIXTURE.read_bytes(),
            )
            assert res.status_code == 202
            doc_id = res.json()["documentId"]
            detail = None
            for _ in range(40):
                row = client.get(f"/api/v1/documents/{doc_id}").json()
                if row["status"] == "needs_review":
                    detail = row
                    break
                time.sleep(0.02)
            assert detail is not None
            proposal = detail["proposal"]
            assert proposal["extractor"]["name"] == "llm"
            assert "unsupported_fields" in proposal["warnings"]
            assert proposal["sources"]["merchant"]["unsupported"] is True
            assert proposal["sources"]["total"]["unsupported"] is True
            assert proposal["sources"]["tax"]["unsupported"] is False

            # Manual corner adjustment & validation
            bad_corners = client.post(
                f"/api/v1/documents/{doc_id}/corners",
                headers=WRITE_HEADERS,
                json={"corners": [[0, 0], [0, 0], [100, 100], [10, 10]]},
            )
            assert bad_corners.status_code == 422

            good_corners = client.post(
                f"/api/v1/documents/{doc_id}/corners",
                headers=WRITE_HEADERS,
                json={"corners": [[15, 15], [385, 15], [385, 385], [15, 385]]},
            )
            assert good_corners.status_code == 200
            reprocessed = good_corners.json()
            assert reprocessed["pages"][0]["geometry"]["quadSource"] == "manual"
            assert reprocessed["pages"][0]["geometry"]["quadDetected"] is True


def test_demo_mode_limits_samples_session_and_bind_guard(monkeypatch):
    import pytest

    from backend.extractors.llm_extractor import is_llm_enabled
    from backend.serve import resolve_bind_config

    bind_all = "0.0.0" + ".0"
    monkeypatch.setenv("RECEIPT_MODE", "local")
    monkeypatch.setenv("RECEIPT_HOST", bind_all)
    with pytest.raises(RuntimeError):
        resolve_bind_config()

    monkeypatch.setenv("RECEIPT_MODE", "demo")
    monkeypatch.setenv("RECEIPT_HOST", bind_all)
    monkeypatch.setenv("RECEIPT_LLM_ENABLED", "1")
    monkeypatch.delenv("RECEIPT_DEMO_LLM_ALLOWED", raising=False)
    mode, host, _port, _proxy = resolve_bind_config()
    assert (mode, host) == ("demo", bind_all)
    assert is_llm_enabled() is False

    monkeypatch.setenv("RECEIPT_DEMO_TTL_SECONDS", "9999")
    monkeypatch.setenv("RECEIPT_DEMO_RATE_LIMIT", "2")
    monkeypatch.setenv("RECEIPT_DEMO_RATE_WINDOW", "60")
    monkeypatch.delenv("RECEIPT_TRUST_PROXY", raising=False)

    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local") as folder:
        app = create_app(Path(folder), pipeline=StubPipeline(), mode="demo")
        with TestClient(app, base_url="https://demo.example.com") as client:
            caps = client.get("/api/v1/capabilities")
            assert caps.status_code == 200
            body = caps.json()
            assert body["mode"] == "demo"
            assert body["demoTtlSeconds"] == 1800
            assert body["llmEnabled"] is False

            sample = client.get("/samples/cord/cord-cafe-02")
            assert sample.status_code == 200
            assert sample.headers["content-type"] == "image/jpeg"
            assert client.get("/samples/cord/unknown").status_code == 404

            sample_bytes = FIXTURE.read_bytes()
            r1 = client.post("/api/v1/documents", headers=WRITE_HEADERS, content=sample_bytes)
            r2 = client.post("/api/v1/documents", headers=WRITE_HEADERS, content=sample_bytes)
            assert r1.status_code == 202 and r2.status_code == 202
            # Spoofed X-Forwarded-For must NOT bypass pre-decode per-client rate limits when proxy is untrusted.
            throttled = client.post(
                "/api/v1/documents",
                headers={**WRITE_HEADERS, "X-Forwarded-For": "203.0.113.9"},
                content=b"",
            )
            assert throttled.status_code == 429
            assert "Retry-After" in throttled.headers

            cleared = client.delete("/api/v1/session", headers=WRITE_HEADERS)
            assert cleared.status_code == 204
            assert client.get("/api/v1/documents").json()["documents"] == []



