"""Unit tests for playbook extraction (prose and table formats)."""

from __future__ import annotations

from pathlib import Path

from collateral_to_config.playbook import parse_playbook, parse_playbook_file

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_parse_acme_prose_playbook() -> None:
    res = parse_playbook_file(
        REPO_ROOT / "examples" / "acme" / "playbook.md",
        known_template_ids=["gentle_reminder", "first_overdue", "final_notice"],
    )

    assert res.company == "Acme Industrial Supply"
    assert res.payment_terms_days == 30
    assert res.escalation_contact == "ar-escalations@acme-industrial.example"

    steps = [(s.day_offset, s.channel, s.template_id) for s in res.dunning_steps]
    assert steps == [
        (-3, "email", "gentle_reminder"),
        (7, "email", "first_overdue"),
        (21, "call", None),
        (30, "email", "final_notice"),
        (45, "escalation", None),
    ]

    assert len(res.review_items) == 1
    assert res.review_items[0].field == "playbook.policy"
    assert "strategic enterprise accounts" in res.review_items[0].source


def test_parse_globex_table_playbook() -> None:
    res = parse_playbook_file(
        REPO_ROOT / "examples" / "globex" / "playbook.md",
        known_template_ids=["upcoming_due", "past_due_1", "demand_letter"],
    )

    assert res.company == "Globex Freight & Supply"
    assert res.payment_terms_days == 45
    assert res.escalation_contact == "collections-lead@globex-freight.example"

    steps = [(s.day_offset, s.channel, s.template_id) for s in res.dunning_steps]
    assert steps == [
        (-5, "email", "upcoming_due"),
        (1, "email", "past_due_1"),
        (14, "call", None),
        (30, "email", "demand_letter"),
        (60, "escalation", None),
    ]

    assert len(res.review_items) == 1
    assert res.review_items[0].field == "playbook.policy"
    assert "Pause outreach" in res.review_items[0].source


def test_missing_payment_terms_and_escalation_land_in_review() -> None:
    text = (
        "# Minimal Co\n\n"
        "- On due date: send `due_today` email.\n"
        "- Follow up with VIPs whenever sales says it is okay.\n"
    )
    res = parse_playbook(text)

    assert res.payment_terms_days is None
    assert res.escalation_contact is None
    assert [(s.day_offset, s.channel, s.template_id) for s in res.dunning_steps] == [
        (0, "email", "due_today")
    ]
    review_fields = {item.field for item in res.review_items}
    assert {"payment_terms_days", "escalation_contact", "playbook.policy"} <= review_fields


def test_conflicting_payment_terms_flagged_for_review() -> None:
    text = (
        "# Conflict Co\n\n"
        "Standard invoices are Net 30.\n"
        "Wholesale orders are due in 60 days.\n"
        "Escalation contact: escalations@conflict.example\n"
    )
    res = parse_playbook(text)
    assert res.payment_terms_days == 30
    assert any(item.field == "payment_terms_days" for item in res.review_items)
