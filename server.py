"""Cloud Run FastAPI server serving the ADK Web UI, API, and Cloud Trace telemetry."""

from __future__ import annotations

import os
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from google.adk.cli.fast_api import get_fast_api_app

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.logging import configure_structured_logging, get_logger
from vehicle_advisor.observability.tracing import configure_tracing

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
    """Liveness endpoint for Cloud Run health checks."""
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
        enable_cloud_dlp=settings.enable_cloud_dlp,
    )
    uvicorn.run(app, host="0.0.0.0", port=port)
