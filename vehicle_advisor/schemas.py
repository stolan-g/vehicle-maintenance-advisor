"""Strict Pydantic schemas for tool inputs, tool outputs, and repair plans.

Every model blocks unknown fields (extra="forbid") and checks number ranges so
bad tool calls return clear fix steps instead of crashing.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    """Base model that rejects extra fields."""

    model_config = ConfigDict(extra="forbid")


class RecallSeverity(StrEnum):
    """Safety recall urgency levels."""

    CRITICAL = "critical"
    HIGH = "high"
    MODERATE = "moderate"
    LOW = "low"


class AppointmentWindow(StrEnum):
    """Available drop-off times at a repair shop."""

    MORNING = "morning"
    AFTERNOON = "afternoon"


class ToolErrorResponse(StrictModel):
    """Error reply that tells the agent how to fix a bad tool call."""

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Short error code for logs and recovery.")
    message: str = Field(..., description="Plain explanation of what went wrong.")
    recovery_instructions: str = Field(
        ..., description="Next step the agent should take to fix the call."
    )
    valid_options: list[str] = Field(
        default_factory=list, description="Valid IDs or choices the agent can use."
    )


class MaintenanceLookupInput(StrictModel):
    """Input for checking a car's maintenance schedule."""

    vehicle_id: str = Field(..., min_length=3, max_length=64)
    current_odometer_miles: int = Field(..., ge=0, le=500000)


class MaintenanceItemStatus(StrictModel):
    """One service item and how soon it is due."""

    service_code: str
    service_name: str
    priority: str
    due_status: Literal["overdue", "due_soon", "upcoming"]
    miles_until_due: int
    estimated_cost_usd: float = Field(..., ge=0.0)
    notes: str


class MaintenanceScheduleResponse(StrictModel):
    """Output for lookup_vehicle_maintenance_schedule."""

    status: Literal["ok"] = "ok"
    vehicle_id: str
    display_name: str
    powertrain: str
    evaluated_odometer_miles: int
    overdue_items: list[MaintenanceItemStatus]
    due_soon_items: list[MaintenanceItemStatus]
    upcoming_items: list[MaintenanceItemStatus]
    total_immediate_cost_usd: float = Field(..., ge=0.0)


class RecallCheckInput(StrictModel):
    """Input for checking open safety recalls."""

    vehicle_id: str = Field(..., min_length=3, max_length=64)


class RecallRecord(StrictModel):
    """Details for one open safety recall."""

    recall_id: str
    title: str
    severity: RecallSeverity
    component: str
    remedy: str
    estimated_owner_cost_usd: float = Field(..., ge=0.0)
    estimated_labor_hours: float = Field(..., ge=0.0)
    status: str
    do_not_defer: bool


class RecallCheckResponse(StrictModel):
    """Output for check_open_safety_recalls."""

    status: Literal["ok"] = "ok"
    vehicle_id: str
    display_name: str
    open_recall_count: int = Field(..., ge=0)
    has_critical_or_high_recall: bool
    recalls: list[RecallRecord]


class QuoteEvaluationInput(StrictModel):
    """Input for checking if a shop repair quote is fair."""

    service_code: str = Field(..., min_length=3, max_length=64)
    quoted_price_usd: float = Field(..., gt=0.0, le=25000.0)


class QuoteEvaluationResponse(StrictModel):
    """Output for evaluate_repair_quote_fairness."""

    status: Literal["ok"] = "ok"
    service_code: str
    service_label: str
    quoted_price_usd: float
    fair_range_low_usd: float
    fair_range_high_usd: float
    assessment: Literal["below_market", "fair", "high", "significantly_overpriced"]
    variance_from_high_usd: float
    negotiation_guidance: str


class MemoryRecallInput(StrictModel):
    """Input for loading saved household notes."""

    user_id: str = Field(default="default_household", min_length=1, max_length=64)
    vehicle_id: str | None = None


class MemoryRecord(StrictModel):
    """One saved note stored in Firestore or the local test file."""

    memory_id: str
    user_id: str
    vehicle_id: str | None = None
    category: Literal["odometer", "budget", "preferred_shop", "booking", "general"]
    summary: str
    created_at_utc: str


class MemoryRecallResponse(StrictModel):
    """Output for recall_household_vehicle_memories."""

    status: Literal["ok"] = "ok"
    user_id: str
    backend: Literal["firestore", "local_file"]
    memory_count: int = Field(..., ge=0)
    memories: list[MemoryRecord]


class BookingAppointmentInput(StrictModel):
    """Input for booking a mechanic visit."""

    vehicle_id: str = Field(..., min_length=3, max_length=64)
    shop_id: str = Field(..., min_length=3, max_length=64)
    requested_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    window: AppointmentWindow
    service_codes: list[str] = Field(..., min_length=1)
    estimated_total_usd: float = Field(..., ge=0.0, le=25000.0)


class BookingAppointmentResponse(StrictModel):
    """Output for schedule_mechanic_service_appointment."""

    status: Literal["confirmed", "pending_confirmation", "cancelled_by_user"]
    booking_reference: str | None = None
    vehicle_id: str
    shop_name: str
    requested_date: str
    window: str
    service_codes: list[str]
    estimated_total_usd: float
    partner_auth_verified: bool = False
    message: str


class PrioritizedActionItem(StrictModel):
    """One ranked repair or recall step in the repair plan."""

    rank: int = Field(..., ge=1)
    item_id: str = Field(..., description="Recall ID or service code.")
    title: str
    category: Literal[
        "critical_recall",
        "high_recall",
        "moderate_recall",
        "overdue_maintenance",
        "preventive_maintenance",
        "routine_maintenance",
    ]
    recommended_timing: Literal["immediate", "within_30_days", "defer_safely"]
    estimated_cost_usd: float = Field(..., ge=0.0)
    rationale: str


class PrioritizedRepairPlan(StrictModel):
    """Structured repair plan returned by the Gemini Pro planner."""

    vehicle_id: str
    household_budget_usd: float | None = None
    critical_safety_alert: bool = Field(
        ..., description="True when there is an open critical or high recall."
    )
    recommended_now_total_usd: float = Field(..., ge=0.0)
    budget_status: Literal["within_budget", "exceeds_budget", "no_budget_provided"]
    actions: list[PrioritizedActionItem] = Field(..., min_length=1)
    quote_verdict_summary: str = "No repair quote was checked."
    next_step_recommendation: str
