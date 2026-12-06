# Blind Mobile Receipt Capture & Redaction Protocol

Use this protocol to collect, redact, label, and freeze an untouched **blind evaluation set (`blind_test`)** of real phone receipt photos—keeping privacy protected and ensuring no tuning leaks into the evaluation split.

## 1. Capture Rules

- **Distinct store visits:** Photograph physical paper receipts across varied store layouts (groceries, cafes, pharmacies, fuel, hardware) with no two photos from the same transaction, ideally grouped by `storeGroup` so future train/dev splits stay merchant-disjoint.
- **Real lighting & framing diversity:** Include angled tabletop shots, subtle thermal fade, mild creases, and long receipts alongside flat scans.
- **Include merchant & date fields:** Unlike `CORD v2` (`0/100` merchant/date labels), record real store names and printed ISO dates (`YYYY-MM-DD`) so end-to-end extraction on those fields is measured honestly.

## 2. Privacy & EXIF Sanitization

Before storing images in `.local/owner-receipts/` (git-ignored):

1. **Mask sensitive fields visually:** Paint opaque dark bars directly onto the image over card last-4/PAN digits, loyalty IDs, QR/barcodes tied to personal accounts, staff names, emails, phone numbers, and personal home addresses. Leave store merchant name, receipt date, item lines, tax, discount, and printed total readable.
2. **Strip EXIF & GPS tags:** Re-save clean PNG/JPEG/WebP files with metadata stripped (`freeze_blind.py` rejects any image that still carries EXIF tags).
3. **Never commit personal photos:** Keep `.local/owner-receipts/` and `.local/datasets/blind-v1/` local and git-ignored.

## 3. Ground-Truth Label Format

Create one matching `<id>.json` file beside each `<id>.png|.jpg|.webp` image, transcribed **independently by a human reviewer** reading only the raw image (never copied from Receipt Desk OCR output):

```json
{
  "id": "blind-001",
  "storeGroup": "store-01",
  "condition": "angled_desk_warm_light",
  "locale": "en-US",
  "labelProvenance": "independent_human",
  "expectedText": "FRESH MARKET 2026-11-15 MILK 4.29 TAX 0.34 TOTAL 4.63",
  "fields": {
    "merchant": "Fresh Market",
    "date": "2026-11-15",
    "tax": 34,
    "discount": null,
    "total": 463,
    "items": [
      { "name": "MILK", "amount": 429 }
    ]
  }
}
```

- Numeric values (`tax`, `discount`, `total`, `amount`) must be integer **minor units** matching `locale` (`463` = `$4.63` in `en-US`; `88000` = `Rp 88.000` in `id-ID`).
- `labelProvenance` is required and is never assumed: use `"independent_human"` for labels a second person
  transcribed from the raw image. `freeze_blind.py` refuses a label without it, and refuses `"author_draft"` unless you
  pass `--allow-author-draft`. Drafts that are allowed stay tagged in the manifest and are counted separately in
  `provenanceCounts`; they are never part of the independent count.
- `id` (or the file name when omitted) may use letters, digits, `-` and `_` only, up to 64 characters, and must be
  unique within the set (case-insensitively). It names the frozen image, so it can never point outside the folder.
- Exactly one image may sit beside each label; two images with the same name stem are refused.

## 4. Freeze & Evaluate Once

```powershell
# 1. Verify no EXIF, no CORD/duplicate overlap, and freeze manifest + .sha256 sidecar:
.\.venv\Scripts\python.exe -m evaluation.freeze_blind --input-dir .local/owner-receipts --out-dir .local/datasets/blind-v1

# 2. Verify checksum integrity before running benchmarks:
.\.venv\Scripts\python.exe -m evaluation.freeze_blind --verify-only .local/datasets/blind-v1/manifest.json

# 3. Evaluate OCR + extractors strictly once without tuning on blind_test. Each command verifies the freeze first,
#    writes to its own blind report so the published CORD reports are never replaced, and the two share one OCR
#    result folder (.local/blind_ocr_cache), so they work together exactly as printed. The extractor command names
#    all four OCR runs the first command produces:
.\.venv\Scripts\python.exe -m evaluation.ocr_benchmark --manifest .local/datasets/blind-v1/manifest.json --split blind_test --engines doctr-fast doctr --modes raw corrected
.\.venv\Scripts\python.exe -m evaluation.extractor_benchmark --manifest .local/datasets/blind-v1/manifest.json --split blind_test --extractors deterministic --ocr-specs doctr-fast_raw doctr-fast_corrected doctr_raw doctr_corrected
```

What the commands check:

- **Freeze** needs the prepared CORD manifest (`--cord-manifest`, default `.local/datasets/cord-v2/manifest.json`; make
  it with `python -m evaluation.prepare_cord`). Without a usable register the freeze stops, because "disjoint from CORD"
  could not be checked. Every register entry needs a lowercase 64-digit `sha256` and a 16-digit `dhash`; placeholders
  such as `unknown` are refused. The register's SHA-256 and fingerprint count are recorded in the manifest (`disjointFrom`).
  Everything is validated before anything is written. The set is then written to a staging folder beside the output
  and moved into place with one rename, so a refused or interrupted freeze publishes nothing, leaves an earlier valid
  set untouched, and can simply be run again. An output folder that already holds other files is refused.
- **Verify** (`--verify-only`) requires the `.sha256` sidecar, re-hashes the manifest, re-checks the provenance tally,
  and re-hashes every image against its stored SHA-256. A changed, missing or out-of-folder image fails it.
- **Scoring** a `blind_test` split with either `ocr_benchmark` or `extractor_benchmark` runs the same verification
  first and exits with status 1 before scoring if it fails. The whole frozen set is scored: `--limit` is refused.
  Results go to `evaluation/ocr_blind_comparison.json` and `evaluation/extractor_blind_comparison.json` (rows in
  `.local/extractor_blind_rows.json`) and record `labelProvenance` and `disjointFrom`.
- **OCR results are tied to the receipts that produced them.** `ocr_benchmark` saves `<engine>_<mode>.json` in
  `.local/blind_ocr_cache` (or `--cache-dir`). Each file records the frozen manifest's SHA-256, the split, the OCR
  mode and every receipt's image SHA-256. `extractor_benchmark` reads the same folder (or `--cache-dir`) and, before
  scoring anything, refuses a cache that is missing, unreadable or a bare list, was made for another frozen set,
  split or mode, lacks a frozen receipt, holds an extra or repeated one, or was computed from different pixels.
  Reusing a receipt id in a second freeze therefore never inherits the first freeze's OCR time. Run
  `ocr_benchmark` again for the new manifest, then retry.
- **`--merge`** only extends a report that was scored from the same manifest and split (for a blind split, over the
  same number of receipts). The extractor summary records the SHA-256 of its rows file, and a merge refuses a summary
  and rows that no longer match. Anything else needs a run without `--merge`.
- **Output files are chosen together.** They must be distinct. A blind run refuses any option (`--output`,
  `--rows-output`) that names a published CORD file (`ocr_comparison.json`, `extractor_comparison.json`,
  `.local/extractor_rows.json`), the frozen folder, or the OCR cache folder. The extractor publishes its rows and
  summary as one pair: if replacing either fails, the earlier files are restored byte for byte, the run exits with
  status 1 and a retry starts clean.
- **CORD splits** share these paths. A CORD run now also refuses a missing OCR cache (it used to print a warning and
  publish an empty report) and refuses to merge into a report from another manifest. A bare-list CORD cache from an
  earlier run is still read.

If an error or bug is discovered after running `blind_test`, fix code only and label any subsequent run clearly as post-inspection—never re-label or silently filter the frozen `.sha256` manifest.
