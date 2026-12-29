"""App settings and model routing.

Reads project IDs, model names, and limits from environment variables so no
secrets or project IDs sit in source code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = REPO_ROOT / "data" / "synthetic_garage_catalog.json"


@dataclass(frozen=True)
class ModelRoutingConfig:
    """Maps agent roles to the right Gemini model.

    - ``fast_model`` (Gemini Flash): Fast routing, tool lookups, safety checks,
      and booking steps.
    - ``reasoning_model`` (Gemini Pro): Ranking repairs across safety rules and
      budget limits.
    """

    fast_model: str = os.getenv("FAST_MODEL", "gemini-3.8-flash")
    reasoning_model: str = os.getenv("REASONING_MODEL", "gemini-3.1-pro-preview")

    def model_for_role(self, role: str) -> str:
        """Selects the optimal Gemini model for a given agent role."""
        if role in {"repair_prioritization_planner", "deep_reasoning"}:
            return self.reasoning_model
        return self.fast_model


@dataclass(frozen=True)
class AppSettings:
    """Runtime settings for the Personal Vehicle Maintenance & Recall Advisor."""

    app_name: str = "vehicle_advisor"
    gcp_project_id: str = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    gcp_location: str = os.getenv("GOOGLE_CLOUD_LOCATION", "global")
    use_vertex_ai: bool = (
        os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "TRUE").upper() == "TRUE"
    )
    firestore_database: str = os.getenv(
        "FIRESTORE_DATABASE", "vehicle-advisor-db"
    )
    firestore_collection: str = os.getenv(
        "FIRESTORE_MEMORY_COLLECTION", "vehicle_advisor_memories"
    )
    local_memory_path: str = os.getenv(
        "LOCAL_MEMORY_PATH", "/tmp/vehicle_advisor_memories.json"
    )
    session_service_uri: str = os.getenv(
        "SESSION_SERVICE_URI", "sqlite+aiosqlite:////tmp/vehicle_advisor_sessions.db"
    )
    enable_cloud_dlp: bool = (
        os.getenv("ENABLE_CLOUD_DLP", "false").lower() == "true"
    )
    enable_cloud_trace: bool = (
        os.getenv("ENABLE_CLOUD_TRACE", "false").lower() == "true"
    )
    booking_secret_name: str = os.getenv(
        "BOOKING_PARTNER_SECRET_NAME", "vehicle-advisor-booking-token"
    )
    audit_salt_secret_name: str = os.getenv(
        "AUDIT_SALT_SECRET_NAME", "vehicle-advisor-audit-salt"
    )
    max_single_booking_usd: float = float(
        os.getenv("MAX_SINGLE_BOOKING_USD", "2500.0")
    )
    compaction_interval: int = int(os.getenv("COMPACTION_INTERVAL", "4"))
    compaction_overlap_size: int = int(os.getenv("COMPACTION_OVERLAP_SIZE", "1"))
    catalog_path: Path = Path(
        os.getenv("GARAGE_CATALOG_PATH", str(DEFAULT_CATALOG_PATH))
    )
    models: ModelRoutingConfig = ModelRoutingConfig()


def get_settings() -> AppSettings:
    """Returns a fresh AppSettings instance evaluated from current environment."""
    return AppSettings(
        gcp_project_id=os.getenv("GOOGLE_CLOUD_PROJECT", ""),
        gcp_location=os.getenv("GOOGLE_CLOUD_LOCATION", "global"),
        use_vertex_ai=(
            os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "TRUE").upper() == "TRUE"
        ),
        firestore_database=os.getenv(
            "FIRESTORE_DATABASE", "vehicle-advisor-db"
        ),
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
        enable_cloud_dlp=os.getenv("ENABLE_CLOUD_DLP", "false").lower() == "true",
        enable_cloud_trace=(
            os.getenv("ENABLE_CLOUD_TRACE", "false").lower() == "true"
        ),
        booking_secret_name=os.getenv(
            "BOOKING_PARTNER_SECRET_NAME", "vehicle-advisor-booking-token"
        ),
        audit_salt_secret_name=os.getenv(
            "AUDIT_SALT_SECRET_NAME", "vehicle-advisor-audit-salt"
        ),
        max_single_booking_usd=float(
            os.getenv("MAX_SINGLE_BOOKING_USD", "2500.0")
        ),
        compaction_interval=int(os.getenv("COMPACTION_INTERVAL", "4")),
        compaction_overlap_size=int(os.getenv("COMPACTION_OVERLAP_SIZE", "1")),
        catalog_path=Path(
            os.getenv("GARAGE_CATALOG_PATH", str(DEFAULT_CATALOG_PATH))
        ),
        models=ModelRoutingConfig(
            fast_model=os.getenv("FAST_MODEL", "gemini-3.8-flash"),
            reasoning_model=os.getenv("REASONING_MODEL", "gemini-3.1-pro-preview"),
        ),
    )
