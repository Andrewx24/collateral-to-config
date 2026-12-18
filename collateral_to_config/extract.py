"""LLM extraction for the cases the rules miss.

The prompt asks for JSON with a confidence and a source line on every field.
The response is validated. One retry includes the validation error. If that
still fails, the rule-based result stands. A value is kept only when its
confidence is at least 0.8 and it validates. Otherwise the rule value stays
and a review item is added.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from collateral_to_config.llm import Provider, RuleBasedProvider
from collateral_to_config.mapping import MappingResult
from collateral_to_config.playbook import PlaybookExtract
from collateral_to_config.schema import (
    CANONICAL_AR_FIELDS,
    CANONICAL_VARIABLES,
    DunningStep,
    ReviewItem,
    Template,
    is_email,
)
from collateral_to_config.templates import TemplateExtract

CONFIDENCE_OK = 0.8


class Guess(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: str | int | float | None = None
    confidence: float = 0
    source: str = ""


class StepGuess(BaseModel):
    model_config = ConfigDict(extra="ignore")

    day_offset: int
    channel: str
    template_id: str | None = None
    confidence: float = 0
    source: str = ""


class PlaceholderGuess(BaseModel):
    model_config = ConfigDict(extra="ignore")

    raw: str
    canonical: str
    confidence: float = 0
    source: str = ""


class ColumnGuess(BaseModel):
    model_config = ConfigDict(extra="ignore")

    header: str
    field: str
    confidence: float = 0
    source: str = ""


class LlmExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    payment_terms_days: Guess | None = None
    escalation_contact: Guess | None = None
    dunning_steps: list[StepGuess] = []
    placeholders: list[PlaceholderGuess] = []
    columns: list[ColumnGuess] = []


def parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("response did not contain a JSON object")
    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"response was not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("response JSON was not an object")
    return payload


def _validate_payload(text: str) -> LlmExtraction:
    return LlmExtraction.model_validate(parse_json_object(text))


def request_extraction(provider: Provider, prompt: str) -> LlmExtraction | None:
    """Call the provider. Retry once with the validation error, then give up."""

    first = provider.complete(prompt)
    if not first:
        return None
    try:
        return _validate_payload(first)
    except (ValueError, ValidationError) as exc:
        error = str(exc)
    second_prompt = (
        prompt
        + "\n\nThe previous JSON failed validation:\n"
        + error
        + "\nReturn only corrected JSON."
    )
    second = provider.complete(second_prompt)
    if not second:
        return None
    try:
        return _validate_payload(second)
    except (ValueError, ValidationError):
        return None


def _locate(filename: str, lines: list[str], quote: str) -> str:
    needle = quote.strip().strip('"')
    if not needle:
        return filename
    for index, line in enumerate(lines, start=1):
        if needle in line:
            return f"{filename}:{index}"
    return filename


def _terms_value(guess: Guess | None) -> int | None:
    if guess is None or guess.value is None:
        return None
    try:
        number = int(guess.value)
    except (TypeError, ValueError):
        return None
    if 1 <= number <= 365:
        return number
    return None


def _reviewed(items: list[ReviewItem], source_line: str) -> bool:
    needle = source_line.strip()
    return any((item.proposed_value or "").strip() == needle or (item.source or "") == needle for item in items)


def _drop_resolved(items: list[ReviewItem], accepted_lines: set[str], accepted_sources: set[str]) -> list[ReviewItem]:
    kept: list[ReviewItem] = []
    for item in items:
        proposed = (item.proposed_value or "").strip()
        if proposed and proposed in accepted_lines:
            continue
        if item.source and item.source in accepted_sources:
            continue
        kept.append(item)
    return kept


def _rewrite_placeholder(template: Template, raw: str, canonical: str) -> Template:
    pattern = re.compile(
        r"\{\{\s*" + re.escape(raw) + r"\s*\}\}"
        + r"|\[\s*" + re.escape(raw) + r"\s*\]"
        + r"|\{\s*" + re.escape(raw) + r"\s*\}",
        re.IGNORECASE,
    )
    replacement = "{{" + canonical + "}}"
    variables = sorted(set(template.variables) | {canonical})
    return template.model_copy(
        update={
            "subject": pattern.sub(replacement, template.subject),
            "body": pattern.sub(replacement, template.body),
            "variables": variables,
        }
    )


def merge_extraction(
    playbook: PlaybookExtract,
    templates: list[TemplateExtract],
    mapping: MappingResult,
    reviews: list[ReviewItem],
    llm: LlmExtraction,
    headers: list[str],
) -> tuple[PlaybookExtract, list[TemplateExtract], MappingResult, list[ReviewItem]]:
    """Prefer an LLM value only when confidence >= 0.8 and the value validates."""

    terms = playbook.payment_terms_days
    escalation = playbook.escalation_contact
    sources = dict(playbook.field_sources)
    steps = [step.model_copy() for step in playbook.dunning_steps]
    merged_reviews = list(reviews)
    accepted_lines: set[str] = set()
    accepted_sources: set[str] = set()

    guessed_terms = _terms_value(llm.payment_terms_days)
    if llm.payment_terms_days and llm.payment_terms_days.confidence >= CONFIDENCE_OK and guessed_terms:
        terms = guessed_terms
        sources["payment_terms_days"] = _locate(
            playbook.filename, playbook.lines, llm.payment_terms_days.source
        )
    elif (
        llm.payment_terms_days
        and guessed_terms
        and guessed_terms != playbook.payment_terms_days
        and not _reviewed(merged_reviews, llm.payment_terms_days.source)
    ):
        merged_reviews.append(
            ReviewItem(
                field="payment_terms_days",
                reason="LLM payment terms disagreed with the rules and confidence was below 0.8",
                confidence=llm.payment_terms_days.confidence,
                proposed_value=str(guessed_terms),
                source=_locate(playbook.filename, playbook.lines, llm.payment_terms_days.source),
            )
        )

    if llm.escalation_contact and llm.escalation_contact.value is not None:
        email = str(llm.escalation_contact.value).strip()
        source = _locate(playbook.filename, playbook.lines, llm.escalation_contact.source)
        if llm.escalation_contact.confidence >= CONFIDENCE_OK and is_email(email):
            escalation = email
            sources["escalation_contact"] = source
        elif email != (playbook.escalation_contact or "") and not _reviewed(merged_reviews, email):
            merged_reviews.append(
                ReviewItem(
                    field="escalation_contact",
                    reason="LLM escalation contact was low confidence or failed the email check",
                    confidence=llm.escalation_contact.confidence,
                    proposed_value=email,
                    source=source,
                )
            )

    for guess in llm.dunning_steps:
        quote = guess.source.strip()
        located = _locate(playbook.filename, playbook.lines, quote)
        same = next((step for step in steps if step.day_offset == guess.day_offset), None)
        valid_channel = guess.channel in {"email", "call", "escalation"}
        if guess.confidence >= CONFIDENCE_OK and valid_channel:
            step = DunningStep(
                day_offset=guess.day_offset,
                channel=guess.channel,
                template_id=(guess.template_id or None),
                source=located,
            )
            if same is None:
                steps.append(step)
            elif (same.channel, same.template_id) != (step.channel, step.template_id):
                steps = [item for item in steps if item.day_offset != guess.day_offset]
                steps.append(step)
            if quote:
                accepted_lines.add(quote)
            accepted_sources.add(located)
            sources[f"dunning_steps.{guess.day_offset}"] = located
            continue
        if same is None and quote and not _reviewed(merged_reviews, quote):
            merged_reviews.append(
                ReviewItem(
                    field="playbook.unparsed",
                    reason=f'LLM dunning step was below 0.8 confidence: "{quote}"',
                    confidence=guess.confidence,
                    proposed_value=quote,
                    source=located,
                )
            )

    merged_reviews = _drop_resolved(merged_reviews, accepted_lines, accepted_sources)

    updated_templates: list[TemplateExtract] = []
    for extracted in templates:
        template = extracted.template
        for guess in llm.placeholders:
            canonical = guess.canonical.strip()
            if guess.confidence < CONFIDENCE_OK or canonical not in CANONICAL_VARIABLES:
                continue
            template = _rewrite_placeholder(template, guess.raw.strip(), canonical)
            merged_reviews = [
                item
                for item in merged_reviews
                if not (
                    item.field == f"template.{template.id}.placeholder"
                    and (item.proposed_value or "").strip().lower() == guess.raw.strip().lower()
                )
            ]
        updated_templates.append(TemplateExtract(template=template, review_items=extracted.review_items))

    updated_mapping = dict(mapping.mapping)
    used = set(updated_mapping.values())
    for guess in llm.columns:
        if guess.confidence < CONFIDENCE_OK or guess.field not in CANONICAL_AR_FIELDS:
            continue
        if guess.header not in headers or guess.header in used and updated_mapping.get(guess.field) != guess.header:
            continue
        previous = updated_mapping.get(guess.field)
        if previous and previous != guess.header:
            used.discard(previous)
        updated_mapping[guess.field] = guess.header
        used.add(guess.header)
        merged_reviews = [
            item for item in merged_reviews if item.field != f"ar_field_mapping.{guess.field}"
        ]

    merged = PlaybookExtract(
        company=playbook.company,
        payment_terms_days=terms,
        escalation_contact=escalation,
        dunning_steps=steps,
        review_items=playbook.review_items,
        field_sources=sources,
        lines=playbook.lines,
        filename=playbook.filename,
    )
    return merged, updated_templates, MappingResult(mapping=updated_mapping, matches=mapping.matches), merged_reviews


def build_prompt(playbook_text: str, template_text: str, headers: list[str]) -> str:
    fields = ", ".join(sorted(CANONICAL_VARIABLES))
    columns = ", ".join(CANONICAL_AR_FIELDS)
    return (
        "Extract a collections account config from the collateral below.\n"
        "Return only JSON with this shape:\n"
        "{\n"
        '  "payment_terms_days": {"value": 30, "confidence": 0.0, "source": "exact source line"},\n'
        '  "escalation_contact": {"value": "name@example.com", "confidence": 0.0, "source": "exact source line"},\n'
        '  "dunning_steps": [{"day_offset": -3, "channel": "email", "template_id": "reminder", '
        '"confidence": 0.0, "source": "exact source line"}],\n'
        '  "placeholders": [{"raw": "Loyalty Tier", "canonical": "customer_name", "confidence": 0.0, "source": ""}],\n'
        '  "columns": [{"header": "Inv #", "field": "invoice_number", "confidence": 0.0, "source": ""}]\n'
        "}\n"
        f"channel is email, call, or escalation. day_offset is negative before the due date.\n"
        f"canonical placeholder names: {fields}.\n"
        f"canonical columns: {columns}.\n"
        "Quote the source line exactly. Use confidence 0 to 1.\n\n"
        f"Headers: {headers}\n\n"
        f"Playbook:\n{playbook_text}\n\n"
        f"Templates:\n{template_text}\n"
    )


def apply_llm(
    provider: Provider,
    playbook: PlaybookExtract,
    templates: list[TemplateExtract],
    mapping: MappingResult,
    reviews: list[ReviewItem],
    headers: list[str],
    playbook_text: str,
) -> tuple[PlaybookExtract, list[TemplateExtract], MappingResult, list[ReviewItem]]:
    if isinstance(provider, RuleBasedProvider):
        return playbook, templates, mapping, reviews
    template_text = "\n\n".join(
        f"--- {item.template.id} ---\nSubject: {item.template.subject}\n{item.template.body}"
        for item in templates
    )
    prompt = build_prompt(playbook_text, template_text, headers)
    extracted = request_extraction(provider, prompt)
    if extracted is None:
        return playbook, templates, mapping, reviews
    return merge_extraction(playbook, templates, mapping, reviews, extracted, headers)
