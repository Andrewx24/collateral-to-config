from collateral_to_config.mapping import map_columns
from collateral_to_config.validate import parse_amount, parse_date, read_csv, validate_rows
from tests.conftest import EXAMPLES

ACME_PROBLEMS = {
    5: "blank_invoice",
    10: "negative_amount",
    15: "unparseable_date",
    20: "duplicate_invoice",
    22: "bad_email",
    24: "ambiguous_date",
}
GLOBEX_PROBLEMS = {
    3: "blank_invoice",
    8: "negative_amount",
    12: "unparseable_date",
    16: "duplicate_invoice",
    19: "bad_email",
    23: "ambiguous_date",
}


def _report(name: str):
    headers, rows = read_csv(EXAMPLES / name / "ar_aging.csv")
    mapping = map_columns(headers, rows).mapping
    return validate_rows(rows, mapping)


def test_planted_problems_and_valid_row_count():
    for name, expected in (("acme", ACME_PROBLEMS), ("globex", GLOBEX_PROBLEMS)):
        report, clean = _report(name)
        found = {(issue.row, issue.problem) for issue in report.issues}
        for row, problem in expected.items():
            assert (row, problem) in found
        assert report.rows_total == 25
        assert report.rows_valid == 25 - len(expected)
        assert len(clean) == report.rows_valid


def test_valid_rows_are_normalized():
    _report_obj, clean = _report("acme")
    first = clean[0]
    assert first["invoice_number"] == "INV-1001"
    assert first["amount_due"] == "1234.50"
    assert first["invoice_date"] == "2026-11-15"
    assert first["due_date"] == "2026-12-15"
    assert first["customer_email"] == "ap@northwind.example"
    assert all(row["invoice_number"] != "" for row in clean)
    assert sum(1 for row in clean if row["invoice_number"] == "INV-1001") == 1


def test_amount_and_date_parsers():
    amount, problem = parse_amount("$(1,200.00)")
    assert amount is None and problem == "negative_amount"
    amount, problem = parse_amount("$1,234.50")
    assert problem is None and f"{amount:.2f}" == "1234.50"
    parsed, problem = parse_date("04/05/2026")
    assert problem == "ambiguous_date" and parsed is not None
    parsed, problem = parse_date("Dec 3 2026")
    assert problem is None and parsed.isoformat() == "2026-12-03"
    parsed, problem = parse_date("not-a-date")
    assert parsed is None and problem == "unparseable_date"
