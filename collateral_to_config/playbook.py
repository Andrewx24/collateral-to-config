"""Extract payment terms, dunning cadence, and escalation contact from playbook.md."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from collateral_to_config.llm import (
    LLM_ACCEPT_CONFIDENCE,
    LLMPlaybookExtractionResponse,
    Provider,
    complete_validated_json,
    is_active_llm_provider,
)
from collateral_to_config.schema import (
    DunningChannel,
    DunningStep,
    ReviewItem,
    is_valid_email,
)

_PAYMENT_TERM_PATTERNS = (
    re.compile(r"\bnet\s+(\d{1,3})(?:\s+days?)?\b", re.IGNORECASE),
    re.compile(r"\bdue\s+(?:in|within)\s+(\d{1,3})\s+days?\b", re.IGNORECASE),
    re.compile(
        r"\bpayment\s+terms?(?:\s+are|\s*:\s*|\s+of)?\s*(?:net\s+)?(\d{1,3})\s+days?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwithin\s+(\d{1,3})\s+days?\s+(?:of|from)\s+(?:the\s+)?invoice(?:\s+date)?\b",
        re.IGNORECASE,
    ),
)

_EMAIL_FIND_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_BEFORE_DUE_RE = re.compile(
    r"\b(\d{1,3})\s+days?\s+(?:before|prior\s+to)\s+(?:the\s+)?due(?:\s+date)?\b",
    re.IGNORECASE,
)
_PAST_DUE_RE = re.compile(
    r"\b(\d{1,3})\s+days?\s+(?:past\s+due|overdue|after\s+(?:the\s+)?due(?:\s+date)?)\b",
    re.IGNORECASE,
)
_DAY_OFFSET_RE = re.compile(r"\bday\s*([+-]?\s*\d{1,3})\b", re.IGNORECASE)
_ON_DUE_RE = re.compile(r"\bon\s+(?:the\s+)?due\s+date\b", re.IGNORECASE)

_BACKTICK_ID_RE = re.compile(r"`([A-Za-z0-9][A-Za-z0-9_-]*)(?:\.txt)?`")
_TXT_REF_RE = re.compile(r"\b([A-Za-z0-9][A-Za-z0-9_-]*)\.txt\b")
_NAMED_TEMPLATE_RE = re.compile(
    r"\b(?:using\s+(?:the\s+)?|template\s+)"
    r"([a-z][a-z0-9_-]{2,})\s*(?:template|email)?\b",
    re.IGNORECASE,
)

_VAGUE_PATTERNS = (
    re.compile(
        r"\b(?:for\s+a\s+while|soon|use\s+judgment|case\s+by\s+case|"
        r"at\s+(?:your\s+)?discretion|check\s+with|hold\s+off|pause\s+outreach|"
        r"seems?\s+likely|depending\s+on|as\s+appropriate|maybe|possibly|tbd|unclear)\b",
        re.IGNORECASE,
    ),
)

_ACTION_HINT_RE = re.compile(
    r"\b(?:remind\w*|follow\s+up|escalat\w*|call|phone|email|send|hold|pause|waive|dispute|outreach)\b",
    re.IGNORECASE,
)

_NON_TEMPLATE_WORDS = frozenset(
    {"the", "a", "an", "courtesy", "friendly", "final", "first", "second", "overdue", "email", "template"}
)


@dataclass
class AmbiguousPlaybookLine:
    """An unhandled or vague playbook instruction queued for review or LLM extraction."""

    line_number: int
    text: str
    source: str
    reason: str


@dataclass
class PlaybookExtractionResult:
    """Structured fields extracted from playbook.md plus review items."""

    company: str
    payment_terms_days: Optional[int]
    escalation_contact: Optional[str]
    dunning_steps: list[DunningStep] = field(default_factory=list)
    review_items: list[ReviewItem] = field(default_factory=list)
    ambiguous_lines: list[AmbiguousPlaybookLine] = field(default_factory=list)


def _extract_company_name(lines: list[str], default_company: str) -> str:
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# "):
            heading = stripped[2:].strip()
            # Remove trailing playbook subtitles separated by em-dash, en-dash, hyphen, or colon.
            cleaned = re.split(r"\s+(?:—|–|-|:)\s+", heading, maxsplit=1)[0].strip()
            cleaned = re.sub(
                r"\s+(?:collections?|ar|onboarding)\s+playbook$",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip()
            if cleaned:
                return cleaned
    return default_company


def _extract_day_offset(text: str) -> Optional[int]:
    before = _BEFORE_DUE_RE.search(text)
    if before:
        return -int(before.group(1))

    past = _PAST_DUE_RE.search(text)
    if past:
        return int(past.group(1))

    day_match = _DAY_OFFSET_RE.search(text)
    if day_match:
        return int(day_match.group(1).replace(" ", ""))

    if _ON_DUE_RE.search(text):
        return 0

    # Bare signed integer in a table timing cell (e.g., "-5", "+7", "0")
    bare = re.match(r"^\s*([+-]?\d{1,3})\s*$", text)
    if bare:
        return int(bare.group(1))

    return None


def _extract_channel(text: str, has_template: bool = False) -> Optional[DunningChannel]:
    lower = text.lower()
    if has_template or re.search(r"\b(?:send\b.*\bemail|email\b|reminder\b|notice\b|letter\b|template\b)", lower):
        # Escalate lines that explicitly don't send an email should stay escalation.
        if re.search(r"\bescalat\w*\b", lower) and not has_template and "email" not in lower:
            return "escalation"
        if re.search(r"\b(?:call|phone|dial)\b", lower) and not has_template and "email" not in lower:
            return "call"
        return "email"
    if re.search(r"\b(?:escalat\w*|collections?\s+agency|legal\s+action)\b", lower):
        return "escalation"
    if re.search(r"\b(?:call|phone|dial|ring)\b", lower):
        return "call"
    return None


def _extract_template_id(text: str, known_template_ids: set[str]) -> Optional[str]:
    # 1. Exact match against known template IDs if available
    if known_template_ids:
        for tpl_id in sorted(known_template_ids, key=len, reverse=True):
            if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(tpl_id)}(?:\.txt)?(?![A-Za-z0-9_-])", text):
                return tpl_id

    # 2. Backtick-quoted identifier
    bt = _BACKTICK_ID_RE.search(text)
    if bt:
        return bt.group(1)

    # 3. Explicit .txt reference
    txt = _TXT_REF_RE.search(text)
    if txt:
        return txt.group(1)

    # 4. "<name> template" / "template <name>"
    named = _NAMED_TEMPLATE_RE.search(text)
    if named:
        cand = named.group(1).strip()
        if cand.lower() not in _NON_TEMPLATE_WORDS and ("_" in cand or "-" in cand):
            return cand

    return None


def _parse_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells)


def _clean_template_cell(raw: str) -> Optional[str]:
    cleaned = raw.strip().strip("`")
    if cleaned.lower().endswith(".txt"):
        cleaned = cleaned[:-4]
    if not cleaned or cleaned.lower() in {"-", "—", "–", "n/a", "none"}:
        return None
    return cleaned


def parse_playbook(
    text: str,
    default_company: str = "Unknown Company",
    known_template_ids: Optional[Iterable[str]] = None,
    source_name: str = "playbook.md",
    provider: Optional[Provider] = None,
) -> PlaybookExtractionResult:
    """Parse payment terms, dunning cadence, escalation contact, and ambiguous lines."""
    lines = text.splitlines()
    known_ids = set(known_template_ids or ())
    company = _extract_company_name(lines, default_company=default_company)

    payment_terms_matches: list[tuple[int, int, str]] = []  # (days, line_no, raw_line)
    escalation_candidates: list[tuple[str, bool, int, str]] = []  # (email, is_escalation_ctx, line_no, raw_line)
    dunning_steps: list[DunningStep] = []
    review_items: list[ReviewItem] = []
    ambiguous_lines: list[AmbiguousPlaybookLine] = []

    handled_line_numbers: set[int] = set()
    current_section = ""

    # First pass: handle Markdown tables cleanly
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        line_no = idx + 1

        if stripped.startswith("#"):
            current_section = stripped.lstrip("#").strip().lower()
            handled_line_numbers.add(line_no)
            idx += 1
            continue

        if stripped.startswith("|") and "|" in stripped[1:]:
            # Check if this starts a markdown table (header + separator)
            if idx + 1 < len(lines) and _is_table_separator(_parse_table_row(lines[idx + 1])):
                headers = [h.lower() for h in _parse_table_row(raw)]
                handled_line_numbers.add(line_no)
                handled_line_numbers.add(line_no + 1)

                timing_col = next(
                    (i for i, h in enumerate(headers) if any(k in h for k in ("day", "timing", "offset", "when"))),
                    0,
                )
                channel_col = next(
                    (i for i, h in enumerate(headers) if any(k in h for k in ("channel", "action", "method", "type"))),
                    1 if len(headers) > 1 else None,
                )
                template_col = next(
                    (i for i, h in enumerate(headers) if "template" in h),
                    None,
                )
                notes_col = next(
                    (i for i, h in enumerate(headers) if any(k in h for k in ("note", "detail", "desc"))),
                    None,
                )

                idx += 2
                while idx < len(lines) and lines[idx].strip().startswith("|"):
                    row_line_no = idx + 1
                    row_raw = lines[idx].strip()
                    handled_line_numbers.add(row_line_no)
                    cells = _parse_table_row(row_raw)

                    timing_text = cells[timing_col] if timing_col is not None and timing_col < len(cells) else ""
                    channel_text = cells[channel_col] if channel_col is not None and channel_col < len(cells) else ""
                    tpl_text = cells[template_col] if template_col is not None and template_col < len(cells) else ""
                    note_text = cells[notes_col] if notes_col is not None and notes_col < len(cells) else ""

                    offset = _extract_day_offset(timing_text)
                    template_id = _clean_template_cell(tpl_text) or _extract_template_id(row_raw, known_ids)
                    channel = _extract_channel(channel_text or row_raw, has_template=template_id is not None)

                    if offset is not None and channel is not None:
                        dunning_steps.append(
                            DunningStep(
                                day_offset=offset,
                                channel=channel,
                                template_id=template_id,
                                note=note_text or None,
                            )
                        )
                    else:
                        src = f"{source_name}:L{row_line_no}: {row_raw}"
                        reason = "Could not parse dunning timing or channel from playbook table row."
                        ambiguous_lines.append(
                            AmbiguousPlaybookLine(
                                line_number=row_line_no,
                                text=row_raw,
                                source=src,
                                reason=reason,
                            )
                        )
                        review_items.append(
                            ReviewItem(
                                field="playbook.dunning_steps",
                                proposed_value=None,
                                reason=reason,
                                confidence=0.25,
                                source=src,
                            )
                        )
                    idx += 1
                continue

        idx += 1

    # Second pass: prose lines (payment terms, escalation contact, prose dunning steps, ambiguous rules)
    current_section = ""
    for idx, raw in enumerate(lines):
        line_no = idx + 1
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            current_section = stripped.lstrip("#").strip().lower()
            continue
        if line_no in handled_line_numbers:
            continue

        line_used = False

        # Payment terms
        for pattern in _PAYMENT_TERM_PATTERNS:
            for match in pattern.finditer(stripped):
                days = int(match.group(1))
                payment_terms_matches.append((days, line_no, stripped))
                line_used = True

        # Escalation contact
        emails = [e for e in _EMAIL_FIND_RE.findall(stripped) if is_valid_email(e)]
        if emails:
            is_esc = "escalat" in stripped.lower() or "escalat" in current_section
            for email in emails:
                escalation_candidates.append((email, is_esc, line_no, stripped))
            line_used = True

        # Prose dunning steps (strip leading bullet/list markers)
        bullet_clean = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", stripped)
        offset = _extract_day_offset(bullet_clean)
        if offset is not None:
            template_id = _extract_template_id(bullet_clean, known_ids)
            channel = _extract_channel(bullet_clean, has_template=template_id is not None)
            if channel is not None:
                # Extract clean note text after ':' if present
                note = bullet_clean.split(":", 1)[1].strip() if ":" in bullet_clean else bullet_clean
                dunning_steps.append(
                    DunningStep(
                        day_offset=offset,
                        channel=channel,
                        template_id=template_id,
                        note=note,
                    )
                )
                line_used = True

        if not line_used:
            is_vague = any(pat.search(bullet_clean) for pat in _VAGUE_PATTERNS)
            is_unparsed_action = bool(_ACTION_HINT_RE.search(bullet_clean)) and (
                stripped.startswith(("-", "*", "•"))
                or bool(re.match(r"^\d+[.)]\s+", stripped))
                or any(k in current_section for k in ("exception", "special", "dunning", "cadence", "rule", "policy"))
            )
            if is_vague or is_unparsed_action:
                src = f"{source_name}:L{line_no}: {stripped}"
                reason = (
                    "Ambiguous or underspecified playbook instruction cannot be turned "
                    "into an automated rule without human clarification."
                )
                ambiguous_lines.append(
                    AmbiguousPlaybookLine(
                        line_number=line_no,
                        text=stripped,
                        source=src,
                        reason=reason,
                    )
                )
                review_items.append(
                    ReviewItem(
                        field="playbook.policy",
                        proposed_value=None,
                        reason=reason,
                        confidence=0.3,
                        source=src,
                    )
                )

    # Resolve payment_terms_days
    payment_terms_days: Optional[int] = None
    unique_terms = list(dict.fromkeys(days for days, _, _ in payment_terms_matches))
    if len(unique_terms) == 1:
        payment_terms_days = unique_terms[0]
    elif len(unique_terms) > 1:
        payment_terms_days = unique_terms[0]
        sources = "; ".join(f"L{ln}: {txt}" for _, ln, txt in payment_terms_matches[:2])
        review_items.append(
            ReviewItem(
                field="payment_terms_days",
                proposed_value=payment_terms_days,
                reason=f"Conflicting payment terms found in playbook: {unique_terms}.",
                confidence=0.4,
                source=f"{source_name}: {sources}",
            )
        )
    else:
        review_items.append(
            ReviewItem(
                field="payment_terms_days",
                proposed_value=None,
                reason="No payment terms (e.g., 'Net 30') found in playbook.",
                confidence=0.0,
                source=f"{source_name}",
            )
        )

    # Resolve escalation_contact
    escalation_contact: Optional[str] = None
    explicit_esc = [c for c in escalation_candidates if c[1]]
    if explicit_esc:
        escalation_contact = explicit_esc[0][0]
    elif escalation_candidates:
        email, _, line_no, raw_line = escalation_candidates[0]
        escalation_contact = email
        review_items.append(
            ReviewItem(
                field="escalation_contact",
                proposed_value=email,
                reason="Found an email in playbook, but it is not explicitly labeled as the escalation contact.",
                confidence=0.6,
                source=f"{source_name}:L{line_no}: {raw_line}",
            )
        )
    else:
        review_items.append(
            ReviewItem(
                field="escalation_contact",
                proposed_value=None,
                reason="No valid escalation contact email found in playbook.",
                confidence=0.0,
                source=f"{source_name}",
            )
        )

    # Optional LLM fallback for missing fields or unhandled/ambiguous playbook lines.
    needs_llm = (
        payment_terms_days is None
        or escalation_contact is None
        or bool(ambiguous_lines)
    )
    if is_active_llm_provider(provider) and needs_llm:
        missing_parts: list[str] = []
        if payment_terms_days is None:
            missing_parts.append("payment_terms_days")
        if escalation_contact is None:
            missing_parts.append("escalation_contact")
        ambiguous_block = "\n".join(f"- {a.source}" for a in ambiguous_lines) or "(none)"
        prompt = (
            f"Missing fields: {missing_parts}\n"
            f"Known template IDs: {sorted(known_ids)}\n"
            f"Ambiguous or unhandled lines:\n{ambiguous_block}\n\n"
            f"Full playbook ({source_name}):\n{text}\n\n"
            "Extract only fields/steps clearly stated in the text. "
            "Include a confidence in [0, 1] and quote the exact source line for each item. "
            "If an instruction is genuinely vague (no concrete day offset), omit it or "
            "assign confidence < 0.8."
        )
        llm_resp = complete_validated_json(
            provider=provider,
            task="extract_playbook_fallback",
            text=prompt,
            response_model=LLMPlaybookExtractionResponse,
        )
        if llm_resp is not None:
            if payment_terms_days is None and llm_resp.payment_terms_days is not None:
                pt = llm_resp.payment_terms_days
                review_items = [r for r in review_items if r.field != "payment_terms_days"]
                if pt.confidence >= LLM_ACCEPT_CONFIDENCE:
                    payment_terms_days = pt.value
                else:
                    review_items.append(
                        ReviewItem(
                            field="payment_terms_days",
                            proposed_value=pt.value,
                            reason=(
                                f"LLM proposed payment_terms_days={pt.value} with confidence "
                                f"{pt.confidence:.2f} (< {LLM_ACCEPT_CONFIDENCE:.1f}); kept rule value."
                            ),
                            confidence=round(pt.confidence, 2),
                            source=f"{source_name}: {pt.source}",
                        )
                    )

            if escalation_contact is None and llm_resp.escalation_contact is not None:
                ec = llm_resp.escalation_contact
                review_items = [r for r in review_items if r.field != "escalation_contact"]
                if ec.confidence >= LLM_ACCEPT_CONFIDENCE:
                    escalation_contact = ec.value
                else:
                    review_items.append(
                        ReviewItem(
                            field="escalation_contact",
                            proposed_value=ec.value,
                            reason=(
                                f"LLM proposed escalation_contact={ec.value!r} with confidence "
                                f"{ec.confidence:.2f} (< {LLM_ACCEPT_CONFIDENCE:.1f}); kept rule value."
                            ),
                            confidence=round(ec.confidence, 2),
                            source=f"{source_name}: {ec.source}",
                        )
                    )

            existing_keys = {(s.day_offset, s.channel, s.template_id) for s in dunning_steps}
            for step_item in llm_resp.dunning_steps:
                key = (step_item.day_offset, step_item.channel, step_item.template_id)
                if step_item.confidence >= LLM_ACCEPT_CONFIDENCE:
                    if key not in existing_keys:
                        dunning_steps.append(
                            DunningStep(
                                day_offset=step_item.day_offset,
                                channel=step_item.channel,
                                template_id=step_item.template_id,
                                note=step_item.note,
                            )
                        )
                        existing_keys.add(key)
                    # Clear matching ambiguous-line review item if resolved with high confidence
                    review_items = [
                        r
                        for r in review_items
                        if not (
                            r.field in ("playbook.policy", "playbook.dunning_steps")
                            and (
                                step_item.source.strip() in r.source
                                or r.source.strip() in step_item.source
                            )
                        )
                    ]
                else:
                    already_reviewed = any(
                        r.field in ("playbook.policy", "playbook.dunning_steps")
                        and (
                            step_item.source.strip() in r.source
                            or r.source.strip() in step_item.source
                        )
                        for r in review_items
                    )
                    if not already_reviewed:
                        review_items.append(
                            ReviewItem(
                                field="playbook.dunning_steps",
                                proposed_value={
                                    "day_offset": step_item.day_offset,
                                    "channel": step_item.channel,
                                    "template_id": step_item.template_id,
                                },
                                reason=(
                                    f"LLM proposed dunning step with confidence "
                                    f"{step_item.confidence:.2f} (< {LLM_ACCEPT_CONFIDENCE:.1f}); "
                                    "kept rule-based steps for review."
                                ),
                                confidence=round(step_item.confidence, 2),
                                source=f"{source_name}: {step_item.source}",
                            )
                        )

    # Sort dunning steps by day_offset
    dunning_steps.sort(key=lambda s: s.day_offset)

    return PlaybookExtractionResult(
        company=company,
        payment_terms_days=payment_terms_days,
        escalation_contact=escalation_contact,
        dunning_steps=dunning_steps,
        review_items=review_items,
        ambiguous_lines=ambiguous_lines,
    )


def parse_playbook_file(
    playbook_path: Path | str,
    default_company: Optional[str] = None,
    known_template_ids: Optional[Iterable[str]] = None,
    provider: Optional[Provider] = None,
) -> PlaybookExtractionResult:
    """Read and parse a customer's playbook.md file."""
    path = Path(playbook_path)
    fallback_company = default_company or path.parent.name.replace("_", " ").replace("-", " ").title()
    return parse_playbook(
        text=path.read_text(encoding="utf-8"),
        default_company=fallback_company,
        known_template_ids=known_template_ids,
        source_name=path.name,
        provider=provider,
    )
