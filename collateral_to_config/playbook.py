"""Rule-based playbook extractor. This path needs no API key.

It reads payment terms ("Net 30", "net 45 days", "due in 30 days"), dunning
steps ("3 days before due", "Day +7", "14 days past due"), and the escalation
email. A line that looks like an instruction but does not match, and any line
that asks for judgment, becomes a review item quoting the original line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from collateral_to_config.schema import DunningStep, ReviewItem

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_TERMS = re.compile(r"\b(?:net|due in)\s+(\d+)\b", re.IGNORECASE)
_BEFORE = re.compile(r"(\d+)\s+days?\s+before\s+due", re.IGNORECASE)
_DAY_OFFSET = re.compile(r"\bday\s*([+-]?\d+)\b", re.IGNORECASE)
_PAST = re.compile(r"(\d+)\s+days?\s+past\s+due", re.IGNORECASE)
_AFTER = re.compile(r"\bafter\s+(\d+)\s+days?\b", re.IGNORECASE)
_ON_DUE = re.compile(r"\bon the due date\b", re.IGNORECASE)
_USING = re.compile(r"\busing\s+([A-Za-z0-9_]+)", re.IGNORECASE)
_COMPANY = re.compile(r"^company:\s*(.+)$", re.IGNORECASE)
_ACTION = re.compile(r"\b(send|email|e-mail|call|remind|reminder)\b", re.IGNORECASE)
_AMBIGUOUS = re.compile(
    r"\b(judgment|judgement|discretion|waive|seems|your call)\b",
    re.IGNORECASE,
)


@dataclass
class PlaybookExtract:
    company: str | None
    payment_terms_days: int | None
    escalation_contact: str | None
    dunning_steps: list[DunningStep]
    review_items: list[ReviewItem] = field(default_factory=list)
    field_sources: dict[str, str] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    filename: str = "playbook.md"


def _channel(line: str) -> str:
    if re.search(r"escalat", line, re.IGNORECASE):
        return "escalation"
    if re.search(r"\bcall\b", line, re.IGNORECASE):
        return "call"
    return "email"


def _template_id(line: str) -> str | None:
    using = _USING.search(line)
    if using:
        return using.group(1).lower()
    if "|" not in line:
        return None
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    if len(cells) < 3 or not cells[-1]:
        return None
    if re.fullmatch(r"[A-Za-z0-9_ -]+", cells[-1]):
        return cells[-1].lower().replace(" ", "_")
    return None


def parse_step(line: str, source: str) -> DunningStep | None:
    offset: int | None = None
    before = _BEFORE.search(line)
    day = _DAY_OFFSET.search(line)
    past = _PAST.search(line)
    after = _AFTER.search(line)
    if before:
        offset = -int(before.group(1))
    elif day:
        offset = int(day.group(1))
    elif past:
        offset = int(past.group(1))
    elif after:
        offset = int(after.group(1))
    elif _ON_DUE.search(line):
        offset = 0
    if offset is None:
        return None
    return DunningStep(
        day_offset=offset,
        channel=_channel(line),
        template_id=_template_id(line),
        source=source,
    )


def _locator(filename: str, line_number: int) -> str:
    return f"{filename}:{line_number}"


def extract_playbook(path: Path) -> PlaybookExtract:
    lines = path.read_text(encoding="utf-8").splitlines()
    filename = path.name
    company: str | None = None
    terms: int | None = None
    escalation: str | None = None
    steps: list[DunningStep] = []
    reviews: list[ReviewItem] = []
    sources: dict[str, str] = {}

    for index, raw in enumerate(lines, start=1):
        if re.search(r"escalat", raw, re.IGNORECASE):
            window = lines[max(0, index - 3) : index + 2]
            for candidate_index, candidate in enumerate(window):
                found = _EMAIL.search(candidate)
                if found and escalation is None:
                    escalation = found.group(0)
                    absolute = max(0, index - 3) + candidate_index + 1
                    sources["escalation_contact"] = _locator(filename, absolute)

    for index, raw in enumerate(lines, start=1):
        line = raw.strip()
        source = _locator(filename, index)
        if not line or line.startswith("#") or re.fullmatch(r"[\s|\-:]+", line):
            continue
        company_match = _COMPANY.match(line)
        if company_match and company is None:
            company = company_match.group(1).strip().rstrip(".")
            sources["company"] = source
            continue
        terms_match = _TERMS.search(line)
        if terms_match and terms is None:
            terms = int(terms_match.group(1))
            sources["payment_terms_days"] = source
            continue
        step = parse_step(line, source)
        if step is not None:
            steps.append(step)
            sources[f"dunning_steps.{step.day_offset}"] = source
            continue
        if escalation and _EMAIL.search(line) and re.search(r"escalat", line, re.IGNORECASE):
            continue
        if _AMBIGUOUS.search(line):
            reviews.append(
                ReviewItem(
                    field="playbook.ambiguous",
                    reason=f'Ambiguous instruction needs review: "{line}"',
                    confidence=0.35,
                    proposed_value=line,
                    source=source,
                )
            )
            continue
        if _ACTION.search(line):
            reviews.append(
                ReviewItem(
                    field="playbook.unparsed",
                    reason=f'Could not parse confidently: "{line}"',
                    confidence=0.4,
                    proposed_value=line,
                    source=source,
                )
            )

    return PlaybookExtract(
        company=company,
        payment_terms_days=terms,
        escalation_contact=escalation,
        dunning_steps=steps,
        review_items=reviews,
        field_sources=sources,
        lines=lines,
        filename=filename,
    )
