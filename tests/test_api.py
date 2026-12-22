"""Tests for the optional FastAPI /onboard and /schema endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from collateral_to_config.api import create_app  # noqa: E402
from collateral_to_config.cli import main as cli_main  # noqa: E402
from collateral_to_config.schema import AccountConfig  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_schema_endpoint_returns_account_config_json_schema() -> None:
    client = TestClient(create_app())
    resp = client.get("/schema")
    assert resp.status_code == 200
    assert resp.json() == AccountConfig.model_json_schema()


@pytest.mark.parametrize("customer", ["acme", "globex"])
def test_onboard_endpoint_matches_cli_output(
    customer: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    folder = REPO_ROOT / "examples" / customer
    out_dir = tmp_path / f"{customer}_cli"
    assert cli_main(["build", str(folder), "--out", str(out_dir)]) == 0

    cli_config = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
    cli_report = json.loads((out_dir / "data_report.json").read_text(encoding="utf-8"))
    cli_review = json.loads((out_dir / "review.json").read_text(encoding="utf-8"))

    client = TestClient(create_app())
    files: list[tuple[str, tuple[str, bytes, str]]] = [
        ("playbook", ("playbook.md", (folder / "playbook.md").read_bytes(), "text/markdown")),
        ("csv", ("ar_aging.csv", (folder / "ar_aging.csv").read_bytes(), "text/csv")),
    ]
    for tpl_path in sorted((folder / "templates").glob("*.txt")):
        files.append(("templates", (tpl_path.name, tpl_path.read_bytes(), "text/plain")))

    resp = client.post("/onboard", files=files)
    assert resp.status_code == 200
    payload = resp.json()

    assert payload["config"] == cli_config
    assert payload["data_report"] == cli_report
    assert payload["review_items"] == cli_review
