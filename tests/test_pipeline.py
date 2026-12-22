"""End-to-end offline snapshot tests for the onboarding pipeline."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from collateral_to_config.pipeline import build_config
from collateral_to_config.schema import AccountConfig, DataReport

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_acme_pipeline_snapshot_offline(tmp_path: Path) -> None:
    out_dir = tmp_path / "acme_out"
    config, report = build_config(REPO_ROOT / "examples" / "acme", out_dir=out_dir)

    assert config.company == "Acme Industrial Supply"
    assert config.payment_terms_days == 30
    assert config.escalation_contact == "ar-escalations@acme-industrial.example"
    assert [(s.day_offset, s.channel, s.template_id) for s in config.dunning_steps] == [
        (-3, "email", "gentle_reminder"),
        (7, "email", "first_overdue"),
        (21, "call", None),
        (30, "email", "final_notice"),
        (45, "escalation", None),
    ]
    assert {t.id for t in config.templates} == {
        "gentle_reminder",
        "first_overdue",
        "final_notice",
    }
    assert config.ar_field_mapping == {
        "invoice_number": "Inv #",
        "customer_name": "Cust Name",
        "customer_email": "Billing Email",
        "invoice_date": "Inv Date",
        "due_date": "Payment Due",
        "amount_due": "Bal Due",
    }
    assert len(config.review_items) == 1
    assert "strategic enterprise accounts" in config.review_items[0].source

    assert report.total_rows == 10
    assert report.clean_rows == 5
    assert report.bad_rows == 5

    # Verify all four output files exist and round-trip cleanly
    assert (out_dir / "config.json").is_file()
    assert (out_dir / "data_report.json").is_file()
    assert (out_dir / "clean_ar.csv").is_file()
    assert (out_dir / "review.json").is_file()

    reloaded_cfg = AccountConfig.model_validate_json((out_dir / "config.json").read_text())
    assert reloaded_cfg == config

    reloaded_report = DataReport.model_validate_json((out_dir / "data_report.json").read_text())
    assert reloaded_report == report

    review_payload = json.loads((out_dir / "review.json").read_text())
    assert len(review_payload) == 1

    with (out_dir / "clean_ar.csv").open(newline="") as f:
        clean_rows = list(csv.DictReader(f))
    assert len(clean_rows) == 5
    assert clean_rows[0]["invoice_number"] == "INV-1001"
    assert clean_rows[0]["amount_due"] == "1234.50"


def test_globex_pipeline_snapshot_offline(tmp_path: Path) -> None:
    out_dir = tmp_path / "globex_out"
    config, report = build_config(REPO_ROOT / "examples" / "globex", out_dir=out_dir)

    assert config.company == "Globex Freight & Supply"
    assert config.payment_terms_days == 45
    assert config.escalation_contact == "collections-lead@globex-freight.example"
    assert [(s.day_offset, s.channel, s.template_id) for s in config.dunning_steps] == [
        (-5, "email", "upcoming_due"),
        (1, "email", "past_due_1"),
        (14, "call", None),
        (30, "email", "demand_letter"),
        (60, "escalation", None),
    ]
    assert {t.id for t in config.templates} == {
        "upcoming_due",
        "past_due_1",
        "demand_letter",
    }
    assert config.ar_field_mapping == {
        "invoice_number": "Invoice Ref",
        "customer_name": "Account",
        "customer_email": "AP Contact",
        "invoice_date": "Issued On",
        "due_date": "Maturity Date",
        "amount_due": "Open Balance",
    }
    assert len(config.review_items) == 1
    assert "Pause outreach" in config.review_items[0].source

    assert report.total_rows == 9
    assert report.clean_rows == 4
    assert report.bad_rows == 5

    with (out_dir / "clean_ar.csv").open(newline="") as f:
        clean_rows = list(csv.DictReader(f))
    assert len(clean_rows) == 4
    assert {r["invoice_number"] for r in clean_rows} == {
        "GLX-201",
        "GLX-202",
        "GLX-207",
        "GLX-208",
    }
