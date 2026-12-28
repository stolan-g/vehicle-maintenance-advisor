"""Tool for retrieving persisted, PII-redacted household vehicle memories."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from vehicle_advisor.memory.store import get_memory_store
from vehicle_advisor.observability.tracing import trace_span
from vehicle_advisor.schemas import (
    MemoryRecallInput,
    MemoryRecallResponse,
    ToolErrorResponse,
)


def recall_household_vehicle_memories(
    user_id: str = "default_household",
    vehicle_id: str | None = None,
) -> dict[str, Any]:
    """Retrieve persisted long-term memories for a household or specific vehicle.

    Queries the persistent memory store (Google Cloud Firestore in production or
    local JSON file fallback in offline tests) to recover previously recorded
    mileage updates, budget targets, preferred certified shops, and confirmed
    bookings across conversation sessions. All stored memories are pre-scrubbed
    for PII before persistence.

    Args:
        user_id: Household profile identifier used to partition memory records.
            Defaults to ``default_household``.
        vehicle_id: Optional synthetic vehicle ID filter (for example:
            ``veh_family_suv``). When omitted, returns memories across the whole
            household garage.

    Returns:
        A dictionary serialized from ``MemoryRecallResponse`` listing matching
        PII-redacted memories and the active storage backend, or a guided
        ``ToolErrorResponse`` if arguments fail schema validation.
    """
    with trace_span(
        "tool.recall_household_vehicle_memories",
        {"user_id": user_id, "vehicle_id": vehicle_id or "all"},
    ):
        try:
            validated = MemoryRecallInput(
                user_id=user_id.strip(),
                vehicle_id=vehicle_id.strip() if vehicle_id else None,
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_MEMORY_QUERY",
                message=f"Memory query validation failed: {exc}",
                recovery_instructions=(
                    "Retry recall_household_vehicle_memories with a non-empty "
                    "user_id and optional vehicle_id."
                ),
            ).model_dump()

        store = get_memory_store()
        memories = store.list_memories(
            user_id=validated.user_id,
            vehicle_id=validated.vehicle_id,
            limit=15,
        )
        response = MemoryRecallResponse(
            user_id=validated.user_id,
            backend=store.backend_name,
            memory_count=len(memories),
            memories=memories,
        )
        return response.model_dump()
