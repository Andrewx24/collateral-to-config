"""FastAPI intake. Optional extra: pip install -e '.[api]'.

POST /onboard accepts a playbook, one or more templates, and a CSV.
GET /schema returns the JSON Schema of AccountConfig.
The response config matches the CLI for the same files.
"""

import tempfile
from pathlib import Path

from collateral_to_config.pipeline import PipelineError, build_config
from collateral_to_config.schema import AccountConfig

try:
    from fastapi import FastAPI, File, HTTPException, UploadFile
except ImportError:  # pragma: no cover - exercised only without the api extra
    FastAPI = None
    File = None
    HTTPException = None
    UploadFile = None


def create_app():
    if FastAPI is None or UploadFile is None:
        raise RuntimeError("Install the api extra: pip install -e '.[api]'")

    app = FastAPI(title="collateral-to-config", version="0.1.0")

    @app.get("/schema")
    def schema() -> dict:
        return AccountConfig.model_json_schema()

    @app.post("/onboard")
    async def onboard(
        playbook: UploadFile = File(...),
        csv: UploadFile = File(...),
        templates: list[UploadFile] = File(...),
    ) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "playbook.md").write_bytes(await playbook.read())
            csv_name = Path(csv.filename or "ar_aging.csv").name
            if not csv_name.endswith(".csv"):
                csv_name = "ar_aging.csv"
            (root / csv_name).write_bytes(await csv.read())
            template_dir = root / "templates"
            template_dir.mkdir()
            if not templates:
                raise HTTPException(status_code=400, detail="at least one template is required")
            for upload in templates:
                name = Path(upload.filename or "template.txt").name
                (template_dir / name).write_bytes(await upload.read())
            try:
                config, report = build_config(root)
            except PipelineError as exc:
                raise HTTPException(status_code=422, detail={"message": str(exc), "field": exc.field}) from exc
        return {
            "config": config.model_dump(mode="json"),
            "data_report": report.model_dump(mode="json"),
            "review_items": [item.model_dump(mode="json") for item in config.review_items],
        }

    return app
