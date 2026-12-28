"""Strict Pydantic v2 schemas for tool inputs, tool outputs, and agent plans.

Every model rejects unknown keys (``extra="forbid"``) and checks numeric ranges
so the LLM gets clear fix instructions instead of runtime errors.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    """Base schema rejecting unknown keys to tightly constrain LLM payloads."""

    model_config = ConfigDict(extra="forbid")


class RecallSeverity(str, Enum):
    """Safety recall severity levels."""

    CRITICAL = "critical"
    HIGH = "high"
    MODERATE = "moderate"
    LOW = "low"


class AppointmentWindow(str, Enum):
    """Supported synthetic mechanic drop-off windows."""

    MORNING = "morning"
    AFTERNOON = "afternoon"


class ToolErrorResponse(StrictModel):
    """Guided error payload returned to the LLM with actionable recovery steps."""

    status: Literal["error"] = "error"
    error_code: str = Field(
        ..., description="Machine-readable error identifier for logging and recovery."
    )
    message: str = Field(
        ..., description="Human-readable explanation of why the tool call failed."
    )
    recovery_instructions: str = Field(
        ...,
        description=(
            "Explicit next step telling the agent how to fix the call or what "
            "clarification to ask the user."
        ),
    )
    valid_options: list[str] = Field(
        default_factory=list,
        description="Optional list of accepted IDs or values the agent can pick from.",
    )


class MaintenanceLookupInput(StrictModel):
    """Input schema for checking due and upcoming maintenance intervals."""

    vehicle_id: str = Field(
        ...,
        min_length=3,
        max_length=64,
        description="Synthetic household vehicle ID (for example: veh_family_suv).",
    )
    current_odometer_miles: int = Field(
        ...,
        ge=0,
        le=500000,
        description="Current vehicle odometer reading in miles (0 to 500,000).",
    )


class MaintenanceItemStatus(StrictModel):
    """Single maintenance task evaluated against current mileage."""

    service_code: str
    service_name: str
    priority: str
    due_status: Literal["overdue", "due_soon", "upcoming"]
    miles_until_due: int
    estimated_cost_usd: float = Field(..., ge=0.0)
    notes: str


class MaintenanceScheduleResponse(StrictModel):
    """Structured output returned by lookup_vehicle_maintenance_schedule."""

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
    """Input schema for checking open safety recalls on a vehicle."""

    vehicle_id: str = Field(
        ...,
        min_length=3,
        max_length=64,
        description="Synthetic household vehicle ID to check for open recalls.",
    )


class RecallRecord(StrictModel):
    """Single open synthetic safety recall bulletin."""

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
    """Structured output returned by check_open_safety_recalls."""

    status: Literal["ok"] = "ok"
    vehicle_id: str
    display_name: str
    open_recall_count: int = Field(..., ge=0)
    has_critical_or_high_recall: bool
    recalls: list[RecallRecord]


class QuoteEvaluationInput(StrictModel):
    """Input schema for evaluating whether a repair shop quote is fairly priced."""

    service_code: str = Field(
        ...,
        min_length=3,
        max_length=64,
        description="Standard maintenance service code (for example: brake_fluid_flush).",
    )
    quoted_price_usd: float = Field(
        ...,
        gt=0.0,
        le=25000.0,
        description="Dollar amount quoted by the repair shop in USD.",
    )


class QuoteEvaluationResponse(StrictModel):
    """Structured output returned by evaluate_repair_quote_fairness."""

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
    """Input schema for retrieving durable household vehicle preferences."""

    user_id: str = Field(
        default="default_household",
        min_length=1,
        max_length=64,
        description="Household identifier used to scope persisted memories.",
    )
    vehicle_id: str | None = Field(
        default=None,
        description="Optional synthetic vehicle ID filter.",
    )


class MemoryRecord(StrictModel):
    """Single PII-redacted long-term memory entry stored in Firestore/local store."""

    memory_id: str
    user_id: str
    vehicle_id: str | None = None
    category: Literal["odometer", "budget", "preferred_shop", "booking", "general"]
    summary: str
    created_at_utc: str


class MemoryRecallResponse(StrictModel):
    """Structured output returned by recall_household_vehicle_memories."""

    status: Literal["ok"] = "ok"
    user_id: str
    backend: Literal["firestore", "local_file"]
    memory_count: int = Field(..., ge=0)
    memories: list[MemoryRecord]


class BookingAppointmentInput(StrictModel):
    """Input schema for scheduling a mechanic service appointment (HITL-gated)."""

    vehicle_id: str = Field(..., min_length=3, max_length=64)
    shop_id: str = Field(..., min_length=3, max_length=64)
    requested_date: str = Field(
        ...,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Appointment date in strict YYYY-MM-DD format.",
    )
    window: AppointmentWindow = Field(
        ..., description="Preferred drop-off window: morning or afternoon."
    )
    service_codes: list[str] = Field(
        ...,
        min_length=1,
        description="List of recall IDs or maintenance service codes to schedule.",
    )
    estimated_total_usd: float = Field(
        ...,
        ge=0.0,
        le=25000.0,
        description="Estimated out-of-pocket total in USD requiring user approval.",
    )


class BookingAppointmentResponse(StrictModel):
    """Structured output returned by schedule_mechanic_service_appointment."""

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
    """Single ranked maintenance or recall action in the Pro planner's output."""

    rank: int = Field(..., ge=1)
    item_id: str = Field(..., description="Recall ID or maintenance service code.")
    title: str
    category: Literal["critical_recall", "high_recall", "moderate_recall", "overdue_maintenance", "preventive_maintenance", "routine_maintenance"]
    recommended_timing: Literal["immediate", "within_30_days", "defer_safely"]
    estimated_cost_usd: float = Field(..., ge=0.0)
    rationale: str


class PrioritizedRepairPlan(StrictModel):
    """Strict structured plan produced by the Gemini Pro prioritization planner."""

    vehicle_id: str
    household_budget_usd: float | None = None
    critical_safety_alert: bool = Field(
        ...,
        description="True whenever an open critical or high severity recall exists.",
    )
    recommended_now_total_usd: float = Field(..., ge=0.0)
    budget_status: Literal["within_budget", "exceeds_budget", "no_budget_provided"]
    actions: list[PrioritizedActionItem] = Field(..., min_length=1)
    quote_verdict_summary: str = Field(
        default="No repair quote was submitted for benchmarking.",
        description="Summary of any evaluated mechanic quote fairness findings.",
    )
    next_step_recommendation: str
