"""Clean AR rows and report every problem.

Amounts lose `$` and thousands separators. `(1,200.00)` is negative and is
rejected. Dates are parsed from ISO, US numeric, and named-month forms.
A numeric date where both the month and the day are 12 or less is flagged as
ambiguous and the row is not treated as valid. Duplicate invoice numbers are
flagged on the later row. The first copy stays.
"""

from __future__ import annotations

import csv
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from collateral_to_config.schema import (
    CANONICAL_AR_FIELDS,
    REQUIRED_AR_FIELDS,
    DataReport,
    RowIssue,
    is_email,
)

_SLASH = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$")
_NAMED_FORMATS = ("%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y")


def parse_amount(raw: str) -> tuple[Decimal | None, str | None]:
    text = raw.strip().replace("$", "").replace(",", "").strip()
    if not text:
        return None, "missing"
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    elif text.startswith("-"):
        negative = True
        text = text[1:].strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, "non_numeric_amount"
    if negative:
        value = -value
    if value < 0:
        return None, "negative_amount"
    return value.quantize(Decimal("0.01")), None


def parse_date(raw: str) -> tuple[date | None, str | None]:
    text = " ".join(raw.strip().split())
    if not text:
        return None, "missing"
    try:
        return datetime.strptime(text, "%Y-%m-%d").date(), None
    except ValueError:
        pass
    matched = _SLASH.match(text)
    if matched:
        month, day, year = int(matched.group(1)), int(matched.group(2)), int(matched.group(3))
        if year < 100:
            year += 2000
        ambiguous = month <= 12 and day <= 12
        try:
            parsed = date(year, month, day)
        except ValueError:
            return None, "unparseable_date"
        if ambiguous:
            return parsed, "ambiguous_date"
        return parsed, None
    for fmt in _NAMED_FORMATS:
        try:
            return datetime.strptime(text, fmt).date(), None
        except ValueError:
            continue
    return None, "unparseable_date"


def _cell(row: dict[str, str], column: str | None) -> str:
    if not column:
        return ""
    return str(row.get(column, "") or "").strip()


def validate_rows(
    rows: list[dict[str, str]],
    mapping: dict[str, str],
) -> tuple[DataReport, list[dict[str, str]]]:
    issues: list[RowIssue] = []
    cleaned_by_row: dict[int, dict[str, str]] = {}
    seen_invoices: set[str] = set()

    for index, row in enumerate(rows, start=1):
        cleaned: dict[str, str] = {}
        row_issues: list[RowIssue] = []
        for canonical in CANONICAL_AR_FIELDS:
            column = mapping.get(canonical)
            raw = _cell(row, column)
            if canonical == "invoice_number":
                if not raw:
                    row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem="blank_invoice"))
                    continue
                if raw in seen_invoices:
                    row_issues.append(
                        RowIssue(row=index, field=canonical, value=raw, problem="duplicate_invoice")
                    )
                    continue
                seen_invoices.add(raw)
                cleaned[canonical] = raw
                continue
            if canonical == "customer_email":
                if not raw:
                    if canonical in REQUIRED_AR_FIELDS:
                        row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem="missing"))
                    continue
                if not is_email(raw):
                    row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem="bad_email"))
                    continue
                cleaned[canonical] = raw
                continue
            if canonical in {"invoice_date", "due_date"}:
                if not raw:
                    if canonical in REQUIRED_AR_FIELDS:
                        row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem="missing"))
                    continue
                parsed, problem = parse_date(raw)
                if problem == "ambiguous_date":
                    row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem=problem))
                    continue
                if parsed is None:
                    problem = "unparseable_date" if problem != "missing" else "missing"
                    row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem=problem))
                    continue
                cleaned[canonical] = parsed.isoformat()
                continue
            if canonical == "amount_due":
                if not raw:
                    continue
                parsed, problem = parse_amount(raw)
                if parsed is None or problem:
                    row_issues.append(
                        RowIssue(
                            row=index,
                            field=canonical,
                            value=raw,
                            problem=problem or "non_numeric_amount",
                        )
                    )
                    continue
                cleaned[canonical] = f"{parsed:.2f}"
                continue
            if not raw:
                if canonical in REQUIRED_AR_FIELDS:
                    row_issues.append(RowIssue(row=index, field=canonical, value=raw, problem="missing"))
                continue
            cleaned[canonical] = raw

        issues.extend(row_issues)
        if not row_issues:
            cleaned_by_row[index] = cleaned

    report = DataReport(rows_total=len(rows), rows_valid=len(cleaned_by_row), issues=issues)
    clean_rows = [cleaned_by_row[index] for index in sorted(cleaned_by_row)]
    return report, clean_rows


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        headers = [header.strip() for header in (reader.fieldnames or [])]
        rows: list[dict[str, str]] = []
        for raw in reader:
            rows.append({(key or "").strip(): (value or "").strip() for key, value in raw.items()})
        return headers, rows


def write_clean_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CANONICAL_AR_FIELDS), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in CANONICAL_AR_FIELDS})
