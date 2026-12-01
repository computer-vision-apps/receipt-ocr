"""Generate only fictional receipts. Template splits are declared before rendering."""

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
TEMPLATES = (
    ("grocer", "development", "en-US", "Birch Market", ("Apples", "Oat Milk"), 0, 0.77),
    ("cafe", "development", "en-US", "Copper Cafe", ("Espresso", "Toast"), 2, 0.67),
    ("kiosk", "development", "de-DE", "Linden Kiosk", ("Brot", "Saft"), 0, 0.86),
    ("hardware", "evaluation", "en-US", "Harbor Tools", ("Bolts", "Gloves"), 1, 0.75),
    ("bookshop", "evaluation", "en-US", "Page Corner", ("Notebook", "Pencil"), 3, 0.70),
    ("bakery", "evaluation", "de-DE", "Morgen Backerei", ("Kuchen", "Kaffee"), 2, 0.76),
)
CONDITIONS = (
    ("clean", "perspective", "shadow", "blur"),
    ("small-type", "perspective", "crumple", "shadow"),
    ("clean", "perspective", "blur", "crumple"),
)


def format_amount(value, locale):
    absolute = abs(value)
    separator = "," if locale == "de-DE" else "."
    return f"{'-' if value < 0 else ''}{absolute // 100}{separator}{absolute % 100:02}"


def truth(template, index, variant):
    _, _, locale, merchant, names, _, _ = template
    first, second, tax = 325 + 113 * variant + 31 * index, 475 + 62 * index + 11 * variant, 64 + 9 * variant
    discount = 50 + 13 * index if variant == 2 else None
    total = first + second + tax - (discount or 0)
    day = 10 + variant
    date = f"2026-06-{day}"
    date_text = f"{day}.06.2026" if locale == "de-DE" else f"06/{day}/2026"
    if index % 3 == 1:
        date_text = date
    fields = dict(merchant=merchant, date=date, tax=tax, discount=discount, total=total,
                  items=[dict(name=names[0], amount=first), dict(name=names[1], amount=second)])
    tax_label = "MwSt" if locale == "de-DE" else ("Sales Tax" if index % 2 else "Tax")
    total_label = "Summe" if locale == "de-DE" else ("Amount Due" if index % 2 else "Total")
    lines = [(merchant, None), (date_text, None), (names[0], first), (names[1], second)]
    if discount is not None:
        lines.append(("Rabatt" if locale == "de-DE" else "Discount", -discount))
    lines += [(tax_label, tax), (total_label, total)]
    return fields, [(label, format_amount(value, locale) if value is not None else None) for label, value in lines]


def render(template, index, lines, condition, rng):
    _, _, _, _, _, font, scale = template
    width, height = 410 + 18 * index, 410 + 12 * (index % 3)
    paper = np.full((height, width, 3), (241, 246, 249), np.uint8)
    scale *= 0.68 if condition == "small-type" else 1
    step = 49 if index % 2 else 50
    for i, (label, amount) in enumerate(lines):
        y = 60 + i * step
        thickness = 2 if condition == "small-type" else (3 if i == 0 else 2)
        size = scale * (1.25 if i == 0 else 1)
        left = 28 if i or index % 2 else (width - cv2.getTextSize(label, font, size, thickness)[0][0]) // 2
        cv2.putText(paper, label, (left, y), font, size, (22, 28, 30), thickness, cv2.LINE_AA)
        if amount:
            right = width - 29 - cv2.getTextSize(amount, font, size, thickness)[0][0]
            cv2.putText(paper, amount, (right, y), font, size, (22, 28, 30), thickness, cv2.LINE_AA)
    if condition == "crumple":
        yy, xx = np.indices((height, width), dtype=np.float32)
        paper = cv2.remap(paper, xx + 4 * np.sin(yy / 27), yy + 4 * np.sin(xx / 27), cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REPLICATE)
        paper = (paper * (0.87 + 0.13 * np.cos((xx + yy) / 24) ** 2)[..., None]).astype(np.uint8)
    if condition == "shadow":
        xx = np.arange(width) / width
        paper = (paper * (0.48 + 0.52 * np.clip((xx - 0.18) * 1.8, 0, 1))[None, :, None]).astype(np.uint8)
    if condition not in {"clean", "small-type"}:
        src = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
        jitter = rng.integers(-9, 10, (4, 2))
        offset = np.array([[47, 40], [8, 17], [49, 80], [13, 25]], dtype=np.float32)
        dst = src + offset + jitter.astype(np.float32)
        transform = cv2.getPerspectiveTransform(src, dst)
        paper = cv2.warpPerspective(paper, transform, (width + 80, height + 105), borderValue=(60, 72, 80))
    if condition == "blur":
        paper = cv2.GaussianBlur(paper, (9, 9), 2.7)
    return paper


def main():
    images = ROOT / "images"
    images.mkdir(exist_ok=True)
    entries = []
    for index, template in enumerate(TEMPLATES):
        name, split, locale, *_ = template
        for variant, condition in enumerate(CONDITIONS[index % len(CONDITIONS)]):
            seed = 5000 + 100 * index + variant
            fixture_id = f"{name}-{variant + 1:02}"
            fields, lines = truth(template, index, variant)
            image = render(template, index, lines, condition, np.random.default_rng(seed))
            encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 91])[1].tobytes()
            path = f"images/{fixture_id}.jpg"
            (ROOT / path).write_bytes(encoded)
            expected = "\n".join(" ".join(filter(None, line)) for line in lines)
            entries.append(dict(id=fixture_id, template=name, split=split, condition=condition, locale=locale,
                                currency="EUR" if locale == "de-DE" else "USD", seed=seed, path=path,
                                sha256=hashlib.sha256(encoded).hexdigest(), expectedText=expected, fields=fields))
    manifest = dict(version=1, source="Original programmatic artwork with invented merchant names and prices",
                    rights="No third-party receipt content, PII or capture. No training was performed.",
                    annotations="OCR text and exact minor units computed independently of recognition",
                    splitPolicy="Disjoint templates. Only development may inform settings.",
                    provenance="OpenCV Hershey stroke fonts and NumPy seeded geometry. Keep synthetic assets.",
                    risks="Generated artifacts underrepresent real thermal fading, print layouts and capture devices.",
                    fixtures=entries)
    (ROOT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(entries)} licensed-for-local-use synthetic receipts across {len(TEMPLATES)} templates.")


if __name__ == "__main__":
    main()
