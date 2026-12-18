from fastapi.testclient import TestClient

from collateral_to_config.api import create_app
from collateral_to_config.pipeline import build_config
from tests.conftest import EXAMPLES


def test_onboard_matches_the_library_and_schema_is_published():
    folder = EXAMPLES / "acme"
    config, report = build_config(folder)
    files = [
        ("playbook", ("playbook.md", (folder / "playbook.md").read_bytes(), "text/markdown")),
        ("csv", ("ar_aging.csv", (folder / "ar_aging.csv").read_bytes(), "text/csv")),
    ]
    for path in sorted((folder / "templates").glob("*.txt")):
        files.append(("templates", (path.name, path.read_bytes(), "text/plain")))
    client = TestClient(create_app())
    response = client.post("/onboard", files=files)
    assert response.status_code == 200
    body = response.json()
    assert body["config"] == config.model_dump(mode="json")
    assert body["data_report"] == report.model_dump(mode="json")
    assert body["review_items"] == [item.model_dump(mode="json") for item in config.review_items]
    schema = client.get("/schema")
    assert schema.status_code == 200
    assert "payment_terms_days" in schema.json()["properties"]
    assert "dunning_steps" in schema.json()["properties"]


def test_globex_api_matches_too():
    folder = EXAMPLES / "globex"
    config, _report = build_config(folder)
    files = [
        ("playbook", ("playbook.md", (folder / "playbook.md").read_bytes(), "text/markdown")),
        ("csv", ("ar_aging.csv", (folder / "ar_aging.csv").read_bytes(), "text/csv")),
    ]
    for path in sorted((folder / "templates").glob("*.txt")):
        files.append(("templates", (path.name, path.read_bytes(), "text/plain")))
    response = TestClient(create_app()).post("/onboard", files=files)
    assert response.status_code == 200
    assert response.json()["config"]["payment_terms_days"] == config.payment_terms_days
    assert response.json()["config"]["dunning_steps"] == [
        step.model_dump(mode="json") for step in config.dunning_steps
    ]
