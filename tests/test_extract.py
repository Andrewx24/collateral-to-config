import json

from collateral_to_config.extract import merge_extraction, request_extraction
from collateral_to_config.mapping import MappingResult
from collateral_to_config.pipeline import build_config
from collateral_to_config.playbook import extract_playbook
from collateral_to_config.schema import ReviewItem
from collateral_to_config.templates import Template, TemplateExtract
from tests.conftest import EXAMPLES


COURTESY = "Also email a courtesy note ten days prior to the due date using courtesy."


class Scripted:
    name = "scripted"

    def __init__(self, responses: list[str | None]) -> None:
        self.responses = list(responses)

    def complete(self, prompt: str) -> str | None:
        return self.responses.pop(0)


def _courtesy_payload() -> str:
    return json.dumps(
        {
            "payment_terms_days": {"value": 30, "confidence": 0.95, "source": "Payment terms: Net 30."},
            "escalation_contact": {
                "value": "escalate@acme.example",
                "confidence": 0.95,
                "source": "escalate@acme.example",
            },
            "dunning_steps": [
                {
                    "day_offset": -10,
                    "channel": "email",
                    "template_id": "courtesy",
                    "confidence": 0.91,
                    "source": COURTESY,
                }
            ],
        }
    )


def test_llm_adds_the_step_rules_sent_to_review():
    offline, _report = build_config(EXAMPLES / "acme")
    assert all(step.day_offset != -10 for step in offline.dunning_steps)
    assert any(item.proposed_value == COURTESY for item in offline.review_items)

    config, _report = build_config(EXAMPLES / "acme", provider=Scripted([_courtesy_payload()]))
    step = next(item for item in config.dunning_steps if item.day_offset == -10)
    assert step.channel == "email"
    assert step.template_id == "courtesy"
    assert step.source == "playbook.md:19"
    assert all(item.proposed_value != COURTESY for item in config.review_items)
    assert any("judgment" in (item.proposed_value or "") for item in config.review_items)


def test_invalid_json_retries_once_then_falls_back():
    playbook = extract_playbook(EXAMPLES / "acme" / "playbook.md")
    recovered = request_extraction(Scripted(["not json", _courtesy_payload()]), "prompt")
    assert recovered is not None
    assert recovered.dunning_steps[0].day_offset == -10

    assert request_extraction(Scripted(["nope", "still nope"]), "prompt") is None

    mapping = MappingResult(mapping={}, matches=[])
    templates = [
        TemplateExtract(template=Template(id="reminder", subject="Hi", body="Hi\n", variables=[]), review_items=[])
    ]
    reviews = [ReviewItem(field="playbook.unparsed", reason="keep", confidence=0.4, proposed_value=COURTESY)]
    merged, _templates, _mapping, kept = merge_extraction(
        playbook,
        templates,
        mapping,
        reviews,
        recovered,
        headers=[],
    )
    assert any(step.day_offset == -10 for step in merged.dunning_steps)
    assert all(item.proposed_value != COURTESY for item in kept)


def test_llm_can_fill_a_column_and_a_placeholder_the_rules_missed():
    from collateral_to_config.extract import LlmExtraction

    playbook = extract_playbook(EXAMPLES / "acme" / "playbook.md")
    mapping = MappingResult(mapping={"invoice_number": "Inv #"}, matches=[])
    template = Template(id="past_due", subject="Hi", body="Your [Loyalty Tier] is fine\n", variables=[])
    placeholder = ReviewItem(
        field="template.past_due.placeholder",
        reason="unknown",
        confidence=0.45,
        proposed_value="Loyalty Tier",
        source="templates/past_due.txt",
    )
    reviews = [
        ReviewItem(
            field="ar_field_mapping.amount_due",
            reason="No confident column for amount_due",
            confidence=0,
            source="ar_aging.csv:1",
        ),
        placeholder,
    ]
    llm = LlmExtraction.model_validate(
        {
            "columns": [{"header": "Bal Due", "field": "amount_due", "confidence": 0.92, "source": "Bal Due"}],
            "placeholders": [
                {"raw": "Loyalty Tier", "canonical": "customer_name", "confidence": 0.9, "source": ""}
            ],
        }
    )
    _playbook, templates, mapped, kept = merge_extraction(
        playbook,
        [TemplateExtract(template=template, review_items=[placeholder])],
        mapping,
        reviews,
        llm,
        headers=["Inv #", "Bal Due"],
    )
    assert mapped.mapping["amount_due"] == "Bal Due"
    assert "{{customer_name}}" in templates[0].template.body
    assert "customer_name" in templates[0].template.variables
    assert all(item.field != "ar_field_mapping.amount_due" for item in kept)
    assert all(item.proposed_value != "Loyalty Tier" for item in kept)


def test_low_confidence_does_not_replace_the_rule_value():
    playbook = extract_playbook(EXAMPLES / "acme" / "playbook.md")
    from collateral_to_config.extract import LlmExtraction

    llm = LlmExtraction.model_validate(
        {
            "payment_terms_days": {"value": 15, "confidence": 0.4, "source": "Payment terms: Net 30."},
            "dunning_steps": [
                {
                    "day_offset": -10,
                    "channel": "email",
                    "template_id": "courtesy",
                    "confidence": 0.5,
                    "source": COURTESY,
                }
            ],
        }
    )
    merged, _templates, _mapping, reviews = merge_extraction(
        playbook,
        [],
        MappingResult(mapping={}, matches=[]),
        list(playbook.review_items),
        llm,
        headers=[],
    )
    assert merged.payment_terms_days == 30
    assert all(step.day_offset != -10 for step in merged.dunning_steps)
    assert any(item.field == "payment_terms_days" for item in reviews)
    assert any(item.proposed_value == COURTESY for item in reviews)
