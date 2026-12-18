from collateral_to_config.playbook import extract_playbook
from collateral_to_config.templates import extract_template, render_template
from tests.conftest import EXAMPLES


def test_sample_templates_rewrite_and_render():
    reminder = extract_template(EXAMPLES / "acme" / "templates" / "reminder.txt")
    assert reminder.template.variables == ["amount_due", "customer_name", "due_date"]
    assert "{{customer_name}}" in reminder.template.body
    rendered = render_template(
        reminder.template.body,
        {"customer_name": "Ada", "amount_due": "10.00", "due_date": "2026-12-15"},
    )
    assert "Ada" in rendered and "10.00" in rendered

    due = extract_template(EXAMPLES / "acme" / "templates" / "due_notice.txt")
    assert due.template.variables == ["customer_name", "invoice_number", "payment_link"]
    assert due.review_items == []

    past_due = extract_template(EXAMPLES / "acme" / "templates" / "past_due.txt")
    assert "loyalty_tier" not in past_due.template.variables
    assert past_due.review_items[0].proposed_value == "Loyalty Tier"
    assert "[Loyalty Tier]" in past_due.template.body

    globex = extract_template(EXAMPLES / "globex" / "templates" / "escalate.txt")
    assert globex.template.id == "escalate"
    assert "customer_name" in globex.template.variables
    assert "sender_name" in globex.template.variables
    assert any(item.proposed_value == "Billing Code" for item in globex.review_items)


def test_both_playbooks_extract_and_hold_back_the_ambiguous_line():
    acme = extract_playbook(EXAMPLES / "acme" / "playbook.md")
    assert acme.company == "Acme Industrial Supply"
    assert acme.payment_terms_days == 30
    assert acme.escalation_contact == "escalate@acme.example"
    assert [(step.day_offset, step.channel, step.template_id) for step in acme.dunning_steps] == [
        (-3, "email", "reminder"),
        (0, "email", "due_notice"),
        (7, "email", "past_due"),
        (14, "call", None),
        (30, "escalation", None),
    ]
    assert any("judgment" in (item.proposed_value or "") for item in acme.review_items)
    assert any("ten days prior" in (item.proposed_value or "") for item in acme.review_items)
    assert all(step.day_offset != -10 for step in acme.dunning_steps)

    globex = extract_playbook(EXAMPLES / "globex" / "playbook.md")
    assert globex.company == "Globex Robotics"
    assert globex.payment_terms_days == 45
    assert globex.escalation_contact == "ar-lead@globex.example"
    assert [(step.day_offset, step.channel, step.template_id) for step in globex.dunning_steps] == [
        (-5, "email", "reminder"),
        (7, "email", "past_due"),
        (14, "call", None),
        (30, "escalation", None),
    ]
    assert any("discretion" in (item.proposed_value or "") for item in globex.review_items)


def test_due_in_phrase(tmp_path):
    path = tmp_path / "playbook.md"
    path.write_text(
        "Company: Sample Co\n\ndue in 21 days\n\nEscalation contact: lead@sample.example\n",
        encoding="utf-8",
    )
    extracted = extract_playbook(path)
    assert extracted.payment_terms_days == 21
    assert extracted.escalation_contact == "lead@sample.example"
