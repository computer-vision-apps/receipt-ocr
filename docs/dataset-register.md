# Dataset Register

This register records the license, attribution, known limitations, and split policy for every dataset evaluated or referenced by Receipt Desk. Raw third-party datasets and model weights are never committed to Git; download scripts verify SHA-256 digests into `.local/datasets/`.

## Active real-world benchmark

### CORD v2 (Consolidated Receipt Dataset)

- **Source:** [clovaai/cord](https://github.com/clovaai/cord) and [naver-clova-ix/cord-v2](https://huggingface.co/datasets/naver-clova-ix/cord-v2)
- **License:** Creative Commons Attribution 4.0 International (**CC BY 4.0**), checked 2026-12-01. Allows commercial, non-commercial, modification, and demo redistribution with attribution.
- **Attribution:** Seunghyun Park, Seung Shin, Bado Lee, Junyeop Lee, Jaeheung Surh, Minjoon Seo, and Hwalsuk Lee, *CORD: A Consolidated Receipt Dataset for Post-OCR Parsing*, Document Intelligence Workshop at NeurIPS 2019.
- **Scope and content:** 1,000 real Indonesian shop and restaurant receipts (800 train, 100 validation, 100 test) with receipt photos, word bounding polygons (`valid_line[].words[].quad`), line indices (`row_id`), optional receipt boundary polygons (`roi`), and hierarchical `gt_parse` annotations.
- **Classes removed from public release:** Per the upstream repository changelog (`2019-12-12` and `2020-02-10`), `store_info`, `payment_info`, and `etc` superclasses were removed from the public release due to Indonesian legal restrictions, and 12 unused subclasses (`menu.sub_num`, `menu.sub_discountprice`, `void_menu.num`, `void_menu.unitprice`, `void_menu.cnt`, `void_menu.etc`, `subtotal.subtotal_count`, `subtotal.tax_and_service`, and `void_total.*`) were removed from the schema, leaving 30 classes across `menu`, `void_menu`, `subtotal`, and `total`. Because `store_info` and `payment_info` are absent, CORD v2 evaluates line items, subtotal, tax, discount, service charges, and total, while **merchant name** and **receipt date** cannot be scored against CORD v2 ground truth.
- **Pinned artifacts (Hugging Face Parquet LFS SHA-256):**
  - `data/validation-00000-of-00001-cc3c5779fe22e8ca.parquet` (`242,080,800` bytes) — `0d0f6dac11fdcc549de2746aa9f53136a3bc22a2a1aff2b0b847f7622ad60c15`
  - `data/test-00000-of-00001-9c204eb3f4e11791.parquet` (`234,202,795` bytes) — `51c65f1788faff392abe2a0b55b023eb23e9be551c509138eaa3a832514224e7`
- **Split discipline:** Upstream validation (100 receipts) is used for inspection, formatting analysis, and rule tuning. Upstream test (100 receipts) is kept frozen until final evaluation. Cross-split deduplication using 64-bit difference hashing detected zero exact byte duplicates and 1 near-identical re-encoded receipt (`cord-validation-059` matching `cord-test-038`, 64-bit dHash Hamming distance `0`, pixel MAE `0.007`); `prepare_cord.py` flags that duplicate (`excludedFromTuning: true`) so tuning uses the 99 non-overlapping validation receipts while preserving the official 100-receipt test split for reporting. Note that because CORD v2 removed `store_info`, store-level grouping across all 100 validation and 100 test images cannot be guaranteed beyond upstream's split and perceptual deduplication.

## Evaluated and skipped datasets

### SROIE 2019 (ICDAR Robust Reading Challenge on Scanned Receipts)

- **Source:** [ICDAR 2019 RRC Task 13](https://rrc.cvc.uab.es/?ch=13) and community mirrors (e.g. `zzzDavid/ICDAR-2019-SROIE`).
- **License check (2026-12-01):** Primary portal (`rrc.cvc.uab.es`) failed DNS resolution (`getaddrinfo failed`) during inspection, community mirrors do not include an explicit permissive license file for the raw scanned merchant receipts, and third-party redistribution portals carry non-commercial academic-only disclaimers.
- **Decision:** **Skipped.** Because Receipt Desk ships under the MIT License and includes a public demo mode, datasets without verifiable permissive terms for raw merchant images are excluded unless explicit authorization is confirmed.

## Regression and private datasets

### Synthetic regression fixtures

- **Location:** `evaluation/manifest.json` and `evaluation/images/*.jpg` (24 programmatic OpenCV images across 6 invented templates: 3 development, 3 evaluation).
- **License:** MIT (original project artwork, fictional merchant names, synthetic prices, zero PII).
- **Use:** Deterministic regression checks in tests and CI only. **Never reported as real-world accuracy.**

### Owner-captured receipts (pending)

- **Location:** Kept outside Git unless explicitly redacted and approved for commit.
- **Protocol:** See [receipt-protocol.md](receipt-protocol.md) for capture diversity and on-device redaction rules before files leave the phone.
