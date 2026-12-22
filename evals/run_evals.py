"""Evaluation harness for collateral-to-config.

Scores per-field accuracy (payment terms, escalation contact, each dunning step,
template variables, column mapping), bad-row recall, and review-item precision.
Exits non-zero if the overall score falls below 0.9 or any required field is wrong.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from collateral_to_config.llm import Provider
from collateral_to_config.pipeline import build_config
from collateral_to_config.schema import REQUIRED_AR_FIELDS, AccountConfig, DataReport

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_DIR = Path(__file__).resolve().parent / "expected"
MIN_OVERALL_SCORE = 0.9


@dataclass
class CustomerEvalScore:
    """Detailed evaluation metrics for a single customer fixture."""

    customer: str
    payment_terms: float
    escalation_contact: float
    dunning_steps: float
    template_variables: float
    column_mapping: float
    bad_row_recall: float
    review_item_precision: float
    required_field_failures: list[str]

    @property
    def overall(self) -> float:
        metrics = (
            self.payment_terms,
            self.escalation_contact,
            self.dunning_steps,
            self.template_variables,
            self.column_mapping,
            self.bad_row_recall,
            self.review_item_precision,
        )
        return sum(metrics) / len(metrics)


def score_customer(
    expected: dict[str, Any],
    config: AccountConfig,
    report: DataReport,
) -> CustomerEvalScore:
    """Compare actual (config, report) against a hand-written expected fixture."""
    exp_cfg = expected["expected_config"]
    required_failures: list[str] = []

    # 1. Payment terms (required)
    pt_ok = config.payment_terms_days == exp_cfg["payment_terms_days"]
    payment_terms_score = 1.0 if pt_ok else 0.0
    if not pt_ok:
        required_failures.append(
            f"payment_terms_days: expected {exp_cfg['payment_terms_days']}, got {config.payment_terms_days}"
        )

    # 2. Escalation contact (required)
    esc_ok = config.escalation_contact == exp_cfg["escalation_contact"]
    escalation_score = 1.0 if esc_ok else 0.0
    if not esc_ok:
        required_failures.append(
            f"escalation_contact: expected {exp_cfg['escalation_contact']!r}, "
            f"got {config.escalation_contact!r}"
        )

    # 3. Dunning steps (per-step accuracy)
    exp_steps = [
        (s["day_offset"], s["channel"], s.get("template_id"))
        for s in exp_cfg["dunning_steps"]
    ]
    act_steps = [
        (s.day_offset, s.channel, s.template_id)
        for s in config.dunning_steps
    ]
    if not exp_steps and not act_steps:
        dunning_score = 1.0
    else:
        matched_steps = sum(1 for step in exp_steps if step in act_steps)
        dunning_score = matched_steps / max(len(exp_steps), len(act_steps))

    # 4. Template variables (per-template variable accuracy)
    exp_templates: dict[str, list[str]] = exp_cfg["templates"]
    act_templates = {t.id: set(t.variables) for t in config.templates}
    all_tpl_ids = set(exp_templates.keys()) | set(act_templates.keys())
    if not all_tpl_ids:
        template_var_score = 1.0
    else:
        per_tpl_scores: list[float] = []
        for tpl_id in sorted(all_tpl_ids):
            exp_vars = set(exp_templates.get(tpl_id, []))
            act_vars = act_templates.get(tpl_id, set())
            union = exp_vars | act_vars
            if not union:
                per_tpl_scores.append(1.0)
            else:
                per_tpl_scores.append(len(exp_vars & act_vars) / len(union))
        template_var_score = sum(per_tpl_scores) / len(per_tpl_scores)

    # 5. Column mapping (per-field accuracy + required field checks)
    exp_mapping: dict[str, str] = exp_cfg["ar_field_mapping"]
    matched_cols = 0
    for field_name, expected_col in exp_mapping.items():
        actual_col = config.ar_field_mapping.get(field_name)  # type: ignore[arg-type]
        if actual_col == expected_col:
            matched_cols += 1
        elif field_name in REQUIRED_AR_FIELDS:
            required_failures.append(
                f"ar_field_mapping.{field_name}: expected {expected_col!r}, got {actual_col!r}"
            )
    column_mapping_score = matched_cols / len(exp_mapping) if exp_mapping else 1.0

    # 6. Bad-row recall
    exp_bad = expected.get("expected_bad_rows", [])
    act_issue_keys = {(i.row_number, i.issue_type, i.column) for i in report.issues}
    act_issue_pairs = {(i.row_number, i.issue_type) for i in report.issues}
    if not exp_bad:
        bad_row_recall = 1.0
    else:
        recalled = 0
        for row in exp_bad:
            if "column" in row:
                if (row["row_number"], row["issue_type"], row["column"]) in act_issue_keys:
                    recalled += 1
            elif (row["row_number"], row["issue_type"]) in act_issue_pairs:
                recalled += 1
        bad_row_recall = recalled / len(exp_bad)

    # 7. Review-item precision
    exp_reviews = expected.get("expected_review_items", [])
    act_reviews = config.review_items
    if not act_reviews:
        review_precision = 1.0 if not exp_reviews else 0.0
    else:
        matched_reviews = 0
        for item in act_reviews:
            if any(
                item.field == exp_r["field"]
                and exp_r.get("source_contains", "").lower() in item.source.lower()
                for exp_r in exp_reviews
            ):
                matched_reviews += 1
        review_precision = matched_reviews / len(act_reviews)

    return CustomerEvalScore(
        customer=expected["customer"],
        payment_terms=payment_terms_score,
        escalation_contact=escalation_score,
        dunning_steps=dunning_score,
        template_variables=template_var_score,
        column_mapping=column_mapping_score,
        bad_row_recall=bad_row_recall,
        review_item_precision=review_precision,
        required_field_failures=required_failures,
    )


def format_results_table(scores: list[CustomerEvalScore]) -> str:
    """Format per-customer and overall eval scores as an aligned table."""
    headers = [
        "Customer",
        "Terms",
        "Esc Email",
        "Dunning",
        "Templates",
        "Mapping",
        "Bad-Row Rec",
        "Review Prec",
        "Overall",
    ]
    rows = [
        [
            s.customer,
            f"{s.payment_terms:.2f}",
            f"{s.escalation_contact:.2f}",
            f"{s.dunning_steps:.2f}",
            f"{s.template_variables:.2f}",
            f"{s.column_mapping:.2f}",
            f"{s.bad_row_recall:.2f}",
            f"{s.review_item_precision:.2f}",
            f"{s.overall:.2f}",
        ]
        for s in scores
    ]

    if scores:
        mean_row = [
            "OVERALL",
            f"{sum(s.payment_terms for s in scores) / len(scores):.2f}",
            f"{sum(s.escalation_contact for s in scores) / len(scores):.2f}",
            f"{sum(s.dunning_steps for s in scores) / len(scores):.2f}",
            f"{sum(s.template_variables for s in scores) / len(scores):.2f}",
            f"{sum(s.column_mapping for s in scores) / len(scores):.2f}",
            f"{sum(s.bad_row_recall for s in scores) / len(scores):.2f}",
            f"{sum(s.review_item_precision for s in scores) / len(scores):.2f}",
            f"{sum(s.overall for s in scores) / len(scores):.2f}",
        ]
        rows.append(mean_row)

    widths = [
        max(len(headers[i]), *(len(r[i]) for r in rows))
        for i in range(len(headers))
    ]
    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    header_line = "| " + " | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))) + " |"

    lines = [sep, header_line, sep]
    for idx, row in enumerate(rows):
        if idx == len(rows) - 1 and scores:
            lines.append(sep)
        formatted = "| " + " | ".join(
            row[i].ljust(widths[i]) if i == 0 else row[i].rjust(widths[i])
            for i in range(len(headers))
        ) + " |"
        lines.append(formatted)
    lines.append(sep)
    return "\n".join(lines)


def run_evals(
    expected_dir: Path = EXPECTED_DIR,
    repo_root: Path = REPO_ROOT,
    provider: Optional[Provider] = None,
) -> tuple[list[CustomerEvalScore], bool]:
    """Run all eval fixtures and return (scores, passed)."""
    fixture_paths = sorted(expected_dir.glob("*.json"))
    if not fixture_paths:
        raise FileNotFoundError(f"No expected eval fixtures found in {expected_dir}")

    scores: list[CustomerEvalScore] = []
    for path in fixture_paths:
        expected = json.loads(path.read_text(encoding="utf-8"))
        folder = repo_root / expected["folder"]
        config, report = build_config(folder, provider=provider)
        scores.append(score_customer(expected, config, report))

    overall_mean = sum(s.overall for s in scores) / len(scores)
    any_required_failed = any(s.required_field_failures for s in scores)
    passed = (overall_mean >= MIN_OVERALL_SCORE) and not any_required_failed
    return scores, passed


def main() -> int:
    scores, passed = run_evals()
    print(format_results_table(scores))

    for score in scores:
        if score.required_field_failures:
            print(f"\nRequired field failures for {score.customer}:")
            for failure in score.required_field_failures:
                print(f"  - {failure}")

    overall = sum(s.overall for s in scores) / len(scores)
    if not passed:
        print(
            f"\nEVAL FAILED: overall={overall:.2f} (threshold={MIN_OVERALL_SCORE:.2f})",
            file=sys.stderr,
        )
        return 1

    print(f"\nEVAL PASSED: overall={overall:.2f} (threshold={MIN_OVERALL_SCORE:.2f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
