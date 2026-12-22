"""Pydantic v2 schema models for collateral-to-config."""

from __future__ import annotations

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

CanonicalARField = Literal[
    "invoice_number",
    "customer_name",
    "customer_email",
    "invoice_date",
    "due_date",
    "amount_due",
]

CANONICAL_AR_FIELDS: tuple[CanonicalARField, ...] = (
    "invoice_number",
    "customer_name",
    "customer_email",
    "invoice_date",
    "due_date",
    "amount_due",
)

# invoice_date is optional for collections; the other five are required to bill and dun.
REQUIRED_AR_FIELDS: tuple[CanonicalARField, ...] = (
    "invoice_number",
    "customer_name",
    "customer_email",
    "due_date",
    "amount_due",
)

TemplateVariable = Literal[
    "customer_name",
    "invoice_number",
    "amount_due",
    "due_date",
    "days_past_due",
    "payment_link",
    "sender_name",
]

ALLOWED_TEMPLATE_VARIABLES: tuple[TemplateVariable, ...] = (
    "customer_name",
    "invoice_number",
    "amount_due",
    "due_date",
    "days_past_due",
    "payment_link",
    "sender_name",
)

DunningChannel = Literal["email", "call", "escalation"]

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def is_valid_email(value: str) -> bool:
    """Return True if *value* looks like a syntactically valid email address."""
    candidate = value.strip()
    if not candidate or len(candidate) > 254:
        return False
    local, _, domain = candidate.partition("@")
    if not local or not domain or len(local) > 64 or ".." in local:
        return False
    return bool(_EMAIL_RE.match(candidate))


class DunningStep(BaseModel):
    """A single step in a customer's collections cadence."""

    day_offset: int = Field(
        description="Days relative to invoice due date; negative means before due date."
    )
    channel: DunningChannel = Field(description="Outreach channel: email, call, or escalation.")
    template_id: Optional[str] = Field(
        default=None,
        description="Template identifier linked to this step, if applicable.",
    )
    note: Optional[str] = Field(
        default=None,
        description="Additional context or instructions for this step.",
    )


class Template(BaseModel):
    """A normalized collection email template."""

    id: str = Field(min_length=1, description="Unique template identifier (e.g., filename stem).")
    subject: str = Field(description="Email subject line with normalized {{variable}} placeholders.")
    body: str = Field(description="Email body with normalized {{variable}} placeholders.")
    variables: list[TemplateVariable] = Field(
        default_factory=list,
        description="Canonical variables used in subject and body.",
    )

    @field_validator("variables")
    @classmethod
    def deduplicate_variables(cls, value: list[TemplateVariable]) -> list[TemplateVariable]:
        seen: set[TemplateVariable] = set()
        result: list[TemplateVariable] = []
        for var in value:
            if var not in seen:
                seen.add(var)
                result.append(var)
        return result


class ReviewItem(BaseModel):
    """A low-confidence or ambiguous field queued for human review."""

    field: str = Field(min_length=1, description="Dotted path or identifier of the field to review.")
    proposed_value: Any = Field(
        default=None,
        description="Best-effort proposed value, or None if no safe proposal exists.",
    )
    reason: str = Field(min_length=1, description="Why human review is needed.")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence score in [0, 1].")
    source: str = Field(min_length=1, description="Source file/line or header that triggered review.")


class RowIssue(BaseModel):
    """A data-quality issue detected on a specific row of the AR aging CSV."""

    row_number: int = Field(
        ge=1,
        description="1-based CSV line number (header is line 1; first data row is line 2).",
    )
    column: Optional[str] = Field(
        default=None,
        description="Canonical field name or CSV header associated with the issue.",
    )
    issue_type: str = Field(
        min_length=1,
        description="Machine-readable issue category (e.g., negative_amount, duplicate_invoice).",
    )
    value: Optional[str] = Field(default=None, description="Raw offending cell value.")
    message: str = Field(min_length=1, description="Human-readable explanation of the issue.")


class DataReport(BaseModel):
    """Summary of AR CSV validation results; every excluded row has at least one RowIssue."""

    total_rows: int = Field(ge=0)
    clean_rows: int = Field(ge=0)
    bad_rows: int = Field(ge=0)
    issues: list[RowIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_row_accounting(self) -> DataReport:
        if self.clean_rows + self.bad_rows != self.total_rows:
            raise ValueError(
                f"Row accounting mismatch: clean_rows ({self.clean_rows}) + "
                f"bad_rows ({self.bad_rows}) != total_rows ({self.total_rows})"
            )
        return self


class AccountConfig(BaseModel):
    """Validated, ready-to-load order-to-cash account configuration."""

    company: str = Field(min_length=1, description="Customer company name.")
    payment_terms_days: Optional[int] = Field(
        default=None,
        ge=0,
        description="Standard payment terms in days (e.g., 30 for Net 30).",
    )
    escalation_contact: Optional[str] = Field(
        default=None,
        description="Escalation email address.",
    )
    dunning_steps: list[DunningStep] = Field(
        default_factory=list,
        description="Dunning cadence sorted ascending by day_offset.",
    )
    templates: list[Template] = Field(
        default_factory=list,
        description="Normalized email templates.",
    )
    ar_field_mapping: dict[CanonicalARField, str] = Field(
        default_factory=dict,
        description="1-to-1 map of canonical AR field -> source CSV column header.",
    )
    review_items: list[ReviewItem] = Field(
        default_factory=list,
        description="Items requiring human confirmation before production load.",
    )

    @field_validator("escalation_contact")
    @classmethod
    def validate_escalation_contact(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not is_valid_email(cleaned):
            raise ValueError(f"Invalid escalation_contact email address: {value!r}")
        return cleaned

    @field_validator("dunning_steps")
    @classmethod
    def sort_dunning_steps(cls, steps: list[DunningStep]) -> list[DunningStep]:
        return sorted(steps, key=lambda step: step.day_offset)

    @field_validator("templates")
    @classmethod
    def unique_template_ids(cls, templates: list[Template]) -> list[Template]:
        seen: set[str] = set()
        for template in templates:
            if template.id in seen:
                raise ValueError(f"Duplicate template id: {template.id!r}")
            seen.add(template.id)
        return templates

    @field_validator("ar_field_mapping")
    @classmethod
    def unique_csv_columns(
        cls, mapping: dict[CanonicalARField, str]
    ) -> dict[CanonicalARField, str]:
        seen_columns: dict[str, str] = {}
        for field_name, csv_col in mapping.items():
            if not csv_col or not csv_col.strip():
                raise ValueError(f"Mapped CSV column for {field_name!r} must be non-empty")
            if csv_col in seen_columns:
                raise ValueError(
                    f"CSV column {csv_col!r} cannot be mapped to both "
                    f"{seen_columns[csv_col]!r} and {field_name!r}"
                )
            seen_columns[csv_col] = field_name
        return mapping
