"""Tests for interactive review queue and CLI entry points."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from collateral_to_config.cli import main
from collateral_to_config.pipeline import build_config
from collateral_to_config.review import run_review
from collateral_to_config.schema import AccountConfig, ReviewItem

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_cli_build_prints_summary_and_writes_outputs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    out_dir = tmp_path / "acme_cli_out"
    code = main(["build", str(REPO_ROOT / "examples" / "acme"), "--out", str(out_dir)])
    assert code == 0

    stdout = capsys.readouterr().out
    assert "Acme Industrial Supply" in stdout
    assert "Review items : 1" in stdout
    assert "5/10 clean, 5 bad row(s)" in stdout
    assert (out_dir / "config.json").is_file()
    assert (out_dir / "data_report.json").is_file()
    assert (out_dir / "clean_ar.csv").is_file()
    assert (out_dir / "review.json").is_file()


def test_review_queue_accept_edit_skip_revalidates_and_writes_corrections(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "review_case"
    config, _ = build_config(REPO_ROOT / "examples" / "acme", out_dir=out_dir)

    # Inject two additional review items (escalation_contact & payment_terms_days)
    # so we exercise accept, edit (with an invalid attempt first), and skip.
    data = config.model_dump()
    data["escalation_contact"] = None
    data["payment_terms_days"] = None
    data["review_items"] = [
        ReviewItem(
            field="payment_terms_days",
            proposed_value=30,
            reason="Confirm Net 30",
            confidence=0.6,
            source="playbook.md:L4",
        ).model_dump(),
        ReviewItem(
            field="escalation_contact",
            proposed_value=None,
            reason="Missing escalation email",
            confidence=0.0,
            source="playbook.md",
        ).model_dump(),
        config.review_items[0].model_dump(),
    ]
    (out_dir / "config.json").write_text(
        AccountConfig.model_validate(data).model_dump_json(indent=2),
        encoding="utf-8",
    )
    (out_dir / "review.json").write_text(
        json.dumps(data["review_items"], indent=2),
        encoding="utf-8",
    )

    answers = iter(
        [
            "a",  # Accept payment_terms_days = 30
            "e",  # Edit escalation_contact
            "not-an-email",  # Fails Pydantic email check -> re-prompted!
            "e",  # Retry edit
            "escalations@acme-industrial.example",  # Valid email!
            "s",  # Skip ambiguous playbook policy item
        ]
    )
    printed: list[str] = []

    updated, decisions = run_review(
        out_dir,
        input_fn=lambda _prompt: next(answers),
        output_fn=printed.append,
    )

    assert updated.payment_terms_days == 30
    assert updated.escalation_contact == "escalations@acme-industrial.example"
    assert len(updated.review_items) == 1
    assert updated.review_items[0].field == "playbook.policy"

    assert any("Validation error" in line for line in printed)

    # Verify files on disk updated cleanly
    reloaded = AccountConfig.model_validate_json((out_dir / "config.json").read_text())
    assert reloaded.payment_terms_days == 30
    assert reloaded.escalation_contact == "escalations@acme-industrial.example"
    assert len(reloaded.review_items) == 1

    corrections = json.loads((out_dir / "corrections.json").read_text())
    assert len(corrections) == 3
    assert [c["decision"] for c in corrections] == ["accept", "edit", "skip"]
    assert len(decisions) == 3
