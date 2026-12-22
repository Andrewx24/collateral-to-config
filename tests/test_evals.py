"""Tests for the evaluation harness and quality gates."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from collateral_to_config.pipeline import build_config
from collateral_to_config.schema import AccountConfig

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_eval_module():
    spec = importlib.util.spec_from_file_location("run_evals", REPO_ROOT / "evals" / "run_evals.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_run_evals_passes_offline() -> None:
    eval_mod = _load_eval_module()
    scores, passed = eval_mod.run_evals()

    assert passed is True
    assert len(scores) == 2
    for score in scores:
        assert score.overall >= 0.9
        assert score.required_field_failures == []


def test_score_customer_flags_wrong_required_field() -> None:
    eval_mod = _load_eval_module()
    expected = json.loads((REPO_ROOT / "evals" / "expected" / "acme.json").read_text())
    config, report = build_config(REPO_ROOT / "examples" / "acme")

    wrong_data = config.model_dump()
    wrong_data["payment_terms_days"] = 99
    wrong_cfg = AccountConfig.model_validate(wrong_data)

    score = eval_mod.score_customer(expected, wrong_cfg, report)
    assert score.payment_terms == 0.0
    assert any("payment_terms_days" in err for err in score.required_field_failures)
