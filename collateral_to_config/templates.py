"""Email template extraction and placeholder variable normalization."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from collateral_to_config.llm import (
    LLM_ACCEPT_CONFIDENCE,
    LLMPlaceholderMappingResponse,
    Provider,
    complete_validated_json,
    is_active_llm_provider,
)
from collateral_to_config.schema import (
    ALLOWED_TEMPLATE_VARIABLES,
    ReviewItem,
    Template,
    TemplateVariable,
)

_ABBREVIATIONS: dict[str, str] = {
    "inv": "invoice",
    "cust": "customer",
    "bal": "balance",
    "amt": "amount",
    "num": "number",
    "no": "number",
    "nbr": "number",
    "dt": "date",
    "ref": "reference",
    "dpd": "days past due",
    "pay": "payment",
    "url": "link",
    "rep": "sender",
}

TEMPLATE_VARIABLE_SYNONYMS: dict[TemplateVariable, tuple[str, ...]] = {
    "customer_name": (
        "customer name",
        "client name",
        "company name",
        "account name",
        "customer",
        "client",
        "company",
        "recipient name",
        "billing name",
        "account",
    ),
    "invoice_number": (
        "invoice number",
        "invoice id",
        "invoice reference",
        "invoice",
        "bill number",
        "document number",
    ),
    "amount_due": (
        "amount due",
        "balance due",
        "balance",
        "total due",
        "open balance",
        "amount",
        "invoice amount",
        "total amount",
        "open amount",
    ),
    "due_date": (
        "due date",
        "payment due",
        "payment due date",
        "maturity date",
        "due",
        "date due",
    ),
    "days_past_due": (
        "days past due",
        "days overdue",
        "overdue days",
        "past due days",
        "days late",
        "overdue",
    ),
    "payment_link": (
        "payment link",
        "portal link",
        "checkout link",
        "billing link",
        "payment portal",
        "payment page",
        "link",
    ),
    "sender_name": (
        "sender name",
        "sender",
        "agent name",
        "from name",
        "signature name",
        "collector name",
        "ar specialist",
        "representative",
        "your name",
        "specialist name",
    ),
}

# Match {{...}}, ${...}, {...}, [...], %...%, <...> in priority order.
_PLACEHOLDER_RE = re.compile(
    r"\{\{\s*([^{}\n]+?)\s*\}\}"
    r"|\$\{\s*([^{}\n]+?)\s*\}"
    r"|\{\s*([^{}\n]+?)\s*\}"
    r"|\[\s*([^\[\]\n]+?)\s*\]"
    r"|%([A-Za-z][A-Za-z0-9_ ]{1,30})%"
    r"|<([A-Za-z][A-Za-z0-9_ #-]{1,30})>"
)

_FUZZY_PLACEHOLDER_THRESHOLD = 0.86


@dataclass
class UnknownPlaceholder:
    """An unrecognized placeholder found in a template."""

    template_id: str
    raw_token: str
    inner_text: str
    source: str


@dataclass
class TemplateExtractionResult:
    """Extracted templates plus review items and metadata for optional LLM fallback."""

    templates: list[Template]
    review_items: list[ReviewItem] = field(default_factory=list)
    unknown_placeholders: list[UnknownPlaceholder] = field(default_factory=list)


def normalize_placeholder_name(raw_inner: str) -> str:
    """Normalize raw placeholder text to lowercase space-separated tokens."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_inner.strip())
    spaced = spaced.replace("#", " number ")
    spaced = re.sub(r"[^A-Za-z0-9]+", " ", spaced).lower()
    expanded: list[str] = []
    for tok in spaced.split():
        expanded.extend(_ABBREVIATIONS.get(tok, tok).split())
    return " ".join(expanded)


def map_placeholder_to_variable(raw_inner: str) -> tuple[Optional[TemplateVariable], float]:
    """Map raw placeholder name to a canonical TemplateVariable with confidence in [0, 1]."""
    normalized = normalize_placeholder_name(raw_inner)
    if not normalized:
        return None, 0.0

    for var in ALLOWED_TEMPLATE_VARIABLES:
        if normalized == var.replace("_", " "):
            return var, 1.0

    for var, synonyms in TEMPLATE_VARIABLE_SYNONYMS.items():
        if normalized in synonyms:
            return var, 0.95

    best_var: Optional[TemplateVariable] = None
    best_ratio = 0.0
    for var in ALLOWED_TEMPLATE_VARIABLES:
        candidates = (var.replace("_", " "), *TEMPLATE_VARIABLE_SYNONYMS[var])
        ratio = max(difflib.SequenceMatcher(None, normalized, c).ratio() for c in candidates)
        if ratio > best_ratio:
            best_ratio = ratio
            best_var = var

    if best_var is not None and best_ratio >= _FUZZY_PLACEHOLDER_THRESHOLD:
        return best_var, round(best_ratio, 2)
    return None, round(best_ratio, 2)


def _split_subject_and_body(text: str) -> tuple[Optional[str], str]:
    """Extract the 'Subject:' line and the remaining email body."""
    lines = text.splitlines()
    subject: Optional[str] = None
    body_start = 0

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        match = re.match(r"^subject\s*:\s*(.*)$", stripped, re.IGNORECASE)
        if match:
            subject = match.group(1).strip()
            body_start = idx + 1
            break
        # First non-empty line is not a Subject header
        body_start = idx
        break

    body_lines = lines[body_start:]
    while body_lines and not body_lines[0].strip():
        body_lines.pop(0)
    body = "\n".join(body_lines).rstrip()
    return subject, body


def _rewrite_line(
    line: str,
    template_id: str,
    source_name: str,
    found_vars: list[TemplateVariable],
    unknowns: list[UnknownPlaceholder],
    seen_unknown_tokens: set[str],
    overrides: Optional[dict[str, TemplateVariable]] = None,
) -> str:
    """Replace recognized placeholders on a single line with {{canonical_variable}}."""

    def replacer(match: re.Match[str]) -> str:
        raw_token = match.group(0)
        inner = next(g for g in match.groups() if g is not None).strip()

        if overrides and raw_token in overrides:
            canonical = overrides[raw_token]
            found_vars.append(canonical)
            return f"{{{{{canonical}}}}}"

        canonical, _conf = map_placeholder_to_variable(inner)
        if canonical is not None:
            found_vars.append(canonical)
            return f"{{{{{canonical}}}}}"

        if raw_token not in seen_unknown_tokens:
            seen_unknown_tokens.add(raw_token)
            unknowns.append(
                UnknownPlaceholder(
                    template_id=template_id,
                    raw_token=raw_token,
                    inner_text=inner,
                    source=f"{source_name}: {line.strip()}",
                )
            )
        return raw_token

    return _PLACEHOLDER_RE.sub(replacer, line)


def extract_template(
    text: str,
    template_id: str,
    source_name: Optional[str] = None,
    placeholder_overrides: Optional[dict[str, TemplateVariable]] = None,
    provider: Optional[Provider] = None,
) -> tuple[Template, list[ReviewItem], list[UnknownPlaceholder]]:
    """Extract a single Template, normalizing placeholders and flagging unknown ones."""
    src = source_name or f"{template_id}.txt"
    subject_raw, body_raw = _split_subject_and_body(text)
    review_items: list[ReviewItem] = []
    unknowns: list[UnknownPlaceholder] = []
    seen_unknown_tokens: set[str] = set()
    found_vars: list[TemplateVariable] = []

    if subject_raw is None:
        subject_clean = ""
        review_items.append(
            ReviewItem(
                field=f"templates.{template_id}.subject",
                proposed_value="",
                reason=f"Template '{template_id}' is missing a 'Subject:' line.",
                confidence=0.0,
                source=f"{src}: (file header)",
            )
        )
    else:
        subject_clean = _rewrite_line(
            subject_raw,
            template_id=template_id,
            source_name=src,
            found_vars=found_vars,
            unknowns=unknowns,
            seen_unknown_tokens=seen_unknown_tokens,
            overrides=placeholder_overrides,
        )

    rewritten_body_lines = [
        _rewrite_line(
            line,
            template_id=template_id,
            source_name=src,
            found_vars=found_vars,
            unknowns=unknowns,
            seen_unknown_tokens=seen_unknown_tokens,
            overrides=placeholder_overrides,
        )
        for line in body_raw.splitlines()
    ]
    body_clean = "\n".join(rewritten_body_lines)

    # Optional LLM fallback for unknown placeholders only.
    if unknowns and is_active_llm_provider(provider) and placeholder_overrides is None:
        unk_tokens = [u.raw_token for u in unknowns]
        unk_sources = {u.raw_token: u.source for u in unknowns}
        prompt = (
            f"Template ID: {template_id}\n"
            f"Allowed canonical variables: {list(ALLOWED_TEMPLATE_VARIABLES)}\n"
            f"Unknown placeholders to map: {unk_tokens}\n"
            f"Source lines:\n" + "\n".join(f"- {u.source}" for u in unknowns) + "\n"
            "Map each unknown placeholder to one of the allowed canonical variables if it "
            "clearly represents that concept. Include confidence in [0, 1] and exact source line."
        )
        llm_resp = complete_validated_json(
            provider=provider,
            task="map_template_placeholders",
            text=prompt,
            response_model=LLMPlaceholderMappingResponse,
        )
        if llm_resp is not None:
            accepted_overrides: dict[str, TemplateVariable] = {}
            low_conf_by_token: dict[str, ReviewItem] = {}
            for item in llm_resp.mappings:
                if item.placeholder not in unk_sources:
                    continue
                if item.confidence >= LLM_ACCEPT_CONFIDENCE:
                    accepted_overrides[item.placeholder] = item.variable
                else:
                    low_conf_by_token[item.placeholder] = ReviewItem(
                        field=f"templates.{template_id}.placeholder",
                        proposed_value=f"{item.placeholder} -> {item.variable}",
                        reason=(
                            f"LLM proposed mapping {item.placeholder!r} -> '{item.variable}' "
                            f"with confidence {item.confidence:.2f} (< {LLM_ACCEPT_CONFIDENCE:.1f}); "
                            "kept rule-based placeholder for review."
                        ),
                        confidence=round(item.confidence, 2),
                        source=item.source,
                    )

            if accepted_overrides:
                tpl_re, reviews_re, unks_re = extract_template(
                    text=text,
                    template_id=template_id,
                    source_name=src,
                    placeholder_overrides=accepted_overrides,
                    provider=None,
                )
                # Replace any default unknown review with LLM low-conf suggestion if present
                merged_reviews: list[ReviewItem] = []
                for rev in reviews_re:
                    if rev.proposed_value in low_conf_by_token:
                        merged_reviews.append(low_conf_by_token[rev.proposed_value])
                    else:
                        merged_reviews.append(rev)
                return tpl_re, merged_reviews, unks_re

            # No accepted overrides; emit low-confidence LLM proposals where available.
            for unk in unknowns:
                if unk.raw_token in low_conf_by_token:
                    review_items.append(low_conf_by_token[unk.raw_token])
                else:
                    review_items.append(
                        ReviewItem(
                            field=f"templates.{template_id}.placeholder",
                            proposed_value=unk.raw_token,
                            reason=(
                                f"Unknown placeholder {unk.raw_token!r} in template '{template_id}' "
                                f"does not match any canonical variable."
                            ),
                            confidence=0.0,
                            source=unk.source,
                        )
                    )
            template = Template(
                id=template_id,
                subject=subject_clean,
                body=body_clean,
                variables=found_vars,
            )
            return template, review_items, unknowns

    for unk in unknowns:
        review_items.append(
            ReviewItem(
                field=f"templates.{template_id}.placeholder",
                proposed_value=unk.raw_token,
                reason=(
                    f"Unknown placeholder {unk.raw_token!r} in template '{template_id}' "
                    f"does not match any canonical variable."
                ),
                confidence=0.0,
                source=unk.source,
            )
        )

    template = Template(
        id=template_id,
        subject=subject_clean,
        body=body_clean,
        variables=found_vars,
    )
    return template, review_items, unknowns


def extract_templates_dir(
    templates_dir: Path | str,
    placeholder_overrides: Optional[dict[str, dict[str, TemplateVariable]]] = None,
    provider: Optional[Provider] = None,
) -> TemplateExtractionResult:
    """Read and normalize all *.txt email templates in *templates_dir*."""
    directory = Path(templates_dir)
    templates: list[Template] = []
    review_items: list[ReviewItem] = []
    unknowns: list[UnknownPlaceholder] = []

    if not directory.exists():
        return TemplateExtractionResult(templates=[], review_items=[], unknown_placeholders=[])

    for file_path in sorted(directory.glob("*.txt")):
        template_id = file_path.stem
        text = file_path.read_text(encoding="utf-8")
        overrides = (placeholder_overrides or {}).get(template_id)
        tpl, items, unk = extract_template(
            text=text,
            template_id=template_id,
            source_name=f"templates/{file_path.name}",
            placeholder_overrides=overrides,
            provider=provider,
        )
        templates.append(tpl)
        review_items.extend(items)
        unknowns.extend(unk)

    return TemplateExtractionResult(
        templates=templates,
        review_items=review_items,
        unknown_placeholders=unknowns,
    )
