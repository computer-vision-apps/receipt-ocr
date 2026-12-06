# Dataset, Model & Sample Register

Every dataset, bundled sample, and model checkpoint used by Receipt Desk is pinned below with provenance, exact file sizes or counts, SHA-256 digests where verified, and licensing obligations.

## 1. Datasets

### `naver-clova-ix/cord-v2` (Real evaluation & bundled samples)

- **Source & paper:** [`naver-clova-ix/cord-v2`](https://huggingface.co/datasets/naver-clova-ix/cord-v2) — Seunghyun Park et al., *CORD: A Consolidated Receipt Dataset for Post-OCR Parsing*, NeurIPS 2019 Workshop on Document Intelligence (Clova AI / NAVER Corp.).
- **License:** Creative Commons Attribution 4.0 International (**CC BY 4.0**).
- **Local manifest:** Generated from Hugging Face Parquet pins via `python -m evaluation.prepare_cord` into `.local/datasets/cord-v2/manifest.json` (git-ignored; manifest SHA-256 `03dd4a66127ad83a0c23a2025637a8c039ef182a564d57c58119fd319a0dc7d5`).
- **Frozen splits & denominators (`test`, `n = 100`):**
  - `validation`: `100` receipts (`6` near-duplicate images marked `excludedFromTuning` relative to test via dhash overlap checks).
  - `test`: `100` receipts — **`95/100`** non-null `total`, **`41/100`** non-null `tax`, **`9/100`** non-null `discount`, **`100/100`** `items` bags, **`37/100`** `roi` corner polygons, **`0/100`** `merchant` or `date` annotations (CORD v2 removes `store_info` and `payment_info`).
- **Label provenance & known artifacts:**
  - `expectedText` word strings come directly from CORD human-annotated `valid_line` transcriptions.
  - Numeric target amounts (`total`, `tax`, `discount`, item prices) are **program-derived** from CORD string amounts via `parse_cord_idr` in `evaluation/prepare_cord.py`. Two test-split receipts carry a `100x` parsing artifact where Western dot/comma formatting mixed decimals: `cord-test-047` (`"63,000.00"` -> `6300000`) and `cord-test-067` (`"9.500,00"` -> `950000`). Both rows remain unmodified in the frozen manifest and are disclosed here.
  - **Post-inspection status:** Geometry thresholds (`backend/geometry.py`, commit `9eb0afb`) and parser normalizers (`backend/domain.py`) were refined after inspecting CORD validation receipts and `cord-test-074`, so all CORD `test` metrics are **post-inspection** (non-blind).
- **Attribution for redistributed samples ([`samples/ATTRIBUTION.md`](../samples/ATTRIBUTION.md)):**
  - `samples/cord-bakery-01.jpg`, `samples/cord-cafe-02.jpg`, `samples/cord-mart-03.jpg`: EXIF-stripped JPEG copies (`<= 1000 px` max side, quality 85) from CORD validation split; publisher PII blurs preserved.
  - `samples/cord-crease-04.png`: EXIF-stripped lossless PNG copy (`864 x 1296`, `1,323,076 B`) of `docs/evidence/failures/cord-test-045.png` (CORD test index 45, paper-crease split total `88.000` -> `88` IDR); publisher PII blurs preserved.
  - `docs/evidence/failures/cord-test-013.png`, `044.png`, `045.png`, `065.png`, `068.png`: Unmodified CORD v2 test-split failure diagnostic images (`0` EXIF tags).

### Synthetic Receipt Suite (`evaluation/images/*`)

- **Origin & license:** Generated locally by [`evaluation/generate.py`](../evaluation/generate.py) under the repository **MIT** license ([LICENSE](../LICENSE)).
- **Splits (`n = 24` total):** `12` `development` + `12` `evaluation` across six synthetic store templates (`grocer`, `cafe`, `kiosk`, `hardware`, `bookshop`, `bakery`), template-disjoint across splits (`evaluation/manifest.json`). Includes cropped edges, perspective skew, fold creases, lighting falloff, and blur (`grocer-01.jpg` is also served as the UI synthetic sample).

### Blind Real-Photo Evaluation (`blind_test`, currently `n = 0`)

- **Tooling & protocol:** [`evaluation/freeze_blind.py`](../evaluation/freeze_blind.py) freezes EXIF-free, redacted user/reviewer camera photos with `labelProvenance: "independent_human"` into `.local/datasets/blind-v1/manifest.json` + `.sha256` sidecar and blocks duplicates/CORD overlap via SHA-256 + dhash (it requires explicit provenance and a usable CORD comparison register, and verification and blind scoring re-hash every image). Currently **`0` frozen blind receipts** exist until mobile camera captures and independent human transcriptions are supplied ([docs/receipt-protocol.md](receipt-protocol.md)).

---

## 2. Models & Weights

All runtime model downloads must happen explicitly via `python -m backend.warmup` with exact byte-size and 64-character SHA-256 verification defined in [`backend/model_assets.py`](../backend/model_assets.py). Runtime app endpoints refuse uncached weights offline.

| Asset / Model | Role | Source & License | Exact Version / Revision | Size / SHA-256 Verification | Runtime & Distribution Status |
| --- | --- | --- | --- | --- | --- |
| `fast_tiny` | Default OCR text detector | Mindee (`python-doctr`), **Apache-2.0** | `v0.8.1` (`fast_tiny-1acac421.pt`) | `54,392,859 B` · `1acac421f5a89fc8da8bbe241c7b289cceda4cc1237b57da430a4ba1c39454c4` | Downloaded on warmup; not committed to git |
| `crnn_mobilenet_v3_small` | Default OCR text recognizer | Mindee (`python-doctr`), **Apache-2.0** | `v0.3.1` (`crnn_mobilenet_v3_small_pt-3b919a02.pt`) | `8,420,979 B` · `3b919a024482e79893bdc3819a1a5ae7003249f7b73fe0ea36ba9cebed02024b` | Downloaded on warmup; not committed to git |
| `db_resnet50` | Comparison OCR detector (`--all-ocr`) | Mindee (`python-doctr`), **Apache-2.0** | `v0.7.0` (`db_resnet50-79bd7d70.pt`) | `102,021,912 B` · `79bd7d702506703b89cf11afa42d12aebf5cf25c3618e6ffd5f85772240ca483` | Optional benchmark comparison; not committed |
| `crnn_vgg16_bn` | Comparison OCR recognizer (`--all-ocr`) | Mindee (`python-doctr`), **Apache-2.0** | `v0.12.0` (`crnn_vgg16_bn-0417f351.pt`) | `63,303,144 B` · `0417f3511f5c75369bdcbe06539853b9c2d170aa3baceb2acc454c775ddac087` | Optional benchmark comparison; not committed |
| `donut-base-finetuned-cord-v2` | Opt-in local VLM extractor (`--include-donut`) | NAVER Clova AI, **MIT** (trained on CORD v2 **CC BY 4.0**) | `8003d433113256b4ce3a0f5bf604b29ff78a7451` (7 files) | `806,248,251 B` weights (`31b78e3d3891072de8e2bf3553b71782242a1f3b589b914ec2b03feff7b14c54`) + 6 pinned configs | Opt-in warmup (`--include-donut`); not in base Docker image |
| `PaddleOCR PP-OCRv4 (en)` | Benchmark comparison (`paddleocr 3.7.0`) | PaddlePaddle, **Apache-2.0** | `3.7.0` (isolated `.local/paddle-bench-venv`) | Managed by `evaluation/paddle_adapter.py` | Eval-only sidecar; not shipped in runtime image |
| `Ollama gemma4:latest` | Opt-in local LLM extractor | Google / Ollama, **Gemma Terms of Use** | `gemma4:latest` (`~9.6 GB` on disk) | External Ollama daemon managed by operator | Disabled by default (`RECEIPT_LLM_ENABLED=0`); external daemon |

## 3. Third-party software license compatibility

All runtime dependencies in [`backend/requirements.lock.txt`](../backend/requirements.lock.txt) and [`package-lock.json`](../package-lock.json) (`FastAPI` MIT, `Pydantic` MIT, `PyTorch` BSD/MIT/Apache-2.0, `torchvision` BSD, `python-doctr` Apache-2.0, `OpenCV` Apache-2.0, `Pillow` MIT-CMU, `pypdfium2` BSD-3-Clause/Apache-2.0, `Transformers` Apache-2.0, `React` MIT, `Vite` MIT) use permissive licenses compatible with the repository MIT license ([LICENSE](../LICENSE)), with no AGPL dependencies.
