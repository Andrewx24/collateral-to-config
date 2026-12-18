"""Build an AccountConfig from a collateral folder.

Discovers the playbook, the templates directory, and the CSV, then maps
columns, validates rows, and extracts the playbook and templates. The LLM
path runs only when the provider is not the offline rule provider. Outputs
are config.json, data_report.json, clean_ar.csv, and review.json.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from collateral_to_config.extract import apply_llm
from collateral_to_config.llm import Provider, RuleBasedProvider, default_provider
from collateral_to_config.mapping import map_columns
from collateral_to_config.playbook import extract_playbook
from collateral_to_config.schema import AccountConfig, DataReport, ReviewItem
from collateral_to_config.templates import extract_template
from collateral_to_config.validate import read_csv, validate_rows, write_clean_csv


class PipelineError(Exception):
    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


def discover(folder: Path) -> tuple[Path, Path, list[Path]]:
    if not folder.is_dir():
        raise PipelineError(f"collateral folder does not exist: {folder}")
    playbooks = sorted(path for path in folder.glob("*.md") if path.is_file())
    csvs = sorted(path for path in folder.glob("*.csv") if path.is_file())
    template_dir = folder / "templates"
    templates = sorted(template_dir.glob("*.txt")) if template_dir.is_dir() else []
    if len(playbooks) != 1:
        raise PipelineError(
            f"expected one playbook markdown file, found {len(playbooks)}",
            field="playbook",
        )
    if len(csvs) != 1:
        raise PipelineError(f"expected one CSV, found {len(csvs)}", field="csv")
    if not templates:
        raise PipelineError("expected at least one template in templates/", field="templates")
    return playbooks[0], csvs[0], templates


def resolve_output(out: str | Path) -> dict[str, Path]:
    path = Path(out)
    if path.suffix == ".json":
        directory = path.parent
        config_path = path
    else:
        directory = path
        config_path = directory / "config.json"
    directory.mkdir(parents=True, exist_ok=True)
    return {
        "config": config_path,
        "report": directory / "data_report.json",
        "clean": directory / "clean_ar.csv",
        "review": directory / "review.json",
    }


def write_outputs(
    out: str | Path,
    config: AccountConfig,
    report: DataReport,
    clean_rows: list[dict[str, str]],
) -> dict[str, Path]:
    paths = resolve_output(out)
    paths["config"].write_text(config.model_dump_json(indent=2) + "\n", encoding="utf-8")
    paths["report"].write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    write_clean_csv(paths["clean"], clean_rows)
    review_payload = [item.model_dump(mode="json") for item in config.review_items]
    paths["review"].write_text(json.dumps(review_payload, indent=2) + "\n", encoding="utf-8")
    return paths


def _sort_reviews(items: list[ReviewItem]) -> list[ReviewItem]:
    return sorted(items, key=lambda item: (item.source or "", item.field, item.proposed_value or ""))


def build_config(
    folder: str | Path,
    out: str | Path | None = None,
    provider: Provider | None = None,
) -> tuple[AccountConfig, DataReport]:
    """Run the offline pipeline, then the LLM path when a live provider is given.

    With no provider argument and no API keys, the result is the rule-based
    config. Passing the offline provider explicitly does the same.
    """

    root = Path(folder)
    chosen = provider if provider is not None else default_provider()
    playbook_path, csv_path, template_paths = discover(root)
    headers, rows = read_csv(csv_path)
    mapping = map_columns(headers, rows)
    report, clean_rows = validate_rows(rows, mapping.mapping)
    playbook = extract_playbook(playbook_path)
    extracted = [extract_template(path) for path in template_paths]
    reviews: list[ReviewItem] = []
    reviews.extend(mapping.review_items)
    reviews.extend(playbook.review_items)
    for item in extracted:
        reviews.extend(item.review_items)

    if not isinstance(chosen, RuleBasedProvider):
        playbook_text = playbook_path.read_text(encoding="utf-8")
        playbook, extracted, mapping, reviews = apply_llm(
            chosen,
            playbook,
            extracted,
            mapping,
            reviews,
            headers,
            playbook_text,
        )
        report, clean_rows = validate_rows(rows, mapping.mapping)

    company = playbook.company or root.name
    if playbook.company is None:
        reviews.append(
            ReviewItem(
                field="company",
                reason="Company name was not in the playbook; the folder name was used",
                confidence=0.3,
                proposed_value=company,
                source=playbook.filename,
            )
        )
    if playbook.payment_terms_days is None:
        raise PipelineError("payment terms were not found in the playbook", field="payment_terms_days")
    if not playbook.escalation_contact:
        raise PipelineError("escalation contact was not found in the playbook", field="escalation_contact")

    reviews = _sort_reviews(reviews)
    templates = sorted((item.template for item in extracted), key=lambda item: item.id)
    try:
        config = AccountConfig(
            company=company,
            payment_terms_days=playbook.payment_terms_days,
            escalation_contact=playbook.escalation_contact,
            dunning_steps=playbook.dunning_steps,
            templates=templates,
            ar_field_mapping=mapping.mapping,
            review_items=reviews,
            field_sources=playbook.field_sources,
        )
    except ValidationError as exc:
        err = exc.errors()[0]
        field_name = ".".join(str(part) for part in err["loc"]) or "config"
        raise PipelineError(f"{field_name}: {err['msg']}", field=field_name) from exc

    if out is not None:
        write_outputs(out, config, report, clean_rows)
    return config, report
