# Real Receipt Failure Gallery

All five samples come verbatim from the frozen `naver-clova-ix/cord-v2` test split (CC BY 4.0, publisher PII redactions preserved). Each case illustrates a distinct failure mode caught by Receipt Desk's discrepancy, missing-field, or ungrounded-value safeguards.

| Case | Image | Condition | OCR CER | Deterministic Total | Donut Total | Ollama `gemma4` Total | Safeguard Triggered |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Curved shadow + spaced digits | [cord-test-044.png](./cord-test-044.png) | Dark patterned backdrop, diagonal shadow, `30. 000` kerning | 41.1% | `None` | `30000` | `None` | High OCR error split the printed amount; OCR-backed extractors raised `missing_total` while Donut read `30,000` visually. |
| Fold crease + thousands trap | [cord-test-045.png](./cord-test-045.png) | Vertical fold across `88. 000` | 6.0% | `88` | `88000` | `88` | Fold gap split `88. 000`, causing both OCR extractors to read `88` (`1000x` under-read) and trigger `total_discrepancy` against the `88,000` items; Donut raised `unsupported_fields`. |
| Thermal glare + dot prefix | [cord-test-068.png](./cord-test-068.png) | Specular highlight in hand + `.20,000` leading dots | 32.1% | `50000` | `20000` | `50000` | OCR extractors skipped `.20,000` on `TOTAL` and picked `CASH 50,000`, raising `total_discrepancy` (`30,000 IDR` diff) against the `20,000` item. |
| Watermark + subtotal vs grand total | [cord-test-013.png](./cord-test-013.png) | Pre-tax `TOTAL 46,636` above `GRAND TOTAL 51,300` + red logo stamp | 15.6% | `46630` | `51300` | `51300` | Deterministic picked watermark-corrupted `46,630` (`itemF1 = 0.0`); Donut and `gemma4` recovered `51,300` and flagged `unsupported_fields`. |
| Clipped `Total` label | [cord-test-065.png](./cord-test-065.png) | Left-margin redaction blur turned `Total` into `.otal` (`13.000` misread by OCR) | 11.1% | `None` | `None` | `13888` | Deterministic and Donut refused to guess an unreadable total (`missing_total`), while `gemma4` carried the OCR misread `13888` and raised `total_discrepancy`. |
