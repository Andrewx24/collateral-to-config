"""Map CSV headers onto the canonical AR fields.

Headers are normalized, matched against a synonym table, then fuzzy-matched.
When two fields score about the same on one column, a sniff of the values
(dates, money, emails) breaks the tie. A required field with no match, or a
match below 0.75, becomes a review item. Two canonical fields never share a
column.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from collateral_to_config.schema import (
    CANONICAL_AR_FIELDS,
    REQUIRED_AR_FIELDS,
    ReviewItem,
    is_email,
)

REVIEW_BELOW = 0.75
FUZZY_MIN = 0.78

SYNONYMS: dict[str, tuple[str, ...]] = {
    "invoice_number": (
        "invoice number",
        "invoice no",
        "invoice num",
        "invoice",
        "inv no",
        "inv num",
        "inv",
    ),
    "customer_name": (
        "customer name",
        "cust name",
        "customer",
        "account name",
        "bill to",
    ),
    "customer_email": (
        "customer email",
        "cust email",
        "email address",
        "e mail",
        "email",
    ),
    "invoice_date": (
        "invoice date",
        "inv date",
        "bill date",
        "billing date",
        "invoice dt",
    ),
    "due_date": (
        "due date",
        "date due",
        "payment due",
        "due",
    ),
    "amount_due": (
        "amount due",
        "bal due",
        "balance due",
        "open amount",
        "amt outstanding",
        "amount outstanding",
        "open bal",
        "amt due",
        "balance",
        "amount",
    ),
}


def normalize(value: str) -> str:
    text = value.lower().replace("_", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


@dataclass
class FieldMatch:
    field: str
    column: str | None
    confidence: float


@dataclass
class MappingResult:
    mapping: dict[str, str]
    matches: list[FieldMatch]
    review_items: list[ReviewItem] = field(default_factory=list)


def _text_score(canonical: str, header: str, synonyms: dict[str, tuple[str, ...]]) -> float:
    normal = normalize(header)
    names = [normalize(canonical.replace("_", " "))]
    names.extend(normalize(item) for item in synonyms.get(canonical, ()))
    if normal in names:
        return 0.98
    best = 0.0
    for name in names:
        if not name or not normal:
            continue
        best = max(best, SequenceMatcher(None, normal, name).ratio())
    if best < FUZZY_MIN:
        return 0.0
    return round(best * 0.95, 4)


def _looks_like_money(value: str) -> bool:
    text = value.strip().replace("$", "").replace(",", "")
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    text = text.strip()
    return bool(re.fullmatch(r"-?\d+(\.\d+)?", text))


def _looks_like_date(value: str) -> bool:
    text = " ".join(value.strip().split())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return True
    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}", text):
        return True
    return bool(re.fullmatch(r"[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}", text))


def _looks_like_invoice(value: str) -> bool:
    text = value.strip()
    return bool(re.search(r"\d", text)) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-_/]*", text))


def _sniff(canonical: str, values: list[str]) -> float:
    sample = [value.strip() for value in values if value and value.strip()]
    if not sample:
        return 0.0
    if canonical == "customer_email":
        hits = sum(1 for value in sample if is_email(value))
    elif canonical == "amount_due":
        hits = sum(1 for value in sample if _looks_like_money(value))
    elif canonical in {"invoice_date", "due_date"}:
        hits = sum(1 for value in sample if _looks_like_date(value))
    elif canonical == "invoice_number":
        hits = sum(1 for value in sample if _looks_like_invoice(value))
    else:
        hits = sum(1 for value in sample if not is_email(value) and "@" not in value and "$" not in value)
    return hits / len(sample)


def map_columns(
    headers: list[str],
    rows: list[dict[str, str]] | None = None,
    synonyms: dict[str, tuple[str, ...]] | None = None,
) -> MappingResult:
    """Return the column mapping and any low-confidence review items."""

    table = synonyms or SYNONYMS
    rows = rows or []
    cleaned_headers = [header.strip() for header in headers]
    samples = {
        header: [str(row.get(header, "") or "") for row in rows]
        for header in cleaned_headers
    }

    candidates: list[tuple[float, float, str, str]] = []
    for header in cleaned_headers:
        scored: list[tuple[float, float, str]] = []
        for canonical in CANONICAL_AR_FIELDS:
            text = _text_score(canonical, header, table)
            sniff = _sniff(canonical, samples[header])
            scored.append((text, sniff, canonical))
        scored.sort(reverse=True)
        best_text, best_sniff, best_field = scored[0]
        if len(scored) > 1:
            second_text, second_sniff, second_field = scored[1]
            if abs(best_text - second_text) <= 0.08 and second_sniff > best_sniff + 0.2:
                best_text, best_sniff, best_field = second_text, second_sniff, second_field
        if best_text <= 0:
            continue
        candidates.append((best_text, best_sniff, best_field, header))

    candidates.sort(reverse=True)
    mapping: dict[str, str] = {}
    confidence: dict[str, float] = {}
    used_columns: set[str] = set()
    for score, _sniff_score, canonical, header in candidates:
        if canonical in mapping or header in used_columns:
            continue
        mapping[canonical] = header
        confidence[canonical] = score
        used_columns.add(header)

    matches: list[FieldMatch] = []
    review_items: list[ReviewItem] = []
    for canonical in CANONICAL_AR_FIELDS:
        column = mapping.get(canonical)
        score = confidence.get(canonical, 0.0)
        matches.append(FieldMatch(field=canonical, column=column, confidence=score))
        needs_review = canonical in REQUIRED_AR_FIELDS and (column is None or score < REVIEW_BELOW)
        if column is not None and score < REVIEW_BELOW:
            needs_review = True
        if canonical not in REQUIRED_AR_FIELDS and column is None:
            needs_review = True
        if not needs_review:
            continue
        review_items.append(
            ReviewItem(
                field=f"ar_field_mapping.{canonical}",
                reason=(
                    f"No confident column for {canonical}"
                    if column is None
                    else f"Low-confidence match for {canonical}: {column} ({score:.2f})"
                ),
                confidence=score,
                proposed_value=column,
                source="ar_aging.csv:1",
            )
        )

    return MappingResult(mapping=mapping, matches=matches, review_items=review_items)
