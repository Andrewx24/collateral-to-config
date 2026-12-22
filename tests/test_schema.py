"""Unit tests for Pydantic v2 schema models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from collateral_to_config.schema import (
    AccountConfig,
    DataReport,
    DunningStep,
    ReviewItem,
    RowIssue,
    Template,
    is_valid_email,
)


def test_valid_account_config_passes_and_sorts_dunning_steps() -> None:
    cfg = AccountConfig(
        company="Acme Industrial Supply",
        payment_terms_days=30,
        escalation_contact="ar-escalations@acme.example",
        dunning_steps=[
            DunningStep(day_offset=30, channel="escalation", note="Escalate to AR lead"),
            DunningStep(day_offset=-3, channel="email", template_id="gentle_reminder"),
            DunningStep(day_offset=7, channel="email", template_id="first_overdue"),
            DunningStep(day_offset=14, channel="call", note="Call AP contact"),
        ],
        templates=[
            Template(
                id="gentle_reminder",
                subject="Upcoming invoice {{invoice_number}}",
                body="Hi {{customer_name}}, {{amount_due}} is due {{due_date}}.",
                variables=["customer_name", "invoice_number", "amount_due", "due_date", "due_date"],
            )
        ],
        ar_field_mapping={
            "invoice_number": "Inv #",
            "customer_name": "Cust Name",
            "customer_email": "Email",
            "invoice_date": "Inv Date",
            "due_date": "Due Date",
            "amount_due": "Bal Due",
        },
        review_items=[
            ReviewItem(
                field="playbook.policy",
                proposed_value=None,
                reason="Ambiguous hold rule",
                confidence=0.35,
                source="playbook.md: Hold off for enterprise accounts.",
            )
        ],
    )

    assert [step.day_offset for step in cfg.dunning_steps] == [-3, 7, 14, 30]
    assert cfg.templates[0].variables == [
        "customer_name",
        "invoice_number",
        "amount_due",
        "due_date",
    ]


def test_unknown_template_variable_fails_validation() -> None:
    with pytest.raises(ValidationError):
        Template(
            id="bad_template",
            subject="Hello",
            body="Your PO {{po_number}} is due.",
            variables=["po_number"],  # type: ignore[list-item]
        )


@pytest.mark.parametrize(
    "bad_email",
    [
        "",
        "   ",
        "not-an-email",
        "missing-domain@",
        "@missing-local.example",
        "no-tld@localhost",
        "has space@acme.example",
        "double..dot@acme.example",
    ],
)
def test_bad_escalation_email_fails_validation(bad_email: str) -> None:
    assert not is_valid_email(bad_email)
    with pytest.raises(ValidationError):
        AccountConfig(company="Acme", escalation_contact=bad_email)


def test_duplicate_ar_column_mapping_fails_validation() -> None:
    with pytest.raises(ValidationError):
        AccountConfig(
            company="Acme",
            ar_field_mapping={
                "invoice_number": "Col A",
                "customer_name": "Col A",
            },
        )


def test_review_item_confidence_bounds() -> None:
    with pytest.raises(ValidationError):
        ReviewItem(
            field="payment_terms_days",
            proposed_value=30,
            reason="Out of range",
            confidence=1.5,
            source="playbook.md:1",
        )
    with pytest.raises(ValidationError):
        ReviewItem(
            field="payment_terms_days",
            proposed_value=30,
            reason="Out of range",
            confidence=-0.1,
            source="playbook.md:1",
        )


def test_invalid_dunning_channel_fails_validation() -> None:
    with pytest.raises(ValidationError):
        DunningStep(day_offset=7, channel="sms")  # type: ignore[arg-type]


def test_data_report_row_accounting() -> None:
    report = DataReport(
        total_rows=10,
        clean_rows=7,
        bad_rows=3,
        issues=[
            RowIssue(
                row_number=4,
                column="amount_due",
                issue_type="negative_amount",
                value="-$50.00",
                message="Amount due cannot be negative.",
            )
        ],
    )
    assert report.total_rows == 10

    with pytest.raises(ValidationError):
        DataReport(total_rows=10, clean_rows=6, bad_rows=3)
