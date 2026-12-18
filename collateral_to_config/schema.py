"""Pydantic models for the account config and the CSV data report.

A config that fails these models is not ready to load. Unknown template
variables and a bad escalation email fail validation. Dunning steps are stored
in day_offset order.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CANONICAL_VARIABLES: frozenset[str] = frozenset(
    {
        "customer_name",
        "invoice_number",
        "amount_due",
        "due_date",
        "days_past_due",
        "payment_link",
        "sender_name",
    }
)

CANONICAL_AR_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "customer_name",
    "customer_email",
    "invoice_date",
    "due_date",
    "amount_due",
)

# The first four canonical AR fields are required for a loadable file.
REQUIRED_AR_FIELDS: frozenset[str] = frozenset(
    {
        "invoice_number",
        "customer_name",
        "customer_email",
        "invoice_date",
    }
)

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class DunningStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day_offset: int
    channel: str
    template_id: str | None = None
    note: str | None = None
    source: str | None = None

    @field_validator("channel")
    @classmethod
    def channel_ok(cls, value: str) -> str:
        allowed = {"email", "call", "escalation"}
        if value not in allowed:
            raise ValueError("channel must be email, call, or escalation")
        return value


class Template(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    subject: str
    body: str
    variables: list[str]

    @field_validator("variables")
    @classmethod
    def variables_are_canonical(cls, value: list[str]) -> list[str]:
        unknown = [name for name in value if name not in CANONICAL_VARIABLES]
        if unknown:
            allowed = ", ".join(sorted(CANONICAL_VARIABLES))
            raise ValueError(
                f"unknown template variable(s): {', '.join(unknown)}. Allowed: {allowed}"
            )
        seen: list[str] = []
        for name in value:
            if name not in seen:
                seen.append(name)
        return seen


class ReviewItem(BaseModel):
    """A field a person should confirm before the config is treated as final."""

    model_config = ConfigDict(extra="forbid")

    field: str
    reason: str
    confidence: float = Field(ge=0.0, le=1.0)
    proposed_value: str | None = None
    source: str | None = None


class RowIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row: int = Field(ge=1)
    field: str
    value: str
    problem: str


class DataReport(BaseModel):
    """Row problems are reported. They are not dropped silently.

    `row` is the 1-based data row index. The header is not a row.
    `rows_valid` counts rows that produced no issues.
    """

    model_config = ConfigDict(extra="forbid")

    rows_total: int = Field(ge=0)
    rows_valid: int = Field(ge=0)
    issues: list[RowIssue]


class AccountConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company: str
    payment_terms_days: int = Field(gt=0, le=365)
    escalation_contact: str
    dunning_steps: list[DunningStep]
    templates: list[Template]
    ar_field_mapping: dict[str, str]
    review_items: list[ReviewItem] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)

    @field_validator("escalation_contact")
    @classmethod
    def escalation_is_email(cls, value: str) -> str:
        cleaned = value.strip()
        if not _EMAIL.match(cleaned):
            raise ValueError("escalation_contact must be an email address")
        return cleaned

    @field_validator("ar_field_mapping")
    @classmethod
    def mapping_fields(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = [key for key in value if key not in CANONICAL_AR_FIELDS]
        if unknown:
            raise ValueError(f"unknown AR field(s): {', '.join(unknown)}")
        columns = list(value.values())
        if len(columns) != len(set(columns)):
            raise ValueError("two canonical fields cannot share a source column")
        return value

    @model_validator(mode="after")
    def sort_dunning_steps(self) -> AccountConfig:
        self.dunning_steps = sorted(
            self.dunning_steps, key=lambda step: (step.day_offset, step.channel)
        )
        return self


def is_email(value: str) -> bool:
    return bool(_EMAIL.match(value.strip()))
