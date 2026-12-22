"""Tests for schema-checked LLM fallback extraction across mapping, templates, and playbook."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest

from collateral_to_config.llm import Provider, RuleBasedProvider
from collateral_to_config.mapping import map_headers
from collateral_to_config.pipeline import build_config
from collateral_to_config.playbook import parse_playbook
from collateral_to_config.templates import extract_template

REPO_ROOT = Path(__file__).resolve().parent.parent


class SequenceProvider(Provider):
    """Test double returning predetermined JSON responses and recording prompts."""

    name = "sequence_fake"

    def __init__(self, responses: list[Optional[dict[str, Any]]]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        self.calls.append((task, text))
        if not self._responses:
            return None
        return self._responses.pop(0)


def test_header_mapping_llm_accepts_high_confidence_and_rejects_low_confidence() -> None:
    provider = SequenceProvider(
        [
            {
                "mappings": [
                    {
                        "field": "invoice_number",
                        "column": "CodeZ",
                        "confidence": 0.92,
                        "source": "CodeZ",
                    },
                    {
                        "field": "customer_name",
                        "column": "OrgTitle",
                        "confidence": 0.65,
                        "source": "OrgTitle",
                    },
                ]
            }
        ]
    )

    res = map_headers(
        headers=["CodeZ", "OrgTitle", "Billing Email", "Due Date", "Amount Due"],
        sample_rows=None,
        provider=provider,
    )

    assert len(provider.calls) == 1
    assert res.mapping["invoice_number"] == "CodeZ"
    assert res.confidences["invoice_number"] == 0.92
    # Low-confidence (< 0.8) LLM mapping is NOT applied; stays in review_items
    assert "customer_name" not in res.mapping
    assert any(
        item.field == "ar_field_mapping.customer_name" and item.proposed_value == "OrgTitle"
        for item in res.review_items
    )


def test_header_mapping_llm_never_maps_two_fields_to_one_column() -> None:
    provider = SequenceProvider(
        [
            {
                "mappings": [
                    {
                        "field": "invoice_number",
                        "column": "CodeZ",
                        "confidence": 0.95,
                        "source": "CodeZ",
                    },
                    {
                        "field": "customer_name",
                        "column": "CodeZ",
                        "confidence": 0.91,
                        "source": "CodeZ",
                    },
                ]
            }
        ]
    )
    res = map_headers(
        headers=["CodeZ", "Billing Email", "Due Date", "Amount Due"],
        sample_rows=[
            {
                "CodeZ": "INV-1",
                "Billing Email": "ap@bluesky.example",
                "Due Date": "2025-03-01",
                "Amount Due": "$500.00",
            }
        ],
        provider=provider,
    )
    cols = list(res.mapping.values())
    assert len(cols) == len(set(cols))
    assert res.mapping["invoice_number"] == "CodeZ"
    assert "customer_name" not in res.mapping


def test_template_placeholder_llm_validation_retry_once_then_accepts() -> None:
    # First response fails Pydantic validation (invalid variable name "bad_var");
    # retry prompt includes validation error and second response succeeds.
    provider = SequenceProvider(
        [
            {
                "mappings": [
                    {
                        "placeholder": "{{remit_url}}",
                        "variable": "bad_var",
                        "confidence": 0.95,
                        "source": "Click {{remit_url}}",
                    }
                ]
            },
            {
                "mappings": [
                    {
                        "placeholder": "{{remit_url}}",
                        "variable": "payment_link",
                        "confidence": 0.91,
                        "source": "Click {{remit_url}}",
                    }
                ]
            },
        ]
    )

    raw = "Subject: Invoice {{ invoice_number }}\n\nHi {{ customer_name }}, pay at {{remit_url}}."
    tpl, reviews, _ = extract_template(raw, template_id="notice", provider=provider)

    assert len(provider.calls) == 2
    assert "failed validation" in provider.calls[1][1]
    assert "{{payment_link}}" in tpl.body
    assert "payment_link" in tpl.variables
    assert reviews == []


def test_template_placeholder_llm_retry_failure_falls_back_to_rules() -> None:
    # Both initial response and retry are invalid -> fall back cleanly to rule output.
    provider = SequenceProvider(
        [
            {"mappings": [{"placeholder": "{{foo}}", "variable": "nope", "confidence": 0.9, "source": "x"}]},
            {"mappings": [{"placeholder": "{{foo}}", "variable": "still_nope", "confidence": 0.9, "source": "x"}]},
        ]
    )
    raw = "Subject: Hello\n\nRef {{foo}}."
    tpl, reviews, _ = extract_template(raw, template_id="notice", provider=provider)

    assert len(provider.calls) == 2
    assert "{{foo}}" in tpl.body
    assert tpl.variables == []
    assert len(reviews) == 1
    assert reviews[0].proposed_value == "{{foo}}"


def test_playbook_llm_fills_missing_fields_and_respects_confidence_gate() -> None:
    provider = SequenceProvider(
        [
            {
                "payment_terms_days": {
                    "value": 30,
                    "confidence": 0.90,
                    "source": "Invoices settle a month after issue.",
                },
                "escalation_contact": {
                    "value": "boss@sample-co.example",
                    "confidence": 0.55,
                    "source": "Loop in boss@sample-co.example if needed.",
                },
                "dunning_steps": [
                    {
                        "day_offset": 10,
                        "channel": "call",
                        "template_id": None,
                        "note": "Check in ten days after due date",
                        "confidence": 0.88,
                        "source": "- Reach out roughly ten days after due date by phone.",
                    }
                ],
            }
        ]
    )

    text = (
        "# Sample Co\n\n"
        "Invoices settle a month after issue.\n"
        "- Reach out roughly ten days after due date by phone.\n"
    )
    res = parse_playbook(text, provider=provider)

    assert res.payment_terms_days == 30
    # Confidence 0.55 < 0.8 -> keep rule value (None) and keep review item with proposal
    assert res.escalation_contact is None
    assert any(
        r.field == "escalation_contact" and r.proposed_value == "boss@sample-co.example"
        for r in res.review_items
    )
    assert [(s.day_offset, s.channel) for s in res.dunning_steps] == [(10, "call")]


def test_no_api_key_output_is_identical_to_rule_based_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    for customer in ("acme", "globex"):
        folder = REPO_ROOT / "examples" / customer
        cfg_default, rep_default = build_config(folder)
        cfg_rule, rep_rule = build_config(folder, provider=RuleBasedProvider())

        assert cfg_default.model_dump_json() == cfg_rule.model_dump_json()
        assert rep_default.model_dump_json() == rep_rule.model_dump_json()
