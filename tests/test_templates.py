"""Unit tests for template extraction and placeholder normalization."""

from __future__ import annotations

from pathlib import Path

from collateral_to_config.templates import extract_template, extract_templates_dir

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_extract_acme_templates() -> None:
    res = extract_templates_dir(REPO_ROOT / "examples" / "acme" / "templates")

    assert res.review_items == []
    by_id = {tpl.id: tpl for tpl in res.templates}
    assert set(by_id.keys()) == {"gentle_reminder", "first_overdue", "final_notice"}

    gentle = by_id["gentle_reminder"]
    assert gentle.subject == "Friendly reminder: Invoice {{invoice_number}} is due on {{due_date}}"
    assert "{{customer_name}}" in gentle.body
    assert "{{amount_due}}" in gentle.body
    assert set(gentle.variables) == {
        "invoice_number",
        "due_date",
        "customer_name",
        "amount_due",
        "payment_link",
        "sender_name",
    }

    overdue = by_id["first_overdue"]
    assert overdue.subject == (
        "Action needed: Invoice {{invoice_number}} is {{days_past_due}} days past due"
    )
    assert set(overdue.variables) == {
        "invoice_number",
        "days_past_due",
        "customer_name",
        "amount_due",
        "due_date",
        "payment_link",
        "sender_name",
    }

    final = by_id["final_notice"]
    assert final.subject == "Final notice for Invoice {{invoice_number}} ({{amount_due}})"
    assert "{{payment_link}}" in final.body
    assert "{{sender_name}}" in final.body


def test_extract_globex_templates() -> None:
    res = extract_templates_dir(REPO_ROOT / "examples" / "globex" / "templates")

    assert res.review_items == []
    by_id = {tpl.id: tpl for tpl in res.templates}
    assert set(by_id.keys()) == {"upcoming_due", "past_due_1", "demand_letter"}

    upcoming = by_id["upcoming_due"]
    assert upcoming.subject == "Upcoming payment for {{invoice_number}} (Due {{due_date}})"
    assert "{{customer_name}}" in upcoming.body
    assert "{{amount_due}}" in upcoming.body
    assert "{{payment_link}}" in upcoming.body
    assert "{{sender_name}}" in upcoming.body

    demand = by_id["demand_letter"]
    assert demand.subject == "Urgent: Overdue Balance {{amount_due}} on {{invoice_number}}"
    assert set(demand.variables) == {
        "amount_due",
        "invoice_number",
        "customer_name",
        "days_past_due",
        "payment_link",
        "sender_name",
    }


def test_unknown_placeholders_become_review_items_without_breaking_schema() -> None:
    raw = (
        "Subject: Invoice [Inv #] for [PO Number]\n\n"
        "Hi {{ customer_name }},\n"
        "Please reference PO [PO Number] and contact {{account_manager_phone}}.\n"
    )
    tpl, reviews, unknowns = extract_template(raw, template_id="custom_notice")

    assert tpl.subject == "Invoice {{invoice_number}} for [PO Number]"
    assert "{{customer_name}}" in tpl.body
    assert tpl.variables == ["invoice_number", "customer_name"]

    assert len(unknowns) == 2
    assert len(reviews) == 2
    assert {r.proposed_value for r in reviews} == {"[PO Number]", "{{account_manager_phone}}"}
    assert all(r.field == "templates.custom_notice.placeholder" for r in reviews)
    assert all("custom_notice.txt:" in r.source for r in reviews)


def test_missing_subject_line_flags_review() -> None:
    raw = "Hi {{ customer_name }}, please pay {{ amount_due }}.\n"
    tpl, reviews, _ = extract_template(raw, template_id="no_subject")
    assert tpl.subject == ""
    assert any(r.field == "templates.no_subject.subject" for r in reviews)
