"""Command-line interface for collateral-to-config."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from collateral_to_config.pipeline import build_config
from collateral_to_config.review import run_review
from collateral_to_config.schema import AccountConfig, DataReport


def _format_build_summary(config: AccountConfig, report: DataReport, out_dir: Path) -> str:
    filled_parts = [
        f"payment_terms={config.payment_terms_days}d"
        if config.payment_terms_days is not None
        else "payment_terms=MISSING",
        f"escalation={config.escalation_contact or 'MISSING'}",
        f"dunning_steps={len(config.dunning_steps)}",
        f"templates={len(config.templates)}",
        f"ar_columns_mapped={len(config.ar_field_mapping)}/6",
    ]
    lines = [
        f"Company      : {config.company}",
        f"Fields filled: {', '.join(filled_parts)}",
        f"Review items : {len(config.review_items)}",
        (
            f"AR data rows : {report.clean_rows}/{report.total_rows} clean, "
            f"{report.bad_rows} bad row(s) ({len(report.issues)} issue(s))"
        ),
        f"Outputs      : {out_dir}",
    ]
    if config.review_items:
        lines.append("Pending review:")
        for item in config.review_items:
            lines.append(f"  - {item.field} (conf={item.confidence:.2f}): {item.source}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="collateral-to-config",
        description="Convert AR onboarding collateral into validated account configuration.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_cmd = subparsers.add_parser(
        "build",
        help="Build config.json, data_report.json, clean_ar.csv, and review.json from a folder.",
    )
    build_cmd.add_argument(
        "folder",
        type=Path,
        help="Path to customer collateral folder containing playbook.md, templates/, ar_aging.csv.",
    )
    build_cmd.add_argument(
        "--out",
        required=True,
        type=Path,
        help="Output directory for generated config and data reports.",
    )

    review_cmd = subparsers.add_parser(
        "review",
        help="Interactively walk review items in an output directory and save corrections.json.",
    )
    review_cmd.add_argument(
        "out_dir",
        type=Path,
        help="Output directory created by `collateral-to-config build`.",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "build":
            config, report = build_config(args.folder, out_dir=args.out)
            print(_format_build_summary(config, report, args.out))
            return 0

        if args.command == "review":
            run_review(args.out_dir)
            return 0
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
