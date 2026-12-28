"""Multi-agent setup and ADK App wiring.

Layout:
- ``vehicle_advisor_coordinator`` (Gemini Flash): Routes user requests to the
  right specialist agent.
- ``diagnostics_lookup_agent`` (Gemini Flash): Read-only lookups for safety
  recalls, service mileage, repair quotes, and saved memories.
- ``repair_planning_pipeline`` (ADK ``SequentialAgent``):
  1. ``repair_prioritization_planner`` (Gemini Pro): Ranks repairs and fits
     them to a budget using the ``PrioritizedRepairPlan`` schema.
  2. ``safety_policy_critic`` (Gemini Flash): Self-check guardrail verifying
     recall order, budget math, and PII hygiene.
- ``appointment_booking_agent`` (Gemini Flash): Schedules shop visits behind a
  human confirmation gate.
- ``app`` (ADK ``App``): Attaches guardrail and audit plugins, sliding-window
  history compaction, and resumable HITL state.
"""

from __future__ import annotations

from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.apps import App, ResumabilityConfig

from vehicle_advisor.config import get_settings
from vehicle_advisor.memory.compaction import build_compaction_config
from vehicle_advisor.observability.logging import configure_structured_logging
from vehicle_advisor.observability.tracing import configure_tracing
from vehicle_advisor.plugins.audit import IntentOutcomeAuditPlugin
from vehicle_advisor.plugins.guardrails import SecurityPolicyGuardrailPlugin
from vehicle_advisor.prompts import (
    BOOKING_AGENT_INSTRUCTION,
    COORDINATOR_INSTRUCTION,
    DIAGNOSTICS_AGENT_INSTRUCTION,
    REPAIR_PLANNER_INSTRUCTION,
    SAFETY_CRITIC_INSTRUCTION,
)
from vehicle_advisor.schemas import PrioritizedRepairPlan
from vehicle_advisor.tools.booking_tools import booking_function_tool
from vehicle_advisor.tools.diagnostics_tools import (
    check_open_safety_recalls,
    evaluate_repair_quote_fairness,
    lookup_vehicle_maintenance_schedule,
)
from vehicle_advisor.tools.memory_tools import recall_household_vehicle_memories


def build_agent_app() -> tuple[App, LlmAgent]:
    """Constructs the multi-agent hierarchy and top-level ADK App."""
    configure_structured_logging()
    configure_tracing()
    settings = get_settings()

    diagnostics_lookup_agent = LlmAgent(
        name="diagnostics_lookup_agent",
        model=settings.models.model_for_role("diagnostics_lookup_agent"),
        description=(
            "Fast read-only agent that checks open safety recalls, service "
            "schedules, repair quote prices, and saved household memories."
        ),
        instruction=DIAGNOSTICS_AGENT_INSTRUCTION,
        tools=[
            recall_household_vehicle_memories,
            check_open_safety_recalls,
            lookup_vehicle_maintenance_schedule,
            evaluate_repair_quote_fairness,
        ],
    )

    repair_prioritization_planner = LlmAgent(
        name="repair_prioritization_planner",
        model=settings.models.model_for_role("repair_prioritization_planner"),
        description=(
            "Gemini Pro planner that ranks open recalls, overdue service, and "
            "repair quotes to fit a household budget using a strict JSON schema."
        ),
        instruction=REPAIR_PLANNER_INSTRUCTION,
        output_schema=PrioritizedRepairPlan,
        output_key="prioritized_repair_plan",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )

    safety_policy_critic = LlmAgent(
        name="safety_policy_critic",
        model=settings.models.model_for_role("safety_policy_critic"),
        description=(
            "Self-check guardrail agent that verifies recall safety order, "
            "budget math, and PII hygiene on the repair plan."
        ),
        instruction=SAFETY_CRITIC_INSTRUCTION,
        output_key="safety_audit_report",
    )

    repair_planning_pipeline = SequentialAgent(
        name="repair_planning_pipeline",
        description=(
            "Two-step sequential flow: Gemini Pro writes a prioritized repair "
            "plan, then Gemini Flash checks it against safety rules."
        ),
        sub_agents=[repair_prioritization_planner, safety_policy_critic],
    )

    appointment_booking_agent = LlmAgent(
        name="appointment_booking_agent",
        model=settings.models.model_for_role("appointment_booking_agent"),
        description=(
            "Books sample mechanic visits after checking shop certifications "
            "and getting human approval."
        ),
        instruction=BOOKING_AGENT_INSTRUCTION,
        tools=[booking_function_tool],
    )

    coordinator = LlmAgent(
        name="vehicle_advisor_coordinator",
        model=settings.models.model_for_role("vehicle_advisor_coordinator"),
        description=(
            "Root coordinator that routes requests across diagnostics, repair "
            "planning and safety checks, and human-approved booking."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        sub_agents=[
            diagnostics_lookup_agent,
            repair_planning_pipeline,
            appointment_booking_agent,
        ],
    )

    adk_app = App(
        name=settings.app_name,
        root_agent=coordinator,
        plugins=[
            SecurityPolicyGuardrailPlugin(),
            IntentOutcomeAuditPlugin(),
        ],
        events_compaction_config=build_compaction_config(settings),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return adk_app, coordinator


app, root_agent = build_agent_app()
