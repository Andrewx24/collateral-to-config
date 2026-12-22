"""CSV column -> canonical AR field mapping."""

from __future__ import annotations

import csv
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from collateral_to_config.llm import (
    LLM_ACCEPT_CONFIDENCE,
    LLMHeaderMappingResponse,
    Provider,
    complete_validated_json,
    is_active_llm_provider,
)
from collateral_to_config.schema import (
    CANONICAL_AR_FIELDS,
    REQUIRED_AR_FIELDS,
    CanonicalARField,
    ReviewItem,
    is_valid_email,
)

LOW_CONFIDENCE_THRESHOLD = 0.75
MIN_CANDIDATE_SCORE = 0.45

_ABBREVIATIONS: dict[str, str] = {
    "inv": "invoice",
    "cust": "customer",
    "bal": "balance",
    "amt": "amount",
    "num": "number",
    "no": "number",
    "nbr": "number",
    "dt": "date",
    "acct": "account",
    "pmt": "payment",
    "pymt": "payment",
    "ref": "reference",
    "doc": "document",
    "txn": "transaction",
}

# Strong synonyms map cleanly on header text alone; broad synonyms benefit from value sniffing.
STRONG_SYNONYMS: dict[CanonicalARField, tuple[str, ...]] = {
    "invoice_number": (
        "invoice number",
        "invoice id",
        "invoice reference",
        "bill number",
        "document number",
        "transaction number",
        "reference number",
    ),
    "customer_name": (
        "customer name",
        "customer",
        "client name",
        "client",
        "account name",
        "company name",
        "company",
        "bill to",
        "debtor",
        "payer",
    ),
    "customer_email": (
        "customer email",
        "email",
        "email address",
        "billing email",
        "contact email",
        "ap email",
        "accounts payable email",
        "recipient email",
    ),
    "invoice_date": (
        "invoice date",
        "issued on",
        "issue date",
        "bill date",
        "created date",
        "posting date",
        "date issued",
        "document date",
        "transaction date",
    ),
    "due_date": (
        "due date",
        "payment due",
        "payment due date",
        "maturity date",
        "net due date",
        "date due",
    ),
    "amount_due": (
        "amount due",
        "balance due",
        "open balance",
        "total due",
        "open amount",
        "remaining balance",
        "invoice amount",
        "total amount",
        "net amount",
        "outstanding balance",
    ),
}

BROAD_SYNONYMS: dict[CanonicalARField, tuple[str, ...]] = {
    "invoice_number": ("invoice", "reference", "id"),
    "customer_name": ("account", "name"),
    "customer_email": ("ap contact", "contact", "billing contact"),
    "invoice_date": ("issued", "billed"),
    "due_date": ("due", "maturity"),
    "amount_due": ("balance", "amount", "outstanding", "total"),
}

_MONEY_SNIFF_RE = re.compile(
    r"^\s*(?:[-+]?\s*)?(?:\(\s*)?(?:(?:USD|EUR|GBP|CAD|AUD)\s*)?[\$€£]?\s*"
    r"(?:[-+]?\s*)?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?\s*\)?\s*$"
    r"|^\s*(?:[-+]?\s*)?(?:\(\s*)?(?:(?:USD|EUR|GBP|CAD|AUD)\s*)?[\$€£]?\s*"
    r"\d+(?:\.\d{1,2})\s*\)?\s*$",
    re.IGNORECASE,
)

_DATE_SNIFF_RE = re.compile(
    r"^(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    r"|\d{1,2}[-\s][A-Za-z]{3,9}[-\s]\d{2,4}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})$"
)

_INVOICE_ID_SNIFF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,30}$")


@dataclass
class MappingResult:
    """Result of mapping CSV headers to canonical AR fields."""

    mapping: dict[CanonicalARField, str]
    confidences: dict[CanonicalARField, float]
    unmapped_headers: list[str] = field(default_factory=list)
    review_items: list[ReviewItem] = field(default_factory=list)


def normalize_header(header: str) -> str:
    """Normalize a raw CSV header into lowercase, expanded space-separated words."""
    # Split camelCase before lowercasing
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", header.strip())
    spaced = spaced.replace("#", " number ")
    spaced = re.sub(r"[^A-Za-z0-9]+", " ", spaced).lower()
    tokens = [_ABBREVIATIONS.get(tok, tok) for tok in spaced.split()]
    return " ".join(tokens)


def _sniff_column_profile(values: Sequence[str]) -> dict[str, float]:
    """Compute fraction of non-empty values matching common AR data types."""
    cleaned = [v.strip() for v in values if v and v.strip()]
    if not cleaned:
        return {
            "count": 0.0,
            "email": 0.0,
            "money": 0.0,
            "date": 0.0,
            "invoice_id": 0.0,
            "name": 0.0,
        }

    n = float(len(cleaned))
    emails = sum(1 for v in cleaned if is_valid_email(v))
    dates = sum(1 for v in cleaned if _DATE_SNIFF_RE.match(v))
    money = sum(
        1
        for v in cleaned
        if _MONEY_SNIFF_RE.match(v) and not _DATE_SNIFF_RE.match(v)
    )
    invoice_ids = sum(
        1
        for v in cleaned
        if _INVOICE_ID_SNIFF_RE.match(v)
        and any(ch.isdigit() for ch in v)
        and not is_valid_email(v)
        and not _DATE_SNIFF_RE.match(v)
        and not _MONEY_SNIFF_RE.match(v)
    )
    names = sum(
        1
        for v in cleaned
        if any(ch.isalpha() for ch in v)
        and not is_valid_email(v)
        and not _DATE_SNIFF_RE.match(v)
        and not _MONEY_SNIFF_RE.match(v)
        and (" " in v or len(v) >= 4)
    )

    return {
        "count": n,
        "email": emails / n,
        "money": money / n,
        "date": dates / n,
        "invoice_id": invoice_ids / n,
        "name": names / n,
    }


def _header_text_score(canonical: CanonicalARField, normalized: str) -> float:
    """Compute header-text similarity score in [0, 1] using exact synonyms then difflib."""
    canonical_norm = canonical.replace("_", " ")
    if not normalized:
        return 0.0
    if normalized == canonical_norm:
        return 1.0
    if normalized in STRONG_SYNONYMS[canonical]:
        return 0.94
    if normalized in BROAD_SYNONYMS[canonical]:
        return 0.78

    candidates = (canonical_norm, *STRONG_SYNONYMS[canonical], *BROAD_SYNONYMS[canonical])
    best_ratio = max(difflib.SequenceMatcher(None, normalized, cand).ratio() for cand in candidates)
    if best_ratio < 0.55:
        return 0.0
    # Cap fuzzy-only matches slightly below exact synonym matches.
    return round(min(0.86, best_ratio * 0.88), 4)


def _apply_value_sniffing(
    canonical: CanonicalARField,
    base_score: float,
    profile: dict[str, float] | None,
) -> float:
    """Adjust header score using sampled column values to break ties and catch mismatches."""
    if not profile or profile["count"] == 0:
        return base_score

    score = base_score
    if canonical == "customer_email":
        if profile["email"] >= 0.5:
            score = max(score + 0.16, 0.70)
        elif profile["email"] == 0.0:
            score -= 0.35
    elif canonical == "amount_due":
        if profile["money"] >= 0.5:
            score = max(score + 0.16, 0.68)
        elif profile["money"] == 0.0:
            score -= 0.35
    elif canonical in ("invoice_date", "due_date"):
        if profile["date"] >= 0.5:
            score = score + 0.12 if score > 0 else 0.55
        elif profile["date"] == 0.0:
            score -= 0.35
    elif canonical == "invoice_number":
        if profile["invoice_id"] >= 0.5:
            score = max(score + 0.10, 0.58)
        if profile["email"] >= 0.5 or profile["date"] >= 0.5 or profile["money"] >= 0.5:
            score -= 0.40
    elif canonical == "customer_name":
        if (
            profile["name"] >= 0.5
            and profile["email"] < 0.2
            and profile["date"] < 0.2
            and profile["money"] < 0.2
        ):
            score = score + 0.12 if score > 0 else 0.52
        if profile["email"] >= 0.5 or profile["date"] >= 0.5 or profile["money"] >= 0.5:
            score -= 0.40

    return round(max(0.0, min(1.0, score)), 4)


def _best_one_to_one_assignment(
    score_matrix: dict[CanonicalARField, dict[str, float]],
    headers: Sequence[str],
) -> dict[CanonicalARField, tuple[str, float]]:
    """Find a high-weight 1-to-1 assignment so no two fields map to the same CSV column."""
    # Because there are only 6 canonical fields, exact max-weight search is fast for normal CSVs.
    fields = list(CANONICAL_AR_FIELDS)
    candidates_per_field: list[list[tuple[str, float]]] = []
    for fld in fields:
        cands = [
            (hdr, sc)
            for hdr in headers
            if (sc := score_matrix[fld].get(hdr, 0.0)) >= MIN_CANDIDATE_SCORE
        ]
        # Keep top 6 columns per field so search space stays tiny even on wide exports.
        cands.sort(key=lambda item: (-item[1], headers.index(item[0])))
        candidates_per_field.append(cands[:6])

    best_total = -1.0
    best_count = -1
    best_assign: dict[CanonicalARField, tuple[str, float]] = {}

    # Upper bound remaining score for branch-and-bound pruning
    max_per_field = [cands[0][1] if cands else 0.0 for cands in candidates_per_field]
    suffix_upper = [0.0] * (len(fields) + 1)
    for idx in range(len(fields) - 1, -1, -1):
        suffix_upper[idx] = suffix_upper[idx + 1] + max_per_field[idx]

    used_headers: set[str] = set()
    current: dict[CanonicalARField, tuple[str, float]] = {}

    def backtrack(idx: int, total: float) -> None:
        nonlocal best_total, best_count, best_assign
        if total + suffix_upper[idx] < best_total - 1e-9:
            return
        if idx == len(fields):
            if total > best_total + 1e-9 or (
                abs(total - best_total) <= 1e-9 and len(current) > best_count
            ):
                best_total = total
                best_count = len(current)
                best_assign = dict(current)
            return

        fld = fields[idx]
        for hdr, sc in candidates_per_field[idx]:
            if hdr in used_headers:
                continue
            used_headers.add(hdr)
            current[fld] = (hdr, sc)
            backtrack(idx + 1, total + sc)
            del current[fld]
            used_headers.remove(hdr)

        # Also consider leaving this field unmapped
        backtrack(idx + 1, total)

    backtrack(0, 0.0)
    return best_assign


def map_headers(
    headers: Sequence[str],
    sample_rows: Sequence[dict[str, str]] | None = None,
    source_name: str = "ar_aging.csv",
    provider: Optional[Provider] = None,
) -> MappingResult:
    """Map raw CSV headers to canonical AR fields with confidence scores and review items."""
    clean_headers = [h for h in headers if h is not None and h.strip() != ""]
    normalized_by_header = {h: normalize_header(h) for h in clean_headers}

    profiles_by_header: dict[str, dict[str, float]] = {}
    if sample_rows:
        sample_slice = list(sample_rows[:25])
        for h in clean_headers:
            profiles_by_header[h] = _sniff_column_profile(
                [str(row.get(h, "") or "") for row in sample_slice]
            )

    score_matrix: dict[CanonicalARField, dict[str, float]] = {}
    for canonical in CANONICAL_AR_FIELDS:
        score_matrix[canonical] = {}
        for h in clean_headers:
            base = _header_text_score(canonical, normalized_by_header[h])
            final = _apply_value_sniffing(canonical, base, profiles_by_header.get(h))
            score_matrix[canonical][h] = final

    assignment = _best_one_to_one_assignment(score_matrix, clean_headers)

    mapping: dict[CanonicalARField, str] = {}
    confidences: dict[CanonicalARField, float] = {}
    for fld, (hdr, score) in assignment.items():
        mapping[fld] = hdr
        confidences[fld] = round(score, 2)

    # Optional LLM fallback for missing or low-confidence fields.
    llm_low_conf_reviews: dict[CanonicalARField, ReviewItem] = {}
    needs_llm_fields = [
        f
        for f in CANONICAL_AR_FIELDS
        if (f in REQUIRED_AR_FIELDS and (f not in mapping or confidences[f] < LOW_CONFIDENCE_THRESHOLD))
        or (f in mapping and confidences[f] < LOW_CONFIDENCE_THRESHOLD)
    ]
    if is_active_llm_provider(provider) and needs_llm_fields and clean_headers:
        high_conf_columns = {
            col for f, col in mapping.items() if confidences.get(f, 0.0) >= LOW_CONFIDENCE_THRESHOLD
        }
        candidate_headers = [h for h in clean_headers if h not in high_conf_columns]
        if candidate_headers:
            sample_preview: dict[str, list[str]] = {}
            if sample_rows:
                for h in candidate_headers:
                    sample_preview[h] = [
                        str(r.get(h, "") or "").strip()
                        for r in sample_rows[:5]
                        if str(r.get(h, "") or "").strip()
                    ]
            prompt = (
                f"Map these unmapped or low-confidence canonical AR fields: {needs_llm_fields}\n"
                f"Available CSV headers: {candidate_headers}\n"
                f"Sample values by header: {sample_preview}\n"
                "Rules: never map two fields to the same column. "
                "Provide a confidence in [0, 1] and cite the source header."
            )
            llm_resp = complete_validated_json(
                provider=provider,
                task="map_ar_headers",
                text=prompt,
                response_model=LLMHeaderMappingResponse,
            )
            if llm_resp is not None:
                claimed_columns = set(high_conf_columns)
                for item in llm_resp.mappings:
                    if item.field not in needs_llm_fields:
                        continue
                    if item.column not in candidate_headers or item.column in claimed_columns:
                        continue
                    if item.confidence >= LLM_ACCEPT_CONFIDENCE:
                        # Evict any low-confidence rule assignment using the same column
                        for other_field, other_col in list(mapping.items()):
                            if other_field != item.field and other_col == item.column:
                                del mapping[other_field]
                                confidences.pop(other_field, None)
                        mapping[item.field] = item.column
                        confidences[item.field] = round(item.confidence, 2)
                        claimed_columns.add(item.column)
                    else:
                        llm_low_conf_reviews[item.field] = ReviewItem(
                            field=f"ar_field_mapping.{item.field}",
                            proposed_value=item.column,
                            reason=(
                                f"LLM proposed mapping '{item.field}' -> '{item.column}' "
                                f"with confidence {item.confidence:.2f} (< {LLM_ACCEPT_CONFIDENCE:.1f}); "
                                "kept rule-based result for review."
                            ),
                            confidence=round(item.confidence, 2),
                            source=f"{source_name}: {item.source}",
                        )

    mapped_headers = set(mapping.values())
    unmapped_headers = [h for h in clean_headers if h not in mapped_headers]

    review_items: list[ReviewItem] = []
    headers_source = f"{source_name} headers: {', '.join(clean_headers) or '(none)'}"

    for req_field in REQUIRED_AR_FIELDS:
        if req_field in llm_low_conf_reviews and (
            req_field not in mapping or confidences[req_field] < LOW_CONFIDENCE_THRESHOLD
        ):
            review_items.append(llm_low_conf_reviews[req_field])
        elif req_field not in mapping:
            review_items.append(
                ReviewItem(
                    field=f"ar_field_mapping.{req_field}",
                    proposed_value=None,
                    reason=(
                        f"Required AR field '{req_field}' could not be mapped "
                        f"from CSV headers."
                    ),
                    confidence=0.0,
                    source=headers_source,
                )
            )
        elif confidences[req_field] < LOW_CONFIDENCE_THRESHOLD:
            hdr = mapping[req_field]
            review_items.append(
                ReviewItem(
                    field=f"ar_field_mapping.{req_field}",
                    proposed_value=hdr,
                    reason=(
                        f"Low-confidence mapping for required AR field '{req_field}' "
                        f"-> '{hdr}' (confidence {confidences[req_field]:.2f})."
                    ),
                    confidence=confidences[req_field],
                    source=f"{source_name} header: {hdr}",
                )
            )

    # Also flag low-confidence optional mappings rather than guessing silently.
    for opt_field in CANONICAL_AR_FIELDS:
        if opt_field in REQUIRED_AR_FIELDS:
            continue
        if opt_field in llm_low_conf_reviews and confidences.get(opt_field, 0.0) < LOW_CONFIDENCE_THRESHOLD:
            review_items.append(llm_low_conf_reviews[opt_field])
        elif opt_field in mapping and confidences[opt_field] < LOW_CONFIDENCE_THRESHOLD:
            hdr = mapping[opt_field]
            review_items.append(
                ReviewItem(
                    field=f"ar_field_mapping.{opt_field}",
                    proposed_value=hdr,
                    reason=(
                        f"Low-confidence mapping for optional AR field '{opt_field}' "
                        f"-> '{hdr}' (confidence {confidences[opt_field]:.2f})."
                    ),
                    confidence=confidences[opt_field],
                    source=f"{source_name} header: {hdr}",
                )
            )

    return MappingResult(
        mapping=mapping,
        confidences=confidences,
        unmapped_headers=unmapped_headers,
        review_items=review_items,
    )


def map_csv_file(
    csv_path: Path | str,
    provider: Optional[Provider] = None,
) -> MappingResult:
    """Read headers and sample rows from a CSV file and map them to canonical AR fields."""
    path = Path(csv_path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = list(reader.fieldnames or [])
        sample_rows = [row for _, row in zip(range(25), reader)]
    return map_headers(
        headers=headers,
        sample_rows=sample_rows,
        source_name=path.name,
        provider=provider,
    )
