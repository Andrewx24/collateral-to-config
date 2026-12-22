"""End-to-end onboarding pipeline: folder -> validated AccountConfig + DataReport."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Sequence

from collateral_to_config.llm import Provider, default_provider
from collateral_to_config.mapping import map_csv_file
from collateral_to_config.playbook import parse_playbook_file
from collateral_to_config.schema import AccountConfig, DataReport, ReviewItem
from collateral_to_config.templates import extract_templates_dir
from collateral_to_config.validate import validate_csv_file, write_clean_csv


def write_pipeline_outputs(
    out_dir: Path | str,
    config: AccountConfig,
    report: DataReport,
    clean_rows: Sequence[dict[str, str]],
) -> None:
    """Write config.json, data_report.json, clean_ar.csv, and review.json to *out_dir*."""
    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)

    (output / "config.json").write_text(
        config.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    (output / "data_report.json").write_text(
        report.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    write_clean_csv(output / "clean_ar.csv", clean_rows)
    (output / "review.json").write_text(
        json.dumps([item.model_dump() for item in config.review_items], indent=2) + "\n",
        encoding="utf-8",
    )


def build_config(
    folder: Path | str,
    out_dir: Optional[Path | str] = None,
    provider: Optional[Provider] = None,
) -> tuple[AccountConfig, DataReport]:
    """Run mapping -> validation -> playbook -> templates and return (AccountConfig, DataReport).

    When *out_dir* is provided, writes config.json, data_report.json, clean_ar.csv,
    and review.json into *out_dir*.
    """
    customer_dir = Path(folder)
    if not customer_dir.is_dir():
        raise FileNotFoundError(f"Customer collateral folder not found: {customer_dir}")

    csv_path = customer_dir / "ar_aging.csv"
    playbook_path = customer_dir / "playbook.md"
    templates_dir = customer_dir / "templates"

    if not csv_path.is_file():
        raise FileNotFoundError(f"Missing required AR aging CSV: {csv_path}")
    if not playbook_path.is_file():
        raise FileNotFoundError(f"Missing required playbook file: {playbook_path}")

    active_provider = provider if provider is not None else default_provider()

    # 1. Column mapping
    mapping_result = map_csv_file(csv_path, provider=active_provider)

    # 2. Row cleaning and validation
    validation_result = validate_csv_file(csv_path, mapping_result.mapping)

    # Discover template filenames so playbook parsing can link template IDs accurately.
    known_template_ids = (
        [p.stem for p in sorted(templates_dir.glob("*.txt"))]
        if templates_dir.is_dir()
        else []
    )

    # 3. Playbook extraction
    playbook_result = parse_playbook_file(
        playbook_path,
        known_template_ids=known_template_ids,
        provider=active_provider,
    )

    # 4. Template extraction and placeholder normalization
    template_result = extract_templates_dir(templates_dir, provider=active_provider)

    # 5. Collect review items and cross-check template references
    review_items: list[ReviewItem] = []
    review_items.extend(mapping_result.review_items)
    review_items.extend(playbook_result.review_items)
    review_items.extend(template_result.review_items)

    extracted_template_ids = {tpl.id for tpl in template_result.templates}
    for step in playbook_result.dunning_steps:
        if step.template_id and step.template_id not in extracted_template_ids:
            review_items.append(
                ReviewItem(
                    field="dunning_steps.template_id",
                    proposed_value=step.template_id,
                    reason=(
                        f"Dunning step at day {step.day_offset} references template "
                        f"'{step.template_id}', which was not found in templates/."
                    ),
                    confidence=0.2,
                    source=f"playbook.md (day_offset={step.day_offset})",
                )
            )

    # 6. Validate final AccountConfig via Pydantic v2
    config = AccountConfig(
        company=playbook_result.company,
        payment_terms_days=playbook_result.payment_terms_days,
        escalation_contact=playbook_result.escalation_contact,
        dunning_steps=playbook_result.dunning_steps,
        templates=template_result.templates,
        ar_field_mapping=mapping_result.mapping,
        review_items=review_items,
    )

    # 7. Write outputs if requested
    if out_dir is not None:
        write_pipeline_outputs(
            out_dir=out_dir,
            config=config,
            report=validation_result.report,
            clean_rows=validation_result.clean_rows,
        )

    return config, validation_result.report
