import pytest
from pydantic import ValidationError

from collateral_to_config.schema import AccountConfig, DunningStep, ReviewItem, Template


def _config(**overrides) -> AccountConfig:
    payload = {
        "company": "Acme Industrial Supply",
        "payment_terms_days": 30,
        "escalation_contact": "escalate@acme.example",
        "dunning_steps": [
            {"day_offset": 7, "channel": "email", "template_id": "past_due"},
            {"day_offset": -3, "channel": "email", "template_id": "reminder"},
        ],
        "templates": [
            {
                "id": "reminder",
                "subject": "Hello",
                "body": "Hi {{customer_name}}\n",
                "variables": ["customer_name"],
            }
        ],
        "ar_field_mapping": {"invoice_number": "Inv #", "amount_due": "Bal Due"},
        "review_items": [],
    }
    payload.update(overrides)
    return AccountConfig.model_validate(payload)


def test_valid_config_sorts_dunning_steps():
    config = _config()
    assert [step.day_offset for step in config.dunning_steps] == [-3, 7]
    assert config.escalation_contact == "escalate@acme.example"


def test_unknown_template_variable_fails():
    with pytest.raises(ValidationError):
        Template(id="reminder", subject="Hi", body="Hi\n", variables=["loyalty_tier"])


def test_unknown_variable_nested_in_config_fails():
    with pytest.raises(ValidationError):
        _config(
            templates=[
                {
                    "id": "reminder",
                    "subject": "Hi",
                    "body": "Hi\n",
                    "variables": ["not_a_variable"],
                }
            ]
        )


def test_bad_escalation_email_fails():
    with pytest.raises(ValidationError):
        _config(escalation_contact="collections-lead")


def test_shared_column_fails():
    with pytest.raises(ValidationError):
        _config(ar_field_mapping={"invoice_number": "Inv #", "customer_name": "Inv #"})


def test_review_confidence_bounds():
    ReviewItem(field="company", reason="check", confidence=0)
    ReviewItem(field="company", reason="check", confidence=1)
    with pytest.raises(ValidationError):
        ReviewItem(field="company", reason="check", confidence=1.2)


def test_channel_must_be_known():
    with pytest.raises(ValidationError):
        DunningStep(day_offset=1, channel="fax")
