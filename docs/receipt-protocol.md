# Owner Receipt Capture and Redaction Protocol

Use this protocol to collect 20–30 real receipts for real-world testing without exposing personal or payment data.

## 1. Capture diversity checklist (20–30 photos)

Collect receipts across varied stores (grocery, cafe, pharmacy, hardware, fuel) and include at least 4–5 captures in each condition:

1. **Flat, well-lit:** Top-down in even daylight or soft indoor light, full receipt edges visible with a contrasting tabletop border.
2. **Angled perspective:** Tilted 15–35 degrees relative to the camera so the receipt forms a clear trapezoid.
3. **Crumpled or folded:** Creased thermal paper flattened lightly by hand without tearing text.
4. **Shadowed or mixed lighting:** Cast phone/hand shadow or warm indoor tungsten lighting across part of the receipt.
5. **Faded or low-contrast thermal ink:** Older or faint register prints where decimal dots or characters begin to fade.

Save originals at standard phone JPEG or PNG resolution (keep file size under 8 MB and longest side under 5,000 px).

## 2. Mandatory redaction on your phone before transfer

Receipts commonly print names, loyalty IDs, street addresses, phone numbers, and partial card numbers. **Redact before copying photos off your phone:**

1. Open each photo in your phone's built-in photo editor.
2. Draw opaque solid black rectangles (never blur, mosaic, or semi-transparent marker, which can sometimes be reversed) over:
   - Cardholder name, loyalty member name, or signature;
   - Last 4 card digits, authorization codes, IBANs, or barcodes/QR codes tied to an account;
   - Home/delivery address, personal phone number, or email address;
   - Cashier personal name if printed in full.
3. Strip location/device EXIF metadata before transfer (for example, share/export with location metadata disabled, or run an EXIF stripper locally before placing files into `.local/owner-receipts/`).
4. Keep the merchant name, date, line items, tax, discount, and total unredacted so ground truth can be scored.

## 3. Ground-truth JSON format

Store redacted images and labels outside Git in `.local/owner-receipts/` (for example `receipt-001.jpg` and `receipt-001.json`). Each label file uses exact minor units (`total`, `tax`, `discount`, item `amount` as integers — cents for USD/EUR/MYR, whole Rupiah for IDR):

```json
{
  "id": "owner-001",
  "storeGroup": "grocery-chain-a",
  "condition": "angled",
  "locale": "en-US",
  "currency": "USD",
  "fields": {
    "merchant": "Corner Grocer",
    "date": "2026-11-28",
    "tax": 64,
    "discount": null,
    "total": 864,
    "items": [
      { "name": "Apples", "amount": 325 },
      { "name": "Oat Milk", "amount": 475 }
    ]
  }
}
```

- Assign `storeGroup` consistently across captures from the same merchant/chain so splits never place the same store template in both development and test sets.
- Check that `sum(item.amount) + (tax or 0) - (discount or 0) == total` matches the printed receipt; if the store itself printed a rounding difference, note it in `"notes"` rather than altering the printed total.
- Keep `.local/owner-receipts/` out of Git unless every image is re-verified as redacted and explicitly approved for inclusion.
