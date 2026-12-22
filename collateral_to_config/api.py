"""Optional FastAPI HTTP interface for collateral-to-config.

Install optional dependencies with:
    pip install "collateral-to-config[api]"
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

try:
    from fastapi import FastAPI, File, HTTPException, UploadFile
except ImportError as exc:  # pragma: no cover - only triggered without [api] extra
    raise ImportError(
        "FastAPI is required to use collateral_to_config.api. "
        "Install with: pip install 'collateral-to-config[api]'"
    ) from exc

from collateral_to_config.pipeline import build_config
from collateral_to_config.schema import AccountConfig


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="collateral-to-config",
        version="0.1.0",
        description="Convert messy AR onboarding collateral into validated account configs.",
    )

    @app.get("/schema")
    def get_schema() -> dict[str, Any]:
        """Return the JSON Schema for AccountConfig."""
        return AccountConfig.model_json_schema()

    @app.post("/onboard")
    async def onboard(
        playbook: UploadFile = File(..., description="Customer collections playbook.md"),
        csv: UploadFile = File(..., description="Customer AR aging export (ar_aging.csv)"),
        templates: list[UploadFile] = File(
            default=[],
            description="Collection email template .txt files",
        ),
    ) -> dict[str, Any]:
        """Run the onboarding pipeline on uploaded collateral files."""
        with tempfile.TemporaryDirectory(prefix="c2c_onboard_") as tmp:
            root = Path(tmp)
            (root / "playbook.md").write_bytes(await playbook.read())
            (root / "ar_aging.csv").write_bytes(await csv.read())

            templates_dir = root / "templates"
            templates_dir.mkdir(parents=True, exist_ok=True)
            for idx, upload in enumerate(templates):
                raw_name = upload.filename or f"template_{idx + 1}.txt"
                safe_name = Path(raw_name).name
                if not safe_name.endswith(".txt"):
                    safe_name = f"{safe_name}.txt"
                (templates_dir / safe_name).write_bytes(await upload.read())

            try:
                config, report = build_config(root)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "config": config.model_dump(),
            "data_report": report.model_dump(),
            "review_items": [item.model_dump() for item in config.review_items],
        }

    return app


app = create_app()
