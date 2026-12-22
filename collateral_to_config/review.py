"""Interactive human review queue for low-confidence and ambiguous config fields."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from collateral_to_config.schema import (
    ALLOWED_TEMPLATE_VARIABLES,
    CANONICAL_AR_FIELDS,
    AccountConfig,
    DunningStep,
    ReviewItem,
)


def _apply_value_to_config(
    config: AccountConfig,
    item: ReviewItem,
    new_value: Any,
) -> AccountConfig:
    """Apply an accepted or edited review value to *config* and re-validate via Pydantic."""
    data = config.model_dump()
    field_path = item.field

    if field_path == "payment_terms_days":
        data["payment_terms_days"] = int(str(new_value).strip())
    elif field_path == "escalation_contact":
        data["escalation_contact"] = str(new_value).strip()
    elif field_path == "company":
        data["company"] = str(new_value).strip()
    elif field_path.startswith("ar_field_mapping."):
        canonical = field_path.split(".", 1)[1]
        if canonical not in CANONICAL_AR_FIELDS:
            raise ValueError(f"Unknown canonical AR field: {canonical!r}")
        data["ar_field_mapping"][canonical] = str(new_value).strip()
    elif field_path.startswith("templates.") and field_path.endswith(".subject"):
        parts = field_path.split(".")
        tpl_id = parts[1]
        for tpl in data["templates"]:
            if tpl["id"] == tpl_id:
                tpl["subject"] = str(new_value).strip()
                break
    elif field_path.startswith("templates.") and field_path.endswith(".placeholder"):
        parts = field_path.split(".")
        tpl_id = parts[1]
        canonical_var = str(new_value).strip()
        if canonical_var not in ALLOWED_TEMPLATE_VARIABLES:
            raise ValueError(
                f"Template variable {canonical_var!r} is not in allowed variables: "
                f"{list(ALLOWED_TEMPLATE_VARIABLES)}"
            )
        raw_token = str(item.proposed_value or "")
        if " -> " in raw_token:
            raw_token = raw_token.split(" -> ", 1)[0].strip()
        for tpl in data["templates"]:
            if tpl["id"] == tpl_id and raw_token:
                replacement = f"{{{{{canonical_var}}}}}"
                tpl["subject"] = tpl["subject"].replace(raw_token, replacement)
                tpl["body"] = tpl["body"].replace(raw_token, replacement)
                if canonical_var not in tpl["variables"]:
                    tpl["variables"].append(canonical_var)
                break
    elif field_path in ("playbook.dunning_steps", "playbook.policy"):
        if isinstance(new_value, dict):
            step = DunningStep.model_validate(new_value)
            data["dunning_steps"].append(step.model_dump())
        elif isinstance(new_value, str):
            stripped = new_value.strip()
            if stripped.startswith("{"):
                parsed = json.loads(stripped)
                step = DunningStep.model_validate(parsed)
                data["dunning_steps"].append(step.model_dump())
            # Otherwise treat as a recorded human resolution note (no schema field mutation needed).

    return AccountConfig.model_validate(data)


def run_review(
    out_dir: Path | str,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> tuple[AccountConfig, list[dict[str, Any]]]:
    """Walk each review item in *out_dir*, re-validate config.json, and save corrections.json."""
    directory = Path(out_dir)
    config_path = directory / "config.json"
    review_path = directory / "review.json"
    corrections_path = directory / "corrections.json"

    if not config_path.is_file():
        raise FileNotFoundError(f"Missing config.json in {directory}")

    config = AccountConfig.model_validate_json(config_path.read_text(encoding="utf-8"))

    review_items = list(config.review_items)
    if not review_items and review_path.is_file():
        raw_reviews = json.loads(review_path.read_text(encoding="utf-8"))
        review_items = [ReviewItem.model_validate(entry) for entry in raw_reviews]

    if not review_items:
        output_fn("No review items pending. Config is ready to load.")
        return config, []

    decisions: list[dict[str, Any]] = []
    remaining_items: list[ReviewItem] = []

    total = len(review_items)
    for idx, item in enumerate(review_items, start=1):
        output_fn("")
        output_fn(f"[{idx}/{total}] Field: {item.field}")
        output_fn(f"  Proposed value : {item.proposed_value!r}")
        output_fn(f"  Confidence     : {item.confidence:.2f}")
        output_fn(f"  Reason         : {item.reason}")
        output_fn(f"  Source         : {item.source}")

        while True:
            choice = input_fn("  Action ([a]ccept / [e]dit / [s]kip): ").strip().lower()
            if choice in ("a", "accept"):
                try:
                    if item.proposed_value is not None:
                        config = _apply_value_to_config(config, item, item.proposed_value)
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    output_fn(f"  Cannot accept proposed value: {exc}")
                    continue
                decisions.append(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "field": item.field,
                        "decision": "accept",
                        "proposed_value": item.proposed_value,
                        "final_value": item.proposed_value,
                        "source": item.source,
                    }
                )
                break

            if choice in ("e", "edit"):
                raw_edit = input_fn("  New value (plain text or JSON): ").strip()
                if not raw_edit:
                    output_fn("  Empty input; choose again.")
                    continue
                try:
                    config = _apply_value_to_config(config, item, raw_edit)
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    output_fn(f"  Validation error: {exc}")
                    continue
                decisions.append(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "field": item.field,
                        "decision": "edit",
                        "proposed_value": item.proposed_value,
                        "final_value": raw_edit,
                        "source": item.source,
                    }
                )
                break

            if choice in ("s", "skip"):
                remaining_items.append(item)
                decisions.append(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "field": item.field,
                        "decision": "skip",
                        "proposed_value": item.proposed_value,
                        "final_value": None,
                        "source": item.source,
                    }
                )
                break

            output_fn("  Please enter 'a' (accept), 'e' (edit), or 's' (skip).")

    # Re-validate updated config with remaining unresolved review items.
    updated_data = config.model_dump()
    updated_data["review_items"] = [item.model_dump() for item in remaining_items]
    config = AccountConfig.model_validate(updated_data)

    config_path.write_text(config.model_dump_json(indent=2) + "\n", encoding="utf-8")
    review_path.write_text(
        json.dumps([item.model_dump() for item in config.review_items], indent=2) + "\n",
        encoding="utf-8",
    )

    existing_corrections: list[dict[str, Any]] = []
    if corrections_path.is_file():
        loaded = json.loads(corrections_path.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            existing_corrections = loaded
    all_corrections = existing_corrections + decisions
    corrections_path.write_text(
        json.dumps(all_corrections, indent=2) + "\n",
        encoding="utf-8",
    )

    output_fn("")
    output_fn(
        f"Review complete: {len(decisions)} decision(s) recorded in {corrections_path}; "
        f"{len(remaining_items)} item(s) still pending."
    )
    return config, decisions
