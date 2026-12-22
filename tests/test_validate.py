"""Unit tests for AR CSV row cleaning and validation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from collateral_to_config.mapping import map_csv_file
from collateral_to_config.validate import (
    parse_date,
    parse_money,
    validate_csv_file,
    validate_rows,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_parse_money_formats() -> None:
    assert parse_money("$1,234.50").amount == Decimal("1234.50")
    assert parse_money("(1,200.00)").amount == Decimal("-1200.00")
    assert parse_money("($1,200.00)").amount == Decimal("-1200.00")
    assert parse_money("-$350.00").amount == Decimal("-350.00")
    assert parse_money("USD 920.50").amount == Decimal("920.50")
    assert parse_money("1,850.00").amount == Decimal("1850.00")
    assert parse_money("not-money").amount is None


def test_parse_date_formats_and_ambiguity() -> None:
    assert parse_date("2025-02-24").iso_date == "2025-02-24"
    assert parse_date("15-Jan-2025").iso_date == "2025-01-15"
    assert parse_date("Mar 18, 2025").iso_date == "2025-03-18"
    assert parse_date("02/14/2025").iso_date == "2025-02-14"
    assert parse_date("24/02/2025").iso_date == "2025-02-24"
    assert parse_date("04/04/2025").iso_date == "2025-04-04"

    amb = parse_date("04/05/2025")
    assert amb.ambiguous is True
    assert amb.iso_date is None

    disamb_mdy = parse_date("04/05/2025", preferred_order="mdy")
    assert disamb_mdy.ambiguous is False
    assert disamb_mdy.iso_date == "2025-04-05"

    bad = parse_date("next Tuesday")
    assert bad.iso_date is None
    assert bad.ambiguous is False


def test_validate_acme_csv_reports_all_planted_bad_rows() -> None:
    csv_path = REPO_ROOT / "examples" / "acme" / "ar_aging.csv"
    mapping_result = map_csv_file(csv_path)
    val = validate_csv_file(csv_path, mapping_result.mapping)

    assert val.report.total_rows == 10
    assert val.report.clean_rows == 5
    assert val.report.bad_rows == 5

    found = {(issue.row_number, issue.issue_type, issue.column) for issue in val.report.issues}
    assert found == {
        (4, "missing_required", "invoice_number"),
        (5, "negative_amount", "amount_due"),
        (6, "invalid_date", "due_date"),
        (7, "duplicate_invoice", "invoice_number"),
        (8, "invalid_email", "customer_email"),
    }

    # Verify normalized clean values
    first = val.clean_rows[0]
    assert first["invoice_number"] == "INV-1001"
    assert first["invoice_date"] == "2025-01-15"
    assert first["due_date"] == "2025-02-14"
    assert first["amount_due"] == "1234.50"


def test_validate_globex_csv_reports_all_planted_bad_rows() -> None:
    csv_path = REPO_ROOT / "examples" / "globex" / "ar_aging.csv"
    mapping_result = map_csv_file(csv_path)
    val = validate_csv_file(csv_path, mapping_result.mapping)

    assert val.report.total_rows == 9
    assert val.report.clean_rows == 4
    assert val.report.bad_rows == 5

    found = {(issue.row_number, issue.issue_type, issue.column) for issue in val.report.issues}
    assert found == {
        (4, "negative_amount", "amount_due"),
        (5, "missing_required", "invoice_number"),
        (6, "invalid_date", "due_date"),
        (7, "duplicate_invoice", "invoice_number"),
        (8, "ambiguous_date", "due_date"),
    }

    # Verify written dates and currency normalized cleanly
    by_inv = {r["invoice_number"]: r for r in val.clean_rows}
    assert by_inv["GLX-202"]["invoice_date"] == "2025-01-15"
    assert by_inv["GLX-202"]["due_date"] == "2025-03-01"
    assert by_inv["GLX-202"]["amount_due"] == "920.50"
    assert by_inv["GLX-207"]["invoice_date"] == "2025-02-01"
    assert by_inv["GLX-207"]["due_date"] == "2025-03-18"
    assert by_inv["GLX-207"]["amount_due"] == "5125.00"


def test_never_drops_rows_silently_when_columns_contradict() -> None:
    rows = [
        {
            "inv": "A1",
            "name": "Alpha Co",
            "email": "a@alpha.example",
            "due": "01/15/2025",
            "amt": "$100.00",
        },
        {
            "inv": "A2",
            "name": "Beta Co",
            "email": "b@beta.example",
            "due": "15/02/2025",
            "amt": "$200.00",
        },
        {
            "inv": "A3",
            "name": "Gamma Co",
            "email": "g@gamma.example",
            "due": "03/04/2025",
            "amt": "$300.00",
        },
    ]
    mapping = {
        "invoice_number": "inv",
        "customer_name": "name",
        "customer_email": "email",
        "due_date": "due",
        "amount_due": "amt",
    }
    val = validate_rows(rows, mapping)
    # Contradictory MDY and DMY rows mean 03/04/2025 must be flagged as ambiguous.
    assert val.report.total_rows == 3
    assert val.report.clean_rows == 2
    assert val.report.bad_rows == 1
    assert val.report.issues[0].issue_type == "ambiguous_date"
    assert val.report.issues[0].row_number == 4
