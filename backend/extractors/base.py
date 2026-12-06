"""Extractor interface, strict provenance mapping, and shared discrepancy reconciliation."""

from __future__ import annotations

import re
from typing import Any, Protocol

import numpy as np

from backend.domain import LOCALE_SPECS, difference, evidence, format_money, money

MAX_ITEMS = 60


class ExtractorError(Exception):
    """Raised when an extractor cannot complete safely within bounds."""


class Extractor(Protocol):
    name: str
    version: str

    def extract(
        self,
        tokens: list[dict[str, Any]],
        locale: str,
        *,
        image: np.ndarray | None = None,
    ) -> dict[str, Any]:
        """Propose structured fields from OCR tokens and/or image bytes."""


def _norm_text(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.casefold()).split())


def _token_amount_matches(token_text: str, target_minor: int, locale: str) -> bool:
    cleaned = token_text.strip()
    if locale == "id-ID":
        cleaned = cleaned.rstrip(".,:;")
    try:
        return money(cleaned, locale) == target_minor
    except ValueError:
        return False


def find_amount_evidence(amount_minor: int | None, tokens: list[dict[str, Any]], locale: str) -> dict[str, Any] | None:
    """Link an integer minor-unit amount back to supporting OCR tokens or mark it unsupported."""
    if amount_minor is None:
        return None
    for idx, tok in enumerate(tokens):
        if _token_amount_matches(tok["text"], amount_minor, locale):
            ev = evidence([tok])
            assert ev is not None
            return {**ev, "unsupported": False}
        if idx + 1 < len(tokens):
            pair = f"{tokens[idx]['text']} {tokens[idx + 1]['text']}"
            if _token_amount_matches(pair, amount_minor, locale):
                ev = evidence([tokens[idx], tokens[idx + 1]])
                assert ev is not None
                return {**ev, "unsupported": False}
    return {
        "text": format_money(amount_minor, locale),
        "tokenIds": [],
        "confidence": 0.0,
        "unsupported": True,
    }


def find_text_evidence(text: str | None, tokens: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Link an extracted string back to supporting OCR tokens or mark it unsupported."""
    if not text:
        return None
    words = [w for w in _norm_text(text).split() if w]
    if not words:
        return {"text": text, "tokenIds": [], "confidence": 0.0, "unsupported": True}
    matched = [
        tok
        for tok in tokens
        if _norm_text(tok["text"]) in words or any(w in _norm_text(tok["text"]) for w in words if len(w) >= 3)
    ]
    if matched:
        ev = evidence(matched)
        assert ev is not None
        return {**ev, "unsupported": False}
    return {"text": text, "tokenIds": [], "confidence": 0.0, "unsupported": True}


def find_date_evidence(iso_date: str | None, tokens: list[dict[str, Any]], locale: str) -> dict[str, Any] | None:
    if not iso_date:
        return None
    from backend.domain import parse_date, token_lines

    for line in token_lines(tokens):
        line_text = " ".join(tok["text"] for tok in line)
        if parse_date(line_text, locale) == iso_date:
            ev = evidence(line)
            assert ev is not None
            return {**ev, "unsupported": False}
    return {"text": iso_date, "tokenIds": [], "confidence": 0.0, "unsupported": True}


def reconcile_provenance(
    values: dict[str, Any],
    tokens: list[dict[str, Any]],
    locale: str,
    *,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach OCR token provenance and reconciliation warnings to any extractor's proposal."""
    if locale not in LOCALE_SPECS:
        raise ValueError("invalid_locale")
    item_sources: list[dict[str, Any]] = []
    unsupported_found = False

    for item in values.get("items", [])[:MAX_ITEMS]:
        name_ev = find_text_evidence(item.get("name"), tokens)
        amt_ev = find_amount_evidence(item.get("amount"), tokens, locale)
        if (name_ev and name_ev.get("unsupported")) or (amt_ev and amt_ev.get("unsupported")):
            unsupported_found = True
        item_sources.append({"name": name_ev, "amount": amt_ev})

    sources: dict[str, Any] = {
        "merchant": find_text_evidence(values.get("merchant"), tokens),
        "date": find_date_evidence(values.get("date"), tokens, locale),
        "tax": find_amount_evidence(values.get("tax"), tokens, locale),
        "discount": find_amount_evidence(values.get("discount"), tokens, locale),
        "total": find_amount_evidence(values.get("total"), tokens, locale),
        "items": item_sources,
    }
    for key in ("merchant", "date", "tax", "discount", "total"):
        ev = sources[key]
        if isinstance(ev, dict) and ev.get("unsupported"):
            unsupported_found = True

    delta = difference(values)
    warnings = [f"missing_{key}" for key in ("merchant", "date", "total") if values.get(key) is None]
    if not values.get("items"):
        warnings.append("missing_items")
    if delta:
        warnings.append("total_discrepancy")
    if unsupported_found:
        warnings.append("unsupported_fields")

    result: dict[str, Any] = {
        "values": values,
        "sources": sources,
        "warnings": warnings,
        "differenceMinor": delta,
    }
    if meta is not None:
        result["extractor"] = meta
    return result
