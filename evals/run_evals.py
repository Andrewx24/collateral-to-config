#!/usr/bin/env python3
"""Score the offline pipeline against the hand-labeled expected configs.

The run fails when the overall score drops below 0.9, a required field is
wrong, an expected dunning step is missing, or a planted bad row is missed.
`--llm` also runs the live provider when an API key is set. That pass is
manual (see the LLM eval workflow) and does not change the offline gate.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collateral_to_config.llm import RuleBasedProvider  # noqa: E402
from collateral_to_config.pipeline import build_config  # noqa: E402

THRESHOLD = 0.9
REQUIRED_MAPPING = ("invoice_number", "customer_name", "customer_email", "invoice_date")
COMPONENTS = (
    "payment_terms",
    "escalation",
    "company",
    "dunning",
    "templates",
    "mapping",
    "bad_rows",
    "review",
)


def _f1(expected: set, actual: set) -> tuple[float, float]:
    if not expected and not actual:
        return 1.0, 1.0
    if not expected or not actual:
        return 0.0, 0.0
    overlap = len(expected & actual)
    precision = overlap / len(actual)
    recall = overlap / len(expected)
    if precision + recall == 0:
        return 0.0, recall
    return 2 * precision * recall / (precision + recall), recall


def score_customer(name: str) -> dict:
    config, report = build_config(ROOT / "examples" / name, provider=RuleBasedProvider())
    expected = json.loads((ROOT / "evals" / "expected" / f"{name}.json").read_text(encoding="utf-8"))
    scores: dict[str, float] = {}
    misses: list[str] = []

    scores["payment_terms"] = float(config.payment_terms_days == expected["payment_terms_days"])
    if not scores["payment_terms"]:
        misses.append(
            f"payment_terms_days expected {expected['payment_terms_days']} got {config.payment_terms_days}"
        )
    scores["escalation"] = float(config.escalation_contact == expected["escalation_contact"])
    if not scores["escalation"]:
        misses.append(
            f"escalation_contact expected {expected['escalation_contact']} got {config.escalation_contact}"
        )
    scores["company"] = float(config.company == expected["company"])
    if not scores["company"]:
        misses.append(f"company expected {expected['company']} got {config.company}")

    expected_steps = {
        (step["day_offset"], step["channel"], step["template_id"]) for step in expected["dunning_steps"]
    }
    actual_steps = {(step.day_offset, step.channel, step.template_id) for step in config.dunning_steps}
    scores["dunning"], _recall = _f1(expected_steps, actual_steps)
    missing_steps = expected_steps - actual_steps
    if missing_steps:
        misses.append(f"missing dunning steps {sorted(missing_steps)}")

    template_scores = []
    for template_id, variables in expected["templates"].items():
        found = next((item for item in config.templates if item.id == template_id), None)
        template_scores.append(float(found is not None and found.variables == variables))
    extra = [item.id for item in config.templates if item.id not in expected["templates"]]
    if extra:
        template_scores.append(0.0)
    scores["templates"] = sum(template_scores) / len(template_scores)

    mapping_hits = [
        config.ar_field_mapping.get(field) == column for field, column in expected["ar_field_mapping"].items()
    ]
    scores["mapping"] = sum(mapping_hits) / len(mapping_hits)
    for field in REQUIRED_MAPPING:
        if config.ar_field_mapping.get(field) != expected["ar_field_mapping"][field]:
            misses.append(
                f"ar_field_mapping.{field} expected {expected['ar_field_mapping'][field]!r} "
                f"got {config.ar_field_mapping.get(field)!r}"
            )

    expected_rows = {(row["row"], row["problem"]) for row in expected["bad_rows"]}
    actual_rows = {(issue.row, issue.problem) for issue in report.issues}
    scores["bad_rows"], bad_recall = _f1(expected_rows, actual_rows)
    if bad_recall < 1:
        misses.append(f"missed bad rows {sorted(expected_rows - actual_rows)}")

    expected_reviews = {
        (item["field"], item["source"], item["proposed_value"]) for item in expected["review_items"]
    }
    actual_reviews = {
        (item.field, item.source or "", item.proposed_value or "") for item in config.review_items
    }
    scores["review"], _review_recall = _f1(expected_reviews, actual_reviews)

    scores["overall"] = sum(scores[name] for name in COMPONENTS) / len(COMPONENTS)
    return {"name": name, "scores": scores, "misses": misses, "config": config}


def _print_table(results: list[dict]) -> None:
    header = f"{'customer':<10}" + "".join(f"{name:>14}" for name in (*COMPONENTS, "overall"))
    print(header)
    print("-" * len(header))
    for result in results:
        row = f"{result['name']:<10}"
        for name in (*COMPONENTS, "overall"):
            row += f"{result['scores'][name]:>14.2f}"
        print(row)
    if len(results) > 1:
        mean = sum(result["scores"]["overall"] for result in results) / len(results)
        print(f"mean overall {mean:.2f}")


def _llm_note() -> int:
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY")):
        print("No API key set; LLM path skipped.")
        return 0
    print("LLM path:")
    for name in ("acme", "globex"):
        offline, _report = build_config(ROOT / "examples" / name, provider=RuleBasedProvider())
        live, _live_report = build_config(ROOT / "examples" / name)
        offline_reviews = {(item.field, item.source, item.proposed_value) for item in offline.review_items}
        live_reviews = {(item.field, item.source, item.proposed_value) for item in live.review_items}
        resolved = len(offline_reviews - live_reviews)
        print(f"  {name}: resolved {resolved} offline review item(s); live review count {len(live.review_items)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score collateral-to-config against labeled examples")
    parser.add_argument("--llm", action="store_true", help="Also run the live LLM path when a key is set")
    args = parser.parse_args(argv)
    names = sorted(path.stem for path in (ROOT / "evals" / "expected").glob("*.json"))
    results = [score_customer(name) for name in names]
    _print_table(results)
    failed = False
    for result in results:
        if result["scores"]["overall"] < THRESHOLD or result["misses"]:
            failed = True
            for miss in result["misses"]:
                print(f"REQUIRED MISS {result['name']}: {miss}", file=sys.stderr)
            if result["scores"]["overall"] < THRESHOLD and not result["misses"]:
                print(
                    f"REQUIRED MISS {result['name']}: overall {result['scores']['overall']:.2f} < {THRESHOLD}",
                    file=sys.stderr,
                )
    if args.llm:
        _llm_note()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
