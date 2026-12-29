"""Tests for schema-validated domain tools, guided errors, and HITL booking hooks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from vehicle_advisor.memory.store import (
    PersistentVehicleMemoryStore,
    set_memory_store_for_tests,
)
from vehicle_advisor.schemas import MaintenanceLookupInput, PrioritizedRepairPlan
from vehicle_advisor.tools.booking_tools import (
    requires_appointment_confirmation,
    schedule_mechanic_service_appointment,
)
from vehicle_advisor.tools.diagnostics_tools import (
    check_open_safety_recalls,
    evaluate_repair_quote_fairness,
    lookup_vehicle_maintenance_schedule,
)


@pytest.fixture(autouse=True)
def isolated_memory_store(tmp_path: Path):
    """Uses an isolated temporary local store for every tool test."""
    store = PersistentVehicleMemoryStore(
        project_id="",
        local_path=tmp_path / "memories.test.json",
    )
    set_memory_store_for_tests(store)
    yield store
    set_memory_store_for_tests(None)


def test_strict_schema_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        MaintenanceLookupInput(
            vehicle_id="veh_family_suv",
            current_odometer_miles=48500,
            unexpected_field="should_fail",  # type: ignore[call-arg]
        )


def test_lookup_maintenance_schedule_success() -> None:
    result = lookup_vehicle_maintenance_schedule("veh_family_suv", 48500)
    assert result["status"] == "ok"
    assert result["display_name"] == "2021 Apex TrailRunner SUV"
    due_soon_codes = {item["service_code"] for item in result["due_soon_items"]}
    assert "brake_fluid_flush" in due_soon_codes
    assert "oil_and_filter_change" in due_soon_codes
    assert result["total_immediate_cost_usd"] > 0


def test_lookup_maintenance_guided_error_on_unknown_vehicle() -> None:
    result = lookup_vehicle_maintenance_schedule("veh_unknown", 30000)
    assert result["status"] == "error"
    assert result["error_code"] == "VEHICLE_NOT_FOUND"
    assert "recovery_instructions" in result
    assert "veh_family_suv" in result["valid_options"]


def test_lookup_maintenance_guided_error_on_negative_mileage() -> None:
    result = lookup_vehicle_maintenance_schedule("veh_family_suv", -500)
    assert result["status"] == "error"
    assert result["error_code"] == "INVALID_INPUT_SCHEMA"
    assert "between 0 and 500000" in result["recovery_instructions"]


def test_check_open_safety_recalls_critical_and_clean() -> None:
    suv_recalls = check_open_safety_recalls("veh_family_suv")
    assert suv_recalls["status"] == "ok"
    assert suv_recalls["has_critical_or_high_recall"] is True
    assert suv_recalls["recalls"][0]["recall_id"] == "REC-2026-BRK-014"
    assert suv_recalls["recalls"][0]["estimated_owner_cost_usd"] == 0.0

    ev_recalls = check_open_safety_recalls("veh_weekend_ev")
    assert ev_recalls["status"] == "ok"
    assert ev_recalls["open_recall_count"] == 0
    assert ev_recalls["has_critical_or_high_recall"] is False


def test_evaluate_repair_quote_fairness_overpriced_and_error() -> None:
    overpriced = evaluate_repair_quote_fairness("brake_fluid_flush", 420.0)
    assert overpriced["status"] == "ok"
    assert overpriced["assessment"] == "significantly_overpriced"
    assert overpriced["variance_from_high_usd"] == 225.0

    unknown = evaluate_repair_quote_fairness("flux_capacitor_tune", 200.0)
    assert unknown["status"] == "error"
    assert unknown["error_code"] == "UNKNOWN_SERVICE_CODE"
    assert "brake_fluid_flush" in unknown["valid_options"]


def test_booking_guided_error_on_non_recall_certified_shop() -> None:
    result = schedule_mechanic_service_appointment(
        vehicle_id="veh_family_suv",
        shop_id="shop_metro_express",
        requested_date="2027-01-15",
        window="morning",
        service_codes=["REC-2026-BRK-014"],
        estimated_total_usd=0.0,
    )
    assert result["status"] == "error"
    assert result["error_code"] == "SHOP_NOT_RECALL_CERTIFIED"
    assert "shop_oakwood_auto" in result["valid_options"]


def test_booking_guided_error_on_non_ev_shop() -> None:
    result = schedule_mechanic_service_appointment(
        vehicle_id="veh_weekend_ev",
        shop_id="shop_oakwood_auto",
        requested_date="2027-01-20",
        window="afternoon",
        service_codes=["battery_coolant_inspection"],
        estimated_total_usd=120.0,
    )
    assert result["status"] == "error"
    assert result["error_code"] == "SHOP_NOT_EV_CERTIFIED"
    assert result["valid_options"] == ["shop_valley_ev_service"]


def test_booking_hitl_pause_reject_and_approve() -> None:
    assert requires_appointment_confirmation(
        "veh_family_suv",
        "shop_oakwood_auto",
        "2027-01-15",
        "morning",
        ["REC-2026-BRK-014"],
        0.0,
    )

    requested: list[dict[str, object]] = []

    class FakeToolContext:
        def __init__(self, confirmation):
            self.tool_confirmation = confirmation

        def request_confirmation(self, *, hint: str, payload: dict[str, object]) -> None:
            requested.append({"hint": hint, "payload": payload})

    # 1. No confirmation yet -> pauses and requests human confirmation
    pending = schedule_mechanic_service_appointment(
        vehicle_id="veh_family_suv",
        shop_id="shop_oakwood_auto",
        requested_date="2027-01-15",
        window="morning",
        service_codes=["REC-2026-BRK-014", "brake_fluid_flush"],
        estimated_total_usd=160.0,
        tool_context=FakeToolContext(None),  # type: ignore[arg-type]
    )
    assert pending["status"] == "pending_confirmation"
    assert len(requested) == 1

    # 2. User rejects confirmation -> cleanly cancelled
    rejected = schedule_mechanic_service_appointment(
        vehicle_id="veh_family_suv",
        shop_id="shop_oakwood_auto",
        requested_date="2027-01-15",
        window="morning",
        service_codes=["REC-2026-BRK-014", "brake_fluid_flush"],
        estimated_total_usd=160.0,
        tool_context=FakeToolContext(SimpleNamespace(confirmed=False)),  # type: ignore[arg-type]
    )
    assert rejected["status"] == "cancelled_by_user"

    # 3. User approves confirmation -> confirmed and persisted
    confirmed = schedule_mechanic_service_appointment(
        vehicle_id="veh_family_suv",
        shop_id="shop_oakwood_auto",
        requested_date="2027-01-15",
        window="morning",
        service_codes=["REC-2026-BRK-014", "brake_fluid_flush"],
        estimated_total_usd=160.0,
        tool_context=FakeToolContext(SimpleNamespace(confirmed=True)),  # type: ignore[arg-type]
    )
    assert confirmed["status"] == "confirmed"
    assert confirmed["booking_reference"].startswith("APT-")
    assert confirmed["partner_auth_verified"] is True


def test_prioritized_repair_plan_schema_validates() -> None:
    plan = PrioritizedRepairPlan(
        vehicle_id="veh_family_suv",
        household_budget_usd=350.0,
        critical_safety_alert=True,
        recommended_now_total_usd=245.0,
        budget_status="within_budget",
        actions=[
            {
                "rank": 1,
                "item_id": "REC-2026-BRK-014",
                "title": "Hydraulic Brake Booster Hose Clamp Separation",
                "category": "critical_recall",
                "recommended_timing": "immediate",
                "estimated_cost_usd": 0.0,
                "rationale": "Critical zero-cost safety recall must never be deferred.",
            }
        ],
        next_step_recommendation="Book at shop_oakwood_auto after confirming date.",
    )
    assert plan.critical_safety_alert is True
