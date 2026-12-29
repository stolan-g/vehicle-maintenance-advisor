"""App settings and model routing.

Reads project IDs, model names, and limits from environment variables so no
secrets or project details are stored in code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = REPO_ROOT / "data" / "synthetic_garage_catalog.json"


@dataclass(frozen=True)
class ModelRoutingConfig:
    """Picks the right Gemini model for each agent role."""

    fast_model: str
    reasoning_model: str

    def model_for_role(self, role: str) -> str:
        """Use Gemini Pro for complex repair planning and Flash for fast steps."""
        if role in {"repair_prioritization_planner", "deep_reasoning"}:
            return self.reasoning_model
        return self.fast_model


@dataclass(frozen=True)
class AppSettings:
    """Runtime settings loaded from environment variables."""

    app_name: str
    gcp_project_id: str
    gcp_location: str
    use_vertex_ai: bool
    firestore_database: str
    firestore_collection: str
    local_memory_path: str
    session_service_uri: str
    model_armor_location: str
    model_armor_template: str
    enable_cloud_trace: bool
    booking_secret_name: str
    audit_salt_secret_name: str
    max_single_booking_usd: float
    compaction_interval: int
    compaction_overlap_size: int
    catalog_path: Path
    models: ModelRoutingConfig


def get_settings() -> AppSettings:
    """Load current settings from environment variables."""
    return AppSettings(
        app_name="vehicle_advisor",
        gcp_project_id=os.getenv("GOOGLE_CLOUD_PROJECT", ""),
        gcp_location=os.getenv("GOOGLE_CLOUD_LOCATION", "global"),
        use_vertex_ai=(
            os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "TRUE").upper() == "TRUE"
        ),
        firestore_database=os.getenv("FIRESTORE_DATABASE", "vehicle-advisor-db"),
        firestore_collection=os.getenv(
            "FIRESTORE_MEMORY_COLLECTION", "vehicle_advisor_memories"
        ),
        local_memory_path=os.getenv(
            "LOCAL_MEMORY_PATH", "/tmp/vehicle_advisor_memories.json"
        ),
        session_service_uri=os.getenv(
            "SESSION_SERVICE_URI",
            "sqlite+aiosqlite:////tmp/vehicle_advisor_sessions.db",
        ),
        model_armor_location=os.getenv("MODEL_ARMOR_LOCATION", "us-central1"),
        model_armor_template=os.getenv("MODEL_ARMOR_TEMPLATE", ""),
        enable_cloud_trace=(
            os.getenv("ENABLE_CLOUD_TRACE", "false").lower() == "true"
        ),
        booking_secret_name=os.getenv(
            "BOOKING_PARTNER_SECRET_NAME", "vehicle-advisor-booking-token"
        ),
        audit_salt_secret_name=os.getenv(
            "AUDIT_SALT_SECRET_NAME", "vehicle-advisor-audit-salt"
        ),
        max_single_booking_usd=float(os.getenv("MAX_SINGLE_BOOKING_USD", "2500.0")),
        compaction_interval=int(os.getenv("COMPACTION_INTERVAL", "12")),
        compaction_overlap_size=int(os.getenv("COMPACTION_OVERLAP_SIZE", "2")),
        catalog_path=Path(
            os.getenv("GARAGE_CATALOG_PATH", str(DEFAULT_CATALOG_PATH))
        ),
        models=ModelRoutingConfig(
            fast_model=os.getenv("FAST_MODEL", "gemini-3.8-flash"),
            reasoning_model=os.getenv("REASONING_MODEL", "gemini-3.1-pro-preview"),
        ),
    )
