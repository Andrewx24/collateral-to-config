"""AR CSV row cleaning, normalization, and DataReport generation."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, Optional, Sequence

from collateral_to_config.schema import (
    CANONICAL_AR_FIELDS,
    REQUIRED_AR_FIELDS,
    CanonicalARField,
    DataReport,
    RowIssue,
    is_valid_email,
)

DateOrder = Literal["mdy", "dmy"]

_ISO_DATE_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
_NUMERIC_DATE_RE = re.compile(r"^(\d{1,2})([-/])(\d{1,2})\2(\d{2}|\d{4})$")
_WRITTEN_DATE_FORMATS = (
    "%d-%b-%Y",
    "%d-%B-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d %Y",
    "%B %d %Y",
    "%d-%b-%y",
    "%b %d, %y",
)

_CURRENCY_PREFIX_RE = re.compile(r"^(?:USD|EUR|GBP|CAD|AUD)\s*", re.IGNORECASE)


@dataclass
class MoneyParseResult:
    """Result of parsing a raw currency cell."""

    amount: Optional[Decimal]
    error: Optional[str] = None


@dataclass
class DateParseResult:
    """Result of parsing a raw date cell."""

    iso_date: Optional[str]
    ambiguous: bool = False
    error: Optional[str] = None


@dataclass
class ValidationResult:
    """Cleaned canonical rows plus full DataReport."""

    clean_rows: list[dict[str, str]]
    report: DataReport


def parse_money(raw: str) -> MoneyParseResult:
    """Parse messy currency strings such as '$1,234.50', '(1,200.00)', or 'USD 920.50'."""
    text = raw.strip()
    if not text:
        return MoneyParseResult(amount=None, error="empty")

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()

    # Strip leading sign before or after currency marker
    if text.startswith("-"):
        negative = not negative
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    text = _CURRENCY_PREFIX_RE.sub("", text).strip()
    if text and text[0] in "$€£":
        text = text[1:].strip()

    if text.startswith("-"):
        negative = not negative
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    # Validate comma grouping if commas are present
    if "," in text:
        int_part, _, frac_part = text.partition(".")
        if not re.match(r"^\d{1,3}(?:,\d{3})+$", int_part):
            return MoneyParseResult(amount=None, error=f"Malformed numeric grouping: {raw!r}")
        normalized = int_part.replace(",", "") + (f".{frac_part}" if frac_part else "")
    else:
        normalized = text

    if not re.match(r"^\d+(?:\.\d+)?$", normalized):
        return MoneyParseResult(amount=None, error=f"Unparseable currency value: {raw!r}")

    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return MoneyParseResult(amount=None, error=f"Invalid decimal value: {raw!r}")

    if negative:
        value = -value

    return MoneyParseResult(amount=value.quantize(Decimal("0.01")))


def _expand_year(year_str: str) -> int:
    year = int(year_str)
    if len(year_str) == 2:
        return 2000 + year if year < 70 else 1900 + year
    return year


def infer_column_date_order(values: Sequence[str]) -> Optional[DateOrder]:
    """Infer whether slash/dash numeric dates in a column follow MDY or DMY.

    Returns 'mdy' or 'dmy' only when unambiguous evidence exists with zero contradictions.
    """
    saw_mdy = False
    saw_dmy = False
    for raw in values:
        match = _NUMERIC_DATE_RE.match(raw.strip())
        if not match:
            continue
        first = int(match.group(1))
        second = int(match.group(3))
        if first > 12 and 1 <= second <= 12:
            saw_dmy = True
        elif second > 12 and 1 <= first <= 12:
            saw_mdy = True

    if saw_mdy and not saw_dmy:
        return "mdy"
    if saw_dmy and not saw_mdy:
        return "dmy"
    return None


def parse_date(raw: str, preferred_order: Optional[DateOrder] = None) -> DateParseResult:
    """Parse a date string into ISO YYYY-MM-DD, flagging ambiguous day/month pairs."""
    text = raw.strip()
    if not text:
        return DateParseResult(iso_date=None, error="empty")

    iso_match = _ISO_DATE_RE.match(text)
    if iso_match:
        year, month, day = (int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        try:
            return DateParseResult(iso_date=date(year, month, day).isoformat())
        except ValueError:
            return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")

    for fmt in _WRITTEN_DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()
            return DateParseResult(iso_date=parsed.isoformat())
        except ValueError:
            continue

    num_match = _NUMERIC_DATE_RE.match(text)
    if num_match:
        first = int(num_match.group(1))
        second = int(num_match.group(3))
        year = _expand_year(num_match.group(4))

        if first > 12 and 1 <= second <= 12:
            try:
                return DateParseResult(iso_date=date(year, second, first).isoformat())
            except ValueError:
                return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")

        if second > 12 and 1 <= first <= 12:
            try:
                return DateParseResult(iso_date=date(year, first, second).isoformat())
            except ValueError:
                return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")

        if 1 <= first <= 12 and 1 <= second <= 12:
            if first == second:
                try:
                    return DateParseResult(iso_date=date(year, first, second).isoformat())
                except ValueError:
                    return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")

            if preferred_order == "mdy":
                try:
                    return DateParseResult(iso_date=date(year, first, second).isoformat())
                except ValueError:
                    return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")
            if preferred_order == "dmy":
                try:
                    return DateParseResult(iso_date=date(year, second, first).isoformat())
                except ValueError:
                    return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")

            mdy_iso = date(year, first, second).isoformat()
            dmy_iso = date(year, second, first).isoformat()
            return DateParseResult(
                iso_date=None,
                ambiguous=True,
                error=(
                    f"Ambiguous day/month date {raw!r}: could be {mdy_iso} (MM/DD) "
                    f"or {dmy_iso} (DD/MM)."
                ),
            )

        return DateParseResult(iso_date=None, error=f"Invalid calendar date: {raw!r}")

    return DateParseResult(iso_date=None, error=f"Unparseable date format: {raw!r}")


def validate_rows(
    rows: Sequence[dict[str, str]],
    mapping: dict[CanonicalARField, str],
) -> ValidationResult:
    """Clean and validate AR CSV rows according to *mapping*, never dropping rows silently."""
    # Infer column-level slash/dash date conventions before validating individual rows.
    date_orders: dict[str, Optional[DateOrder]] = {}
    for date_field in ("invoice_date", "due_date"):
        csv_col = mapping.get(date_field)
        if csv_col:
            col_values = [str(row.get(csv_col, "") or "") for row in rows]
            date_orders[date_field] = infer_column_date_order(col_values)
        else:
            date_orders[date_field] = None

    clean_rows: list[dict[str, str]] = []
    issues: list[RowIssue] = []
    seen_invoices: dict[str, int] = {}
    bad_row_numbers: set[int] = set()

    for idx, raw_row in enumerate(rows):
        row_number = idx + 2  # CSV header is line 1; first data row is line 2.
        row_issues: list[RowIssue] = []
        cleaned: dict[str, str] = {field_name: "" for field_name in CANONICAL_AR_FIELDS}

        def get_cell(field_name: CanonicalARField) -> str:
            col = mapping.get(field_name)
            if not col:
                return ""
            return str(raw_row.get(col, "") or "").strip()

        # 1. Invoice number
        inv_raw = get_cell("invoice_number")
        if not inv_raw:
            row_issues.append(
                RowIssue(
                    row_number=row_number,
                    column="invoice_number",
                    issue_type="missing_required",
                    value=inv_raw,
                    message="Missing required invoice_number.",
                )
            )
        else:
            cleaned["invoice_number"] = inv_raw
            inv_key = inv_raw.upper()
            if inv_key in seen_invoices:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="invoice_number",
                        issue_type="duplicate_invoice",
                        value=inv_raw,
                        message=(
                            f"Duplicate invoice_number {inv_raw!r} "
                            f"(first seen on row {seen_invoices[inv_key]})."
                        ),
                    )
                )
            else:
                seen_invoices[inv_key] = row_number

        # 2. Customer name
        cust_raw = get_cell("customer_name")
        if not cust_raw:
            row_issues.append(
                RowIssue(
                    row_number=row_number,
                    column="customer_name",
                    issue_type="missing_required",
                    value=cust_raw,
                    message="Missing required customer_name.",
                )
            )
        else:
            cleaned["customer_name"] = cust_raw

        # 3. Customer email
        email_raw = get_cell("customer_email")
        if not email_raw:
            row_issues.append(
                RowIssue(
                    row_number=row_number,
                    column="customer_email",
                    issue_type="missing_required",
                    value=email_raw,
                    message="Missing required customer_email.",
                )
            )
        elif not is_valid_email(email_raw):
            row_issues.append(
                RowIssue(
                    row_number=row_number,
                    column="customer_email",
                    issue_type="invalid_email",
                    value=email_raw,
                    message=f"Invalid customer_email address: {email_raw!r}.",
                )
            )
        else:
            cleaned["customer_email"] = email_raw.lower()

        # 4. Invoice date (optional column, validated if present)
        inv_date_raw = get_cell("invoice_date")
        if inv_date_raw:
            inv_date_res = parse_date(inv_date_raw, preferred_order=date_orders["invoice_date"])
            if inv_date_res.ambiguous:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="invoice_date",
                        issue_type="ambiguous_date",
                        value=inv_date_raw,
                        message=inv_date_res.error or f"Ambiguous invoice_date: {inv_date_raw!r}.",
                    )
                )
            elif inv_date_res.iso_date is None:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="invoice_date",
                        issue_type="invalid_date",
                        value=inv_date_raw,
                        message=inv_date_res.error or f"Unparseable invoice_date: {inv_date_raw!r}.",
                    )
                )
            else:
                cleaned["invoice_date"] = inv_date_res.iso_date

        # 5. Due date (required)
        due_date_raw = get_cell("due_date")
        if not due_date_raw:
            row_issues.append(
                RowIssue(
                    row_number=row_number,
                    column="due_date",
                    issue_type="missing_required",
                    value=due_date_raw,
                    message="Missing required due_date.",
                )
            )
        else:
            due_date_res = parse_date(due_date_raw, preferred_order=date_orders["due_date"])
            if due_date_res.ambiguous:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="due_date",
                        issue_type="ambiguous_date",
                        value=due_date_raw,
                        message=due_date_res.error or f"Ambiguous due_date: {due_date_raw!r}.",
                    )
                )
            elif due_date_res.iso_date is None:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="due_date",
                        issue_type="invalid_date",
                        value=due_date_raw,
                        message=due_date_res.error or f"Unparseable due_date: {due_date_raw!r}.",
                    )
                )
            else:
                cleaned["due_date"] = due_date_res.iso_date

        # Cross-field date sanity check
        if cleaned["invoice_date"] and cleaned["due_date"]:
            if cleaned["due_date"] < cleaned["invoice_date"]:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="due_date",
                        issue_type="due_before_invoice",
                        value=due_date_raw,
                        message=(
                            f"due_date ({cleaned['due_date']}) is earlier than "
                            f"invoice_date ({cleaned['invoice_date']})."
                        ),
                    )
                )

        # 6. Amount due (required, must be non-negative)
        amt_raw = get_cell("amount_due")
        if not amt_raw:
            row_issues.append(
                RowIssue(
                    row_number=row_number,
                    column="amount_due",
                    issue_type="missing_required",
                    value=amt_raw,
                    message="Missing required amount_due.",
                )
            )
        else:
            money_res = parse_money(amt_raw)
            if money_res.amount is None:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="amount_due",
                        issue_type="invalid_amount",
                        value=amt_raw,
                        message=money_res.error or f"Unparseable amount_due: {amt_raw!r}.",
                    )
                )
            elif money_res.amount < 0:
                row_issues.append(
                    RowIssue(
                        row_number=row_number,
                        column="amount_due",
                        issue_type="negative_amount",
                        value=amt_raw,
                        message=f"Negative amount_due ({money_res.amount:.2f}) is not collectible.",
                    )
                )
            else:
                cleaned["amount_due"] = f"{money_res.amount:.2f}"

        # Ensure every required field was checked even if unmapped
        _ = REQUIRED_AR_FIELDS

        if row_issues:
            issues.extend(row_issues)
            bad_row_numbers.add(row_number)
        else:
            clean_rows.append(cleaned)

    report = DataReport(
        total_rows=len(rows),
        clean_rows=len(clean_rows),
        bad_rows=len(bad_row_numbers),
        issues=issues,
    )
    return ValidationResult(clean_rows=clean_rows, report=report)


def validate_csv_file(
    csv_path: Path | str,
    mapping: dict[CanonicalARField, str],
) -> ValidationResult:
    """Read an AR CSV file and validate all rows against *mapping*."""
    path = Path(csv_path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    return validate_rows(rows=rows, mapping=mapping)


def write_clean_csv(output_path: Path | str, clean_rows: Sequence[dict[str, str]]) -> None:
    """Write cleaned canonical AR rows to CSV."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CANONICAL_AR_FIELDS))
        writer.writeheader()
        for row in clean_rows:
            writer.writerow({field_name: row.get(field_name, "") for field_name in CANONICAL_AR_FIELDS})
