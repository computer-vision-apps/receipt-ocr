"""Deterministic extraction and auditable exact-money reconciliation."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True)
class LocaleSpec:
    currency: str
    decimals: int
    decimal_sep: str
    group_sep: str
    symbol: str


LOCALE_SPECS: dict[str, LocaleSpec] = {
    "en-US": LocaleSpec(currency="USD", decimals=2, decimal_sep=".", group_sep=",", symbol="$"),
    "de-DE": LocaleSpec(currency="EUR", decimals=2, decimal_sep=",", group_sep=".", symbol="€"),
    "id-ID": LocaleSpec(currency="IDR", decimals=0, decimal_sep=",", group_sep=".", symbol="Rp"),
    "ms-MY": LocaleSpec(currency="MYR", decimals=2, decimal_sep=".", group_sep=",", symbol="RM"),
}

LOCALES = {locale: spec.currency for locale, spec in LOCALE_SPECS.items()}
CURRENCY_DECIMALS = {spec.currency: spec.decimals for spec in LOCALE_SPECS.values()}
MONEY_LIMIT = 99_999_999
MAX_ITEMS = 60

_TWO_DECIMAL_PATTERNS = {
    locale: re.compile(
        rf"(?P<negative>-)?\s*(?:(?:{prefix})\s*)?(?P<whole>(?:[0-9]{{1,3}}(?:{group}[0-9]{{3}})+|[0-9]{{1,6}}))"
        rf"{decimal}(?P<frac>[0-9]{{2}})(?:\s*(?:{suffix}))?",
        re.IGNORECASE,
    )
    for locale, decimal, group, prefix, suffix in (
        ("en-US", r"\.", ",", r"[$]|USD", r"USD|[$]"),
        ("de-DE", ",", r"\.", r"[€]|EUR", r"EUR|[€]"),
        ("ms-MY", r"\.", ",", r"RM\.?|MYR", r"MYR|RM"),
    )
}

_IDR_CURRENCY = r"(?:Rp\.?|IDR)"
_IDR_PATTERN = re.compile(
    rf"^(?P<negative>-)?\s*(?:{_IDR_CURRENCY}\s*)?"
    rf"(?P<body>(?:[0-9]{{1,3}}(?P<sep>[., ])[0-9]{{3}}(?:(?P=sep)[0-9]{{3}})*|[0-9]{{1,8}}))"
    rf"(?P<zero_frac>[.,]00)?(?:\s*{_IDR_CURRENCY})?$",
    re.IGNORECASE,
)

PAN = re.compile(r"(?<![0-9])(?:[0-9][\s.\-–]*){11,}[0-9](?![0-9])")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[ .-])?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?![\w.])")
CARD_LABEL = re.compile(r"\b(?:card(?: number)?|visa|mastercard|amex|account|iban|pan)\b", re.I)

LABELS = {
    "total": {
        "grand total",
        "grandtotal",
        "amount due",
        "balance due",
        "total",
        "total bayar",
        "total sales",
        "total due",
        "total harga",
        "net total",
        "nett total",
        "jumlah",
        "summe",
        "gesamt",
        "endbetrag",
    },
    "tax": {
        "tax",
        "sales tax",
        "tax amt",
        "vat",
        "gst",
        "sst",
        "ppn",
        "pb1",
        "pb 1",
        "pajak",
        "pajak resto",
        "pajak restoran",
        "service tax",
        "mwst",
        "ust",
        "steuer",
        "umsatzsteuer",
    },
    "discount": {"discount", "discounts", "disc", "diskon", "potongan", "voucher", "promo", "coupon", "rabatt"},
}

SKIP = re.compile(
    r"\b(?:sub\s?-?\s?total|zwischensumme|net1?\s*amt|cash|tunai|pay\s*cash|change(?:\s*due)?|changed|"
    r"kembali(?:an)?|card|tender|payment|rounding|pembulatan|service(?:\s*charge)?|svc\s*chg|srv\s*ch|"
    r"visa|mastercard|amex|debit|kredit|credit|e-?money|gopay|ovo|dana|"
    r"datum|date|telephone|phone|tel|invoice|receipt|beleg|items\s*:\s*\d+|total\s*(?:qty|item|items))\b",
    re.I,
)
DATE = re.compile(r"(?<![0-9])(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[/.][0-9]{1,2}[/.][0-9]{4})(?![0-9])")
SPACED_MONEY_SEPARATOR = re.compile(r"(?<=[0-9])[ \t]*([.,])[ \t]*(?=[0-9])")


def _parse_idr(cleaned: str) -> int:
    # Accept consistent thousands grouping (e.g. 45,000 or 45.000 or 7 700) and optional zero decimals (.00 / ,00).
    match = _IDR_PATTERN.fullmatch(cleaned)
    if match is None:
        raise ValueError("invalid_money")
    body = match["body"]
    sep = match["sep"]
    zero_frac = match["zero_frac"]
    # Reject ambiguous zero-decimal suffix with identical separator on single group (e.g., "45.00" is ok? No,
    # if body has separator "." and zero_frac has ".00", e.g. "45.000.00", reject inconsistent double dots).
    if sep and zero_frac and zero_frac[0] == sep:
        raise ValueError("invalid_money")
    digits = re.sub(r"[., ]", "", body)
    # Reject leading zero multi-digit numbers such as "00" or "0123" unless exactly "0".
    if len(digits) > 1 and digits.startswith("0"):
        raise ValueError("invalid_money")
    try:
        amount = int(Decimal(digits))
    except InvalidOperation as exc:
        raise ValueError("invalid_money") from exc
    if amount > MONEY_LIMIT:
        raise ValueError("invalid_money")
    return -amount if match["negative"] and amount != 0 else amount


def money(text: str, locale: str) -> int:
    """Parse a locale-formatted money string into exact integer minor units."""
    if locale not in LOCALE_SPECS:
        raise ValueError("invalid_locale")
    cleaned = text.strip().replace("−", "-")
    if not cleaned:
        raise ValueError("invalid_money")
    if locale == "id-ID":
        return _parse_idr(cleaned)
    match = _TWO_DECIMAL_PATTERNS[locale].fullmatch(cleaned)
    if match is None:
        raise ValueError("invalid_money")
    whole = re.sub(r"[.,]", "", match["whole"])
    try:
        exact = Decimal(f"{whole}.{match['frac']}")
    except InvalidOperation as exc:
        raise ValueError("invalid_money") from exc
    result = int(exact * 100)
    if result > MONEY_LIMIT:
        raise ValueError("invalid_money")
    return -result if match["negative"] and result != 0 else result


def format_money(value: int, locale: str, *, grouping: bool = False) -> str:
    """Format exact integer minor units deterministically using integer arithmetic only."""
    spec = LOCALE_SPECS[locale]
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    if spec.decimals == 0:
        whole_text = f"{magnitude:,}".replace(",", spec.group_sep) if grouping else str(magnitude)
        return f"{sign}{whole_text}"
    scale = 10**spec.decimals
    whole, frac = divmod(magnitude, scale)
    whole_text = f"{whole:,}".replace(",", spec.group_sep) if grouping else str(whole)
    return f"{sign}{whole_text}{spec.decimal_sep}{frac:0{spec.decimals}d}"


def mask(text: str) -> str:
    clean = "".join(char for char in text if char.isprintable()).strip()
    return PHONE.sub("[redacted]", EMAIL.sub("[redacted]", PAN.sub("[redacted]", clean)))


def token_lines(tokens: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for token in tokens:
        grouped[(token["page"], *token["line"])].append(token)
    return list(grouped.values())


def redact_tokens(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
        if card and re.search(r"\d", text[card.end() :]):
            hits.append((card.end(), len(text)))
        for token, (start, end) in zip(line, spans, strict=True):
            redacted = any(start < right and end > left for left, right in hits)
            result.append({**token, "text": "[redacted]" if redacted else mask(token["text"])})
    return result


def evidence(tokens: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not tokens:
        return None
    return {
        "text": " ".join(token["text"] for token in tokens),
        "tokenIds": [token["id"] for token in tokens],
        "confidence": round(sum(token["confidence"] for token in tokens) / len(tokens), 1),
    }


def parse_date(text: str, locale: str) -> str | None:
    for match in DATE.finditer(text):
        value = match[0]
        if "-" in value:
            fmt = "%Y-%m-%d"
        elif locale == "de-DE":
            fmt = "%d.%m.%Y"
        elif locale in {"id-ID", "ms-MY"}:
            fmt = "%d/%m/%Y" if "/" in value else "%d.%m.%Y"
        else:
            fmt = "%m/%d/%Y"
        try:
            return (
                date.fromisoformat(value).isoformat()
                if fmt == "%Y-%m-%d"
                else datetime.strptime(value, fmt).date().isoformat()
            )
        except ValueError:
            continue
    return None


def amount_line(line: list[dict[str, Any]], locale: str) -> tuple[str, int, list[dict[str, Any]]] | None:
    for count in range(min(4, len(line) - 1), 0, -1):
        label = " ".join(token["text"] for token in line[:-count]).rstrip(" :.").strip()
        if not label:
            continue
        suffix = line[-count:]
        suffix_text = " ".join(token["text"] for token in suffix)
        if classify(label) == "total":
            # Rejoin punctuation that OCR saw on this row. Keep the original boxes and token text.
            suffix_text = SPACED_MONEY_SEPARATOR.sub(r"\1", suffix_text)
        elif count > 3:
            continue
        if locale == "id-ID":
            suffix_text = suffix_text.rstrip(".,:;")
        try:
            value = money(suffix_text, locale)
        except ValueError:
            continue
        return label, value, suffix
    return None


def classify(label: str) -> str | None:
    normalized = re.sub(r"(?:\s*\(?\s*\d{1,2}(?:[.,]\d+)?\s*%\)?)+$", "", label.casefold()).strip(" :.")
    return next((key for key, choices in LABELS.items() if normalized in choices), None)


def difference(values: dict[str, Any]) -> int | None:
    if values["total"] is None or not values["items"]:
        return None
    computed = sum(item["amount"] for item in values["items"]) + (values["tax"] or 0) - (values["discount"] or 0)
    return int(values["total"] - computed)


def _is_bare_small_idr(suffix: list[dict[str, Any]], value: int, locale: str) -> bool:
    if locale != "id-ID" or abs(value) >= 100:
        return False
    raw = " ".join(token["text"] for token in suffix)
    return not re.search(r"rp|idr|[.,]", raw, re.IGNORECASE)


def proposal(tokens: list[dict[str, Any]], locale: str) -> dict[str, Any]:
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
            elif (
                not SKIP.search(label)
                and "[redacted]" not in label
                and not _is_bare_small_idr(suffix, value, locale)
                and len(items) < MAX_ITEMS
            ):
                items.append({"name": label[:100], "amount": value})
                item_sources.append({"name": evidence(line[: -len(suffix)]), "amount": evidence(suffix)})
        elif (
            values["merchant"] is None
            and not SKIP.search(text)
            and "[redacted]" not in text
            and sum(char.isalpha() for char in text) >= 2
        ):
            values["merchant"], sources["merchant"] = text[:100], evidence(line)
    delta = difference(values)
    warnings = [f"missing_{key}" for key in ("merchant", "date", "total") if values[key] is None]
    if not items:
        warnings.append("missing_items")
    warnings.extend(f"ambiguous_{key}" for key, amounts in alternatives.items() if len(amounts) > 1)
    if delta:
        warnings.append("total_discrepancy")
    return {"values": values, "sources": sources, "warnings": warnings, "differenceMinor": delta}


def normalize_review(review: Any, locale: str) -> tuple[dict[str, Any], int | None]:
    if not review.confirmed:
        raise ValueError("confirmation_required")
    discount: int | None = money(review.discount, locale) if review.discount else None
    items: list[dict[str, Any]] = [
        {"name": mask(item.name), "amount": money(item.amount, locale)} for item in review.items
    ]
    values: dict[str, Any] = {
        "merchant": mask(review.merchant),
        "date": review.date.isoformat() if review.date else None,
        "tax": money(review.tax, locale) if review.tax else None,
        "discount": discount,
        "total": money(review.total, locale),
        "items": items,
    }
    if not values["merchant"] or any(not item["name"] for item in items):
        raise ValueError("missing_text")
    if discount is not None and discount < 0:
        raise ValueError("negative_discount")
    delta = difference(values)
    if delta and not review.acceptDiscrepancy:
        raise ValueError("discrepancy_confirmation_required")
    return values, delta
