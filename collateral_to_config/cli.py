"""Command line entry.

`collateral-to-config examples/acme --out config.json` builds a config.
`collateral-to-config build <folder> --out <dir>` is the same with a subcommand.
`collateral-to-config review <dir>` walks the review queue.
"""

from __future__ import annotations

import argparse
import sys

from collateral_to_config.pipeline import PipelineError, build_config
from collateral_to_config.review import review_interactive
from collateral_to_config.schema import AccountConfig, DataReport

HELP = """\
usage: collateral-to-config <folder> --out <config.json|dir>
       collateral-to-config build <folder> --out <config.json|dir>
       collateral-to-config review <dir>

Build a validated account config from a collateral folder, or walk the review queue.
"""


def format_summary(config: AccountConfig, report: DataReport, written: str) -> str:
    bad_rows = report.rows_total - report.rows_valid
    lines = [
        config.company,
        f"Payment terms: Net {config.payment_terms_days}",
        f"Escalation: {config.escalation_contact}",
        f"Dunning steps: {len(config.dunning_steps)}",
        f"Templates: {len(config.templates)}",
        f"Mapped fields: {len(config.ar_field_mapping)}",
        f"Review items: {len(config.review_items)}",
        f"Bad rows: {bad_rows} of {report.rows_total}",
        f"Wrote {written}",
    ]
    return "\n".join(lines)


def _cmd_build(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="collateral-to-config", add_help=True)
    parser.add_argument("folder", help="Collateral folder (playbook, templates/, CSV)")
    parser.add_argument("--out", default="out", help="Output directory or config.json path")
    args = parser.parse_args(argv)
    try:
        config, report = build_config(args.folder, out=args.out)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(format_summary(config, report, args.out))
    return 0


def _cmd_review(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="collateral-to-config review")
    parser.add_argument("directory", help="Directory that contains config.json")
    args = parser.parse_args(argv)
    try:
        review_interactive(args.directory)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print(HELP, end="")
        return 0 if args else 2
    if args[0] == "review":
        return _cmd_review(args[1:])
    if args[0] == "build":
        args = args[1:]
    return _cmd_build(args)


if __name__ == "__main__":
    raise SystemExit(main())
