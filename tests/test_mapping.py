from collateral_to_config.mapping import map_columns
from collateral_to_config.schema import REQUIRED_AR_FIELDS
from collateral_to_config.validate import read_csv
from tests.conftest import EXAMPLES


def test_sample_csvs_map_every_canonical_field():
    expected = {
        "acme": {
            "invoice_number": "Inv #",
            "customer_name": "Cust Name",
            "customer_email": "Email",
            "invoice_date": "Inv Date",
            "due_date": "Due",
            "amount_due": "Bal Due",
        },
        "globex": {
            "invoice_number": "Invoice No",
            "customer_name": "Customer",
            "customer_email": "Cust Email",
            "invoice_date": "Bill Date",
            "due_date": "Due Date",
            "amount_due": "Open Amount",
        },
    }
    for name, columns in expected.items():
        headers, rows = read_csv(EXAMPLES / name / "ar_aging.csv")
        result = map_columns(headers, rows)
        assert result.mapping == columns
        assert result.review_items == []
        assert len(set(result.mapping.values())) == len(result.mapping)


def test_no_good_match_reviews_instead_of_crashing():
    result = map_columns(["Foo", "Bar", "Baz", "Qux"], [{"Foo": "x", "Bar": "y", "Baz": "z", "Qux": "w"}])
    assert result.mapping == {}
    reviewed = {item.field for item in result.review_items}
    for field in REQUIRED_AR_FIELDS:
        assert f"ar_field_mapping.{field}" in reviewed


def test_two_amount_headers_do_not_share_a_column():
    headers = ["Balance", "Open Amount", "Inv", "Customer", "Email", "Inv Date", "Due"]
    rows = [
        {
            "Balance": "$10.00",
            "Open Amount": "$12.00",
            "Inv": "INV-1",
            "Customer": "Northwind Goods",
            "Email": "ap@northwind.example",
            "Inv Date": "2026-12-01",
            "Due": "2026-12-31",
        }
    ]
    result = map_columns(headers, rows)
    assert list(result.mapping.values()).count("Balance") + list(result.mapping.values()).count("Open Amount") == 1
    assert result.mapping["amount_due"] in {"Balance", "Open Amount"}


def test_sniff_breaks_a_tie_toward_the_value_type():
    headers = ["Ref", "Code"]
    rows = [
        {"Ref": "ap@northwind.example", "Code": "INV-1001"},
        {"Ref": "billing@contoso.example", "Code": "INV-1002"},
    ]
    synonyms = {
        "invoice_number": ("ref", "code"),
        "customer_name": ("customer",),
        "customer_email": ("ref",),
        "invoice_date": ("invoice date",),
        "due_date": ("due",),
        "amount_due": ("amount",),
    }
    result = map_columns(headers, rows, synonyms=synonyms)
    assert result.mapping["customer_email"] == "Ref"
    assert result.mapping["invoice_number"] == "Code"
