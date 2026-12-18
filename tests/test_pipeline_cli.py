import json
import subprocess
import sys
import urllib.request

import pytest

from collateral_to_config.cli import main
from collateral_to_config.pipeline import PipelineError, build_config
from collateral_to_config.review import apply_decisions, load_config, review_interactive, write_review
from tests.conftest import EXAMPLES, ROOT


def test_both_samples_build_offline(tmp_path):
    for name, terms, email in (
        ("acme", 30, "escalate@acme.example"),
        ("globex", 45, "ar-lead@globex.example"),
    ):
        out = tmp_path / name
        config, report = build_config(EXAMPLES / name, out=out)
        assert config.payment_terms_days == terms
        assert config.escalation_contact == email
        assert config.company == {"acme": "Acme Industrial Supply", "globex": "Globex Robotics"}[name]
        assert len(config.ar_field_mapping) == 6
        assert report.rows_valid == 19
        assert (out / "config.json").is_file()
        assert (out / "data_report.json").is_file()
        assert (out / "clean_ar.csv").is_file()
        assert (out / "review.json").is_file()
        loaded = json.loads((out / "config.json").read_text(encoding="utf-8"))
        assert loaded["payment_terms_days"] == terms


def test_cli_default_form_writes_config_json(tmp_path, capsys):
    out = tmp_path / "config.json"
    code = main([str(EXAMPLES / "acme"), "--out", str(out)])
    captured = capsys.readouterr()
    assert code == 0
    assert out.is_file()
    assert (tmp_path / "clean_ar.csv").is_file()
    assert "Review items:" in captured.out
    assert "Bad rows: 6 of 25" in captured.out
    assert "Net 30" in captured.out


def test_build_subcommand(tmp_path):
    out = tmp_path / "bundle"
    assert main(["build", str(EXAMPLES / "globex"), "--out", str(out)]) == 0
    assert (out / "config.json").is_file()


def test_offline_path_does_not_call_the_network(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def boom(*_args, **_kwargs):
        raise AssertionError("network call")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    first, first_report = build_config(EXAMPLES / "acme")
    second, second_report = build_config(EXAMPLES / "globex")
    assert first.payment_terms_days == 30
    assert second.payment_terms_days == 45
    assert first_report.rows_total == 25
    assert second_report.rows_valid == 19


def test_review_accept_clears_the_queue(tmp_path):
    out = tmp_path / "acme"
    build_config(EXAMPLES / "acme", out=out)
    _path, config = load_config(out)
    decisions = [
        {"field": item.field, "source": item.source or "", "action": "accept"} for item in config.review_items
    ]
    updated, corrections = apply_decisions(config, decisions)
    write_review(out, updated, corrections)
    assert updated.review_items == []
    assert json.loads((out / "corrections.json").read_text(encoding="utf-8"))
    reloaded, _corrections = apply_decisions(load_config(out)[1], [])
    assert reloaded.escalation_contact == "escalate@acme.example"


def test_review_edit_rejects_a_bad_email_and_leaves_the_file(tmp_path):
    out = tmp_path / "acme"
    build_config(EXAMPLES / "acme", out=out)
    original = (out / "config.json").read_text(encoding="utf-8")
    _path, config = load_config(out)
    config.review_items.append(
        config.review_items[0].model_copy(
            update={"field": "escalation_contact", "proposed_value": "escalate@acme.example", "source": "playbook.md:7"}
        )
    )
    with pytest.raises(PipelineError):
        apply_decisions(
            config,
            [{"field": "escalation_contact", "source": "playbook.md:7", "action": "edit", "value": "nope"}],
        )
    assert (out / "config.json").read_text(encoding="utf-8") == original


def test_eval_gate_passes():
    result = subprocess.run(
        [sys.executable, str(ROOT / "evals" / "run_evals.py")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "mean overall 1.00" in result.stdout


def test_review_command_accepts_from_input(tmp_path):
    out = tmp_path / "acme"
    build_config(EXAMPLES / "acme", out=out)
    answers = iter(["a", "a", "a", "a", "a"])
    review_interactive(out, input_fn=lambda _prompt: next(answers), output_fn=lambda _line: None)
    config = load_config(out)[1]
    assert config.review_items == []
