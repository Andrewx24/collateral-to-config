"""Human review for low-confidence fields.

`review.json` lists each item with the proposed value, confidence, reason, and
source line. Decisions are accept, edit, or skip. Accept and edit drop the
item and, when the field is part of the config, apply the value. The config is
validated again before it is rewritten. Decisions land in corrections.json so
they can become eval cases.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from collateral_to_config.pipeline import PipelineError
from collateral_to_config.schema import AccountConfig, ReviewItem


def load_config(out_dir: str | Path) -> tuple[Path, AccountConfig]:
    directory = Path(out_dir)
    path = directory / "config.json"
    if not path.is_file():
        raise PipelineError(f"no config.json in {directory}", field="config")
    try:
        config = AccountConfig.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        err = exc.errors()[0]
        field_name = ".".join(str(part) for part in err["loc"]) or "config"
        raise PipelineError(f"{field_name}: {err['msg']}", field=field_name) from exc
    return path, config


def _apply_value(config: AccountConfig, field_name: str, value: str) -> None:
    if field_name in {"playbook.ambiguous", "playbook.unparsed"} or field_name.startswith("template."):
        return
    if field_name == "payment_terms_days":
        try:
            config.payment_terms_days = int(value)
        except ValueError as exc:
            raise PipelineError("payment_terms_days must be an integer", field=field_name) from exc
        return
    if field_name == "escalation_contact":
        config.escalation_contact = value.strip()
        return
    if field_name == "company":
        config.company = value.strip()
        return
    if field_name.startswith("ar_field_mapping."):
        canonical = field_name.split(".", 1)[1]
        config.ar_field_mapping[canonical] = value.strip()
        return
    if field_name.startswith("playbook.") or ".placeholder" in field_name:
        return
    raise PipelineError(f"cannot apply a value to {field_name}", field=field_name)


def apply_decisions(
    config: AccountConfig,
    decisions: list[dict[str, str]],
) -> tuple[AccountConfig, list[dict[str, str]]]:
    """Apply accept / edit / skip decisions and re-validate.

    A decision matches a review item on `field` and, when given, `source`.
    `skip` leaves the item in the queue.
    """

    remaining = list(config.review_items)
    corrections: list[dict[str, str]] = []
    for decision in decisions:
        action = decision.get("action", "").strip().lower()
        if action not in {"accept", "edit", "skip"}:
            raise PipelineError(f"unknown review action: {action or '(empty)'}")
        match = _take_match(remaining, decision)
        if match is None:
            raise PipelineError(f"no review item for {decision.get('field')}", field=decision.get("field"))
        value = decision.get("value")
        if action == "edit":
            if value is None:
                raise PipelineError(f"edit requires a value for {match.field}", field=match.field)
            _apply_value(config, match.field, value)
        elif action == "accept":
            if match.field.startswith("ar_field_mapping.") or match.field in {
                "payment_terms_days",
                "escalation_contact",
                "company",
            }:
                if not match.proposed_value:
                    raise PipelineError(f"{match.field} has no proposed value to accept", field=match.field)
                _apply_value(config, match.field, match.proposed_value)
        corrections.append(
            {
                "field": match.field,
                "source": match.source or "",
                "action": action,
                "proposed_value": match.proposed_value or "",
                "value": value if action == "edit" and value is not None else (match.proposed_value or ""),
                "reason": match.reason,
            }
        )
        if action == "skip":
            remaining.append(match)
    try:
        validated = AccountConfig.model_validate(config.model_dump())
    except ValidationError as exc:
        err = exc.errors()[0]
        field_name = ".".join(str(part) for part in err["loc"]) or "config"
        raise PipelineError(f"{field_name}: {err['msg']}", field=field_name) from exc
    validated.review_items = remaining
    return validated, corrections


def _take_match(items: list[ReviewItem], decision: dict[str, str]) -> ReviewItem | None:
    field_name = decision.get("field")
    source = decision.get("source")
    for index, item in enumerate(items):
        if item.field != field_name:
            continue
        if source and item.source != source:
            continue
        return items.pop(index)
    return None


def write_review(out_dir: str | Path, config: AccountConfig, corrections: list[dict[str, str]]) -> None:
    directory = Path(out_dir)
    config_path = directory / "config.json"
    config_path.write_text(config.model_dump_json(indent=2) + "\n", encoding="utf-8")
    review_path = directory / "review.json"
    payload = [item.model_dump(mode="json") for item in config.review_items]
    review_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    corrections_path = directory / "corrections.json"
    existing: list[dict[str, str]] = []
    if corrections_path.is_file():
        existing = json.loads(corrections_path.read_text(encoding="utf-8"))
    existing.extend(corrections)
    corrections_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")


def review_interactive(out_dir: str | Path, input_fn=input, output_fn=print) -> AccountConfig:
    """Walk each review item. Answers are a, e, or s."""

    _, config = load_config(out_dir)
    if not config.review_items:
        output_fn("No review items. Config is unchanged.")
        return config
    decisions: list[dict[str, str]] = []
    items = list(config.review_items)
    for index, item in enumerate(items, start=1):
        output_fn(
            f"[{index}/{len(items)}] {item.field}\n"
            f"  confidence: {item.confidence}\n"
            f"  reason: {item.reason}\n"
            f"  proposed: {item.proposed_value or ''}\n"
            f"  source: {item.source or ''}"
        )
        while True:
            answer = input_fn("[a]ccept / [e]dit / [s]kip: ").strip().lower()
            if answer in {"a", "accept"}:
                decisions.append({"field": item.field, "source": item.source or "", "action": "accept"})
                break
            if answer in {"s", "skip"}:
                decisions.append({"field": item.field, "source": item.source or "", "action": "skip"})
                break
            if answer in {"e", "edit"}:
                value = input_fn("value: ")
                decisions.append(
                    {"field": item.field, "source": item.source or "", "action": "edit", "value": value}
                )
                break
            output_fn("Enter a, e, or s.")
    updated, corrections = apply_decisions(config, decisions)
    write_review(out_dir, updated, corrections)
    output_fn(f"Wrote config.json with {len(updated.review_items)} review item(s) left.")
    return updated
