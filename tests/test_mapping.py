"""Unit tests for CSV header -> canonical AR field mapping."""

from __future__ import annotations

from pathlib import Path

from collateral_to_config.mapping import (
    LOW_CONFIDENCE_THRESHOLD,
    map_csv_file,
    map_headers,
    normalize_header,
)
from collateral_to_config.schema import REQUIRED_AR_FIELDS

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_normalize_header_expands_abbreviations_and_camel_case() -> None:
    assert normalize_header("Inv #") == "invoice number"
    assert normalize_header("CustName") == "customer name"
    assert normalize_header("Bal_Due") == "balance due"
    assert normalize_header("AmtDue") == "amount due"


def test_map_acme_csv_correctly() -> None:
    result = map_csv_file(REPO_ROOT / "examples" / "acme" / "ar_aging.csv")

    assert result.mapping == {
        "invoice_number": "Inv #",
        "customer_name": "Cust Name",
        "customer_email": "Billing Email",
        "invoice_date": "Inv Date",
        "due_date": "Payment Due",
        "amount_due": "Bal Due",
    }
    assert result.unmapped_headers == ["Status"]
    assert result.review_items == []
    assert all(score >= LOW_CONFIDENCE_THRESHOLD for score in result.confidences.values())


def test_map_globex_csv_correctly() -> None:
    result = map_csv_file(REPO_ROOT / "examples" / "globex" / "ar_aging.csv")

    assert result.mapping == {
        "invoice_number": "Invoice Ref",
        "customer_name": "Account",
        "customer_email": "AP Contact",
        "invoice_date": "Issued On",
        "due_date": "Maturity Date",
        "amount_due": "Open Balance",
    }
    assert result.unmapped_headers == ["Region"]
    assert result.review_items == []
    assert all(score >= LOW_CONFIDENCE_THRESHOLD for score in result.confidences.values())


def test_unmatched_headers_produce_review_items_without_crashing() -> None:
    result = map_headers(
        headers=["Col_A", "Col_B", "Col_C", "Notes"],
        sample_rows=[
            {"Col_A": "foo", "Col_B": "bar", "Col_C": "baz", "Notes": "hello"},
        ],
    )

    reviewed_fields = {item.field for item in result.review_items}
    for req in REQUIRED_AR_FIELDS:
        assert f"ar_field_mapping.{req}" in reviewed_fields


def test_never_maps_two_fields_to_one_column() -> None:
    result = map_headers(
        headers=["Date", "Amount"],
        sample_rows=[
            {"Date": "2025-01-15", "Amount": "$100.00"},
            {"Date": "2025-02-15", "Amount": "$250.00"},
        ],
    )
    mapped_columns = list(result.mapping.values())
    assert len(mapped_columns) == len(set(mapped_columns))


def test_value_sniffing_breaks_ties_and_flags_low_confidence() -> None:
    result = map_headers(
        headers=["RefX", "Who", "ReachOut", "WhenDue", "Owed"],
        sample_rows=[
            {
                "RefX": "INV-01",
                "Who": "Northwind Corp",
                "ReachOut": "ap@northwind.example",
                "WhenDue": "2025-03-01",
                "Owed": "$500.00",
            },
            {
                "RefX": "INV-02",
                "Who": "Southwind LLC",
                "ReachOut": "billing@southwind.example",
                "WhenDue": "2025-03-15",
                "Owed": "$950.00",
            },
        ],
    )
    # Sniffing discovers email and money columns even with obscure header names,
    # while keeping confidence < 0.75 so they are flagged for human confirmation.
    assert result.mapping.get("customer_email") == "ReachOut"
    assert result.mapping.get("amount_due") == "Owed"
    assert any(item.field == "ar_field_mapping.customer_email" for item in result.review_items)
    assert any(item.field == "ar_field_mapping.amount_due" for item in result.review_items)
