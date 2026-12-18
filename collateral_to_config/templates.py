"""Read dunning templates and rewrite placeholders to canonical variables.

Placeholders may be `{{ customer_name }}`, `[Customer Name]`, or `{InvoiceNo}`.
Known names are rewritten as `{{customer_name}}`. An unknown placeholder becomes
a review item and is left in place, so the template still validates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from collateral_to_config.schema import CANONICAL_VARIABLES, ReviewItem, Template

VARIABLE_SYNONYMS: dict[str, str] = {
    "customer name": "customer_name",
    "customer": "customer_name",
    "cust name": "customer_name",
    "custname": "customer_name",
    "customername": "customer_name",
    "invoice number": "invoice_number",
    "invoice no": "invoice_number",
    "invoiceno": "invoice_number",
    "inv no": "invoice_number",
    "invoice": "invoice_number",
    "amount due": "amount_due",
    "amountdue": "amount_due",
    "amount": "amount_due",
    "balance": "amount_due",
    "due date": "due_date",
    "duedate": "due_date",
    "days past due": "days_past_due",
    "dayspastdue": "days_past_due",
    "dpd": "days_past_due",
    "payment link": "payment_link",
    "pay link": "payment_link",
    "paymentlink": "payment_link",
    "sender name": "sender_name",
    "sendername": "sender_name",
    "sender": "sender_name",
}

_PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}|\[([^\[\]]+)\]|\{([^{}]+)\}")


@dataclass
class TemplateExtract:
    template: Template
    review_items: list[ReviewItem] = field(default_factory=list)


def _normalize_token(raw: str) -> str:
    text = raw.strip().lower().replace("_", " ").replace("-", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def canonical_variable(raw: str) -> str | None:
    token = _normalize_token(raw)
    collapsed = token.replace(" ", "")
    if token in VARIABLE_SYNONYMS:
        return VARIABLE_SYNONYMS[token]
    if collapsed in VARIABLE_SYNONYMS:
        return VARIABLE_SYNONYMS[collapsed]
    if collapsed in CANONICAL_VARIABLES:
        return collapsed
    return None


def _looks_like_placeholder(raw: str) -> bool:
    text = raw.strip()
    if not text or len(text) > 40:
        return False
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9 _./#-]*", text))


def render_template(body: str, values: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return values.get(key, match.group(0))

    return re.sub(r"\{\{\s*([a-z0-9_]+)\s*\}\}", replace, body)


def _rewrite(text: str, template_id: str, source: str) -> tuple[str, list[str], list[ReviewItem]]:
    variables: list[str] = []
    reviews: list[ReviewItem] = []

    def replace(match: re.Match[str]) -> str:
        raw = next(group for group in match.groups() if group is not None)
        if not _looks_like_placeholder(raw):
            return match.group(0)
        canonical = canonical_variable(raw)
        if canonical is None:
            reviews.append(
                ReviewItem(
                    field=f"template.{template_id}.placeholder",
                    reason=f'Unknown placeholder "{raw.strip()}" is not a canonical variable',
                    confidence=0.45,
                    proposed_value=raw.strip(),
                    source=source,
                )
            )
            return match.group(0)
        if canonical not in variables:
            variables.append(canonical)
        return "{{" + canonical + "}}"

    rewritten = _PLACEHOLDER.sub(replace, text)
    return rewritten, variables, reviews


def extract_template(path: Path) -> TemplateExtract:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    subject = ""
    body_lines = lines
    if lines and lines[0].lower().startswith("subject:"):
        subject = lines[0].split(":", 1)[1].strip()
        body_lines = lines[1:]
        while body_lines and not body_lines[0].strip():
            body_lines = body_lines[1:]
    body = "\n".join(body_lines).strip() + "\n"
    source = f"templates/{path.name}"
    template_id = path.stem
    subject, subject_vars, subject_reviews = _rewrite(subject, template_id, source)
    body, body_vars, body_reviews = _rewrite(body, template_id, source)
    variables: list[str] = []
    for name in subject_vars + body_vars:
        if name not in variables:
            variables.append(name)
    variables.sort()
    template = Template(id=template_id, subject=subject, body=body, variables=variables)
    return TemplateExtract(template=template, review_items=subject_reviews + body_reviews)
