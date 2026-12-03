# How Receipt Desk Works: Techniques, Math & Exercises

This guide explains the computer vision, OCR evaluation, and fixed-point parsing ideas inside Receipt Desk using worked numeric examples verified directly against the codebase, followed by hands-on coding exercises in [`exercises/`](../exercises/).

## 1. Perspective Rectification (Homography)

Receipts photographed on a desk are rarely axis-aligned rectangles. Given 4 ordered paper corners $(x_i, y_i)$ in the original image and a target rectangle of width $W$ and height $H$:

1. Target side lengths come from the widest top/bottom edges and tallest left/right edges:
   - Suppose a `1000 x 1500` photo has corners `(120, 80)`, `(880, 110)`, `(920, 1410)`, `(80, 1380)`.
   - Top edge length = $\sqrt{(880-120)^2 + (110-80)^2} = \sqrt{760^2 + 30^2} = 760.59\text{ px}$; bottom edge = $\sqrt{(920-80)^2 + (1410-1380)^2} = 840.54\text{ px}$ -> rectified width **$W = 841\text{ px}$**.
   - Left edge = $1300.62\text{ px}$; right edge = $1300.62\text{ px}$ -> rectified height **$H = 1301\text{ px}$**.
   - Original quadrilateral area (`cv2.contourArea`) = **`1,040,000 px²`** (`69.3%` of the `1,500,000 px²` frame), safely passing the `12%` minimum area guard in [`backend/geometry.py`](../backend/geometry.py).
2. OpenCV `cv2.getPerspectiveTransform` solves the 8-DOF planar homography $H$ mapping corners to $(0, 0), (W-1, 0), (W-1, H-1), (0, H-1)$ and `cv2.warpPerspective` resamples pixels onto the upright grid, recording the `3x3` `originalToOcr` matrix so overlay boxes and manual corner edits map back cleanly (`invert_point` in [`evaluation/ocr_benchmark.py`](../evaluation/ocr_benchmark.py)).

**Why automatic corners sometimes fail on CORD photos:** Thermal receipts often have blurred edges, curled bottoms, or dark wood textures that fragment Canny contours. On CORD `test` (`37/100` receipts with annotated corner polygons), auto-detection captures `16/37` (`43.24%` recall, `0.903` mean IoU when triggered) and falls back safely to the unwarped frame on ambiguous contours rather than cropping off prices.

## 2. Character Error Rate (CER), Word Error Rate (WER) & Scoping

OCR text quality is measured with Levenshtein edit distance normalized by reference length:

$$\text{CER} = \frac{S_c + I_c + D_c}{N_{\text{chars}}}, \qquad \text{WER} = \frac{S_w + I_w + D_w}{N_{\text{words}}}$$

**Worked example from the creased receipt failure (`samples/cord-crease-04.png`):**
- Ground truth: `"TOTAL 88.000"` (`12` characters including space, `2` words).
- OCR read: `"TOTAL 88.00"` (`11` characters, `2` words) because the vertical fold bisects the last `0`.
- **CER** = $1 / 12 = \mathbf{8.33\%}$ (one character deletion `'0'`).
- **WER** = $1 / 2 = \mathbf{50.0\%}$ (one word mismatch `'88.00'` vs. `'88.000'`).

Notice how one tiny character error can cause a huge financial error if downstream parsing relies purely on punctuation rules!

**Oracle region scoping vs. full-page CER:** Because CORD v2 annotates line/menu/total boxes (`valid_line`) and intentionally omits store header/payment blocks (`store_info`, `payment_info`), Receipt Desk reports **both** metrics on CORD `test`:
- **Region-scoped (`valid_line + 12 px`):** `docTR fast_tiny` corrected = `5.92%` CER / `17.47%` WER.
- **Unfiltered full page:** `docTR fast_tiny` corrected = `20.00%` CER / `41.78%` WER (vs. `12.93%` / `26.06%` for `db_resnet50`), because `fast_tiny` detects more unannotated store-logo/payment words outside `valid_line` boxes.

## 3. Fixed-Point Minor Units & Locale Parsing

Financial fields must **never** be stored as IEEE-754 binary floats:

- **Float representation trap:** In Python 3.13, `$19.99 * 100` evaluates to `1998.9999999999998`, so `int(19.99 * 100)` silently truncates to **`1998`** (losing 1 cent). Integer string parsing in [`backend/domain.py`](../backend/domain.py) avoids floats completely.
- **Locale separator rules (`money()`):**
  - `de-DE` (`EUR`): comma is decimal, dot is thousands -> `"8,64"` becomes `864` minor units (`€8.64`), and `"1.234,50"` becomes `123450`.
  - `id-ID` (`IDR`, zero-decimal display in CORD): dot groups thousands unless a trailing two-digit `.dd` suffix looks like a decimal -> `"88.000"` parses as **`88000`** IDR, whereas `"88.00"` (read when the crease splits off the third zero!) parses as **`88`** IDR.
- **Arithmetic invariant check (`difference()`):** On `cord-crease-04.png`, the four menu lines sum to `25000 + 28000 + 28000 + 7000 = 88000`. Comparing against extracted printed total `88` gives:
  $$\text{differenceMinor} = 88 - 88000 = \mathbf{-87{,}912\text{ IDR}}$$
  Surfacing this arithmetic gap in the review pane prevents silent export corruption until the human verifies `88000`.

## 4. Bag-of-Items F1 & Post-Inspection Discipline

Line-item extraction evaluates predicted `(name, amount)` pairs without assuming identical ordering (`item_f1` in [`evaluation/ocr_benchmark.py`](../evaluation/ocr_benchmark.py)):
- Suppose a receipt has `4` true items (`TP + FN = 4`) and a parser extracts `3` exact pairs (`TP = 3`, `FP = 0`):
  - **Precision** = $3 / 3 = 1.00$, **Recall** = $3 / 4 = 0.75$, **F1** = $\frac{2 \times 1.00 \times 0.75}{1.00 + 0.75} = \mathbf{0.8571}$.

**Important evaluation caveats in this repository:**
1. **Post-inspection CORD tuning:** Geometry heuristics (`9eb0afb`) and IDR normalizers were refined after inspecting CORD validation samples and test example `cord-test-074`, so CORD `test` scores (`n=100`) are **post-inspection** results rather than an untouched blind holdout.
2. **Program-derived CORD label artifacts:** `parse_cord_idr` in [`evaluation/prepare_cord.py`](../evaluation/prepare_cord.py) produced two `100x` ground-truth artifacts on `cord-test-047` (`"63,000.00"` -> `6300000`) and `cord-test-067` (`"9.500,00"` -> `950000`), kept unmodified in the frozen test split for reproducibility.
3. **Why JPEG recompression altered `cord-crease-04`:** Re-encoding `cord-test-045.png` as lossy JPEG shifted sub-pixel crease contrast enough for `docTR` to read `88000`/`88100` instead of reproducing the real crease error `88`, so [`samples/cord-crease-04.png`](../samples/cord-crease-04.png) stays lossless PNG.

## 5. Hands-On Exercises (`exercises/`)

All four exercises are runnable stubs excluded from the default `pytest` run (`pyproject.toml` sets `-m "not exercise"`). Run them explicitly with:

```powershell
.\.venv\Scripts\python.exe -m pytest -m exercise
```

| Exercise File | Skill Practiced | What to Implement |
| --- | --- | --- |
| [`exercises/geometry_homography.py`](../exercises/geometry_homography.py) | Linear algebra & OpenCV warps | Order arbitrary 4-corner quads (`tl, tr, br, bl`) and compute aspect-preserving warp target sizes |
| [`exercises/money_parsing.py`](../exercises/money_parsing.py) | Fixed-point parsing | Parse multi-locale strings cleanly into minor units without float arithmetic |
| [`exercises/provenance_grounding.py`](../exercises/provenance_grounding.py) | Grounded AI verification | Match extracted field strings/amounts back to OCR word tokens and flag unsupported predictions |
| [`exercises/debug_cord_failure.py`](../exercises/debug_cord_failure.py) | Failure analysis | Diagnose why `cord-test-045` / `cord-crease-04` drops trailing zeros and trigger the discrepancy alert |
