"""FastAPI server that runs the ADK Web UI and API on Cloud Run."""

from __future__ import annotations

import os
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from google.adk.cli.fast_api import get_fast_api_app

from vehicle_advisor.config import get_settings
from vehicle_advisor.telemetry import (
    configure_structured_logging,
    configure_tracing,
    get_logger,
)

configure_structured_logging()
configure_tracing()
logger = get_logger(__name__)

AGENTS_DIR = str(Path(__file__).resolve().parent)
settings = get_settings()

app: FastAPI = get_fast_api_app(
    agents_dir=AGENTS_DIR,
    session_service_uri=settings.session_service_uri,
    allow_origins=["*"],
    web=True,
    trace_to_cloud=settings.enable_cloud_trace,
    otel_to_cloud=settings.enable_cloud_trace,
)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    """Simple health check endpoint for Cloud Run."""
    return {
        "status": "ok",
        "service": "vehicle-maintenance-advisor",
        "fast_model": settings.models.fast_model,
        "reasoning_model": settings.models.reasoning_model,
    }


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    logger.info(
        "starting_vehicle_advisor_server",
        port=port,
        session_service_uri=settings.session_service_uri,
        trace_to_cloud=settings.enable_cloud_trace,
        model_armor_enabled=bool(settings.model_armor_template),
    )
    uvicorn.run(app, host="0.0.0.0", port=port)
