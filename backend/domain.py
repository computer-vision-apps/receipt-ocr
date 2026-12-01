"""Deterministic extraction and auditable exact-money reconciliation."""

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any

LOCALES = {"en-US": "USD", "de-DE": "EUR"}
MONEY_LIMIT = 99_999_999
MAX_ITEMS = 60
MONEY = {
    locale: re.compile(rf"(?P<negative>-)?\s*(?:[$€]\s*)?(?P<whole>(?:[0-9]{{1,3}}"
                       rf"(?:{group}[0-9]{{3}})+|[0-9]{{1,6}})){decimal}(?P<frac>[0-9]{{2}})(?:\s*(?:USD|EUR|[$€]))?",
                       re.IGNORECASE)
    for locale, decimal, group in (("en-US", r"\.", ","), ("de-DE", ",", r"\."))
}
PAN = re.compile(r"(?<![0-9])(?:[0-9][\s.\-–]*){11,}[0-9](?![0-9])")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[ .-])?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?![\w.])")
CARD_LABEL = re.compile(r"\b(?:card(?: number)?|visa|mastercard|amex|account|iban|pan)\b", re.I)
LABELS = {
    "total": {"grand total", "amount due", "balance due", "total", "summe", "gesamt", "endbetrag"},
    "tax": {"tax", "sales tax", "vat", "mwst", "ust", "steuer", "umsatzsteuer"},
    "discount": {"discount", "discounts", "coupon", "rabatt"},
}
SKIP = re.compile(r"\b(?:sub\s?total|zwischensumme|cash|change|card|tender|payment|rounding|"
                  r"visa|mastercard|amex|datum|date|telephone|phone|tel|invoice|receipt|beleg)\b", re.I)
DATE = re.compile(r"(?<![0-9])(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[/.][0-9]{1,2}[/.][0-9]{4})(?![0-9])")


def money(text, locale):
    match = MONEY[locale].fullmatch(text.strip().replace("−", "-"))
    if match is None:
        raise ValueError("invalid_money")
    whole = re.sub(r"[.,]", "", match["whole"])
    result = int(whole) * 100 + int(match["frac"])
    if result > MONEY_LIMIT:
        raise ValueError("invalid_money")
    return -result if match["negative"] else result


def mask(text):
    clean = "".join(char for char in text if char.isprintable()).strip()
    return PHONE.sub("[redacted]", EMAIL.sub("[redacted]", PAN.sub("[redacted]", clean)))


def token_lines(tokens):
    grouped = defaultdict(list)
    for token in tokens:
        grouped[(token["page"], *token["line"])].append(token)
    return list(grouped.values())


def redact_tokens(tokens):
    result = []
    for line in token_lines(tokens):
        spans, offset = [], 0
        for token in line:
            end = offset + len(token["text"])
            spans.append((offset, end))
            offset = end + 1
        text = " ".join(token["text"] for token in line)
        hits = [match.span() for rule in (PAN, EMAIL, PHONE) for match in rule.finditer(text)]
        card = CARD_LABEL.search(text)
        if card and re.search(r"\d", text[card.end():]):
            hits.append((card.end(), len(text)))
        for token, (start, end) in zip(line, spans, strict=True):
            redacted = any(start < right and end > left for left, right in hits)
            result.append({**token, "text": "[redacted]" if redacted else mask(token["text"])})
    return result


def evidence(tokens):
    if not tokens:
        return None
    return {"text": " ".join(token["text"] for token in tokens),
            "tokenIds": [token["id"] for token in tokens],
            "confidence": round(sum(token["confidence"] for token in tokens) / len(tokens), 1)}


def parse_date(text, locale):
    for match in DATE.finditer(text):
        value = match[0]
        fmt = "%Y-%m-%d" if "-" in value else ("%d.%m.%Y" if locale == "de-DE" else "%m/%d/%Y")
        try:
            return date.fromisoformat(value).isoformat() if fmt == "%Y-%m-%d" else (
                datetime.strptime(value, fmt).date().isoformat())
        except ValueError:
            continue
    return None


def amount_line(line, locale):
    for count in range(min(3, len(line) - 1), 0, -1):
        suffix = line[-count:]
        try:
            value = money(" ".join(token["text"] for token in suffix), locale)
        except ValueError:
            continue
        label = " ".join(token["text"] for token in line[:-count]).rstrip(" :.").strip()
        if label:
            return label, value, suffix
    return None


def classify(label):
    normalized = re.sub(r"\s+\d{1,2}(?:[.,]\d+)?\s*%$", "", label.casefold()).strip(" :.")
    return next((key for key, choices in LABELS.items() if normalized in choices), None)


def difference(values):
    if values["total"] is None or not values["items"]:
        return None
    computed = sum(item["amount"] for item in values["items"]) + (values["tax"] or 0) - (values["discount"] or 0)
    return values["total"] - computed


def proposal(tokens, locale):
    items: list[dict[str, Any]] = []
    item_sources: list[dict[str, Any]] = []
    values: dict[str, Any] = dict(merchant=None, date=None, tax=None, discount=None, total=None, items=items)
    sources: dict[str, Any] = dict(merchant=None, date=None, tax=None, discount=None, total=None, items=item_sources)
    alternatives = defaultdict(set)
    for line in token_lines(tokens):
        text = " ".join(token["text"] for token in line)
        day = parse_date(text, locale)
        if day:
            if values["date"] is None:
                values["date"], sources["date"] = day, evidence(line)
            continue
        found = amount_line(line, locale)
        if found:
            label, value, suffix = found
            key = classify(label)
            if key:
                value = abs(value) if key == "discount" else value
                alternatives[key].add(value)
                values[key], sources[key] = value, evidence(suffix)
            elif not SKIP.search(label) and "[redacted]" not in label and len(items) < MAX_ITEMS:
                items.append({"name": label[:100], "amount": value})
                item_sources.append({"name": evidence(line[:-len(suffix)]), "amount": evidence(suffix)})
        elif (
            values["merchant"] is None
            and not SKIP.search(text)
            and "[redacted]" not in text
            and sum(char.isalpha() for char in text) >= 2
        ):
            values["merchant"], sources["merchant"] = text[:100], evidence(line)
    delta = difference(values)
    warnings = [f"missing_{key}" for key in ("merchant", "date", "total") if values[key] is None]
    if not values["items"]:
        warnings.append("missing_items")
    warnings.extend(f"ambiguous_{key}" for key, amounts in alternatives.items() if len(amounts) > 1)
    if delta:
        warnings.append("total_discrepancy")
    return {"values": values, "sources": sources, "warnings": warnings, "differenceMinor": delta}


def normalize_review(review, locale):
    if not review.confirmed:
        raise ValueError("confirmation_required")
    values = {
        "merchant": mask(review.merchant),
        "date": review.date.isoformat() if review.date else None,
        "tax": money(review.tax, locale) if review.tax else None,
        "discount": money(review.discount, locale) if review.discount else None,
        "total": money(review.total, locale),
        "items": [{"name": mask(item.name), "amount": money(item.amount, locale)} for item in review.items],
    }
    if not values["merchant"] or any(not item["name"] for item in values["items"]):
        raise ValueError("missing_text")
    if values["discount"] is not None and values["discount"] < 0:
        raise ValueError("negative_discount")
    delta = difference(values)
    if delta and not review.acceptDiscrepancy:
        raise ValueError("discrepancy_confirmation_required")
    return values, delta
