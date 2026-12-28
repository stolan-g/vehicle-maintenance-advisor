"""Read-only diagnostic tools with Pydantic validation and guided errors.

Each tool validates arguments before reading the sample garage catalog and
returns plain recovery steps on bad inputs instead of raising exceptions.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.tracing import trace_span
from vehicle_advisor.schemas import (
    MaintenanceItemStatus,
    MaintenanceLookupInput,
    MaintenanceScheduleResponse,
    QuoteEvaluationInput,
    QuoteEvaluationResponse,
    RecallCheckInput,
    RecallCheckResponse,
    RecallRecord,
    RecallSeverity,
    ToolErrorResponse,
)


@lru_cache(maxsize=4)
def _load_catalog(catalog_path_str: str) -> dict[str, Any]:
    """Loads the synthetic household vehicle catalog from disk."""
    path = Path(catalog_path_str)
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def get_catalog() -> dict[str, Any]:
    """Returns the loaded synthetic catalog configured via AppSettings."""
    settings = get_settings()
    return _load_catalog(str(settings.catalog_path))


def _format_validation_error(err: ValidationError, hint: str) -> dict[str, Any]:
    """Converts a Pydantic ValidationError into a guided ToolErrorResponse."""
    issues = "; ".join(
        f"{'.'.join(str(loc) for loc in e['loc'])}: {e['msg']}"
        for e in err.errors()
    )
    return ToolErrorResponse(
        error_code="INVALID_INPUT_SCHEMA",
        message=f"Input validation failed: {issues}",
        recovery_instructions=hint,
    ).model_dump()


def lookup_vehicle_maintenance_schedule(
    vehicle_id: str,
    current_odometer_miles: int,
) -> dict[str, Any]:
    """Look up overdue, due-soon, and upcoming maintenance items for a vehicle.

    Evaluates the synthetic factory maintenance schedule for a household vehicle
    against the owner's current odometer reading and categorizes every item as
    ``overdue`` (0 or fewer miles remaining), ``due_soon`` (within 2,500 miles),
    or ``upcoming`` (more than 2,500 miles away).

    Args:
        vehicle_id: Unique synthetic vehicle identifier in the household garage
            (for example: ``veh_family_suv``, ``veh_commuter_sedan``, or
            ``veh_weekend_ev``).
        current_odometer_miles: Current odometer reading in whole miles
            (integer between 0 and 500000).

    Returns:
        A dictionary serialized from ``MaintenanceScheduleResponse`` containing
        overdue, due-soon, and upcoming service items plus total immediate cost,
        or a ``ToolErrorResponse`` with ``recovery_instructions`` and
        ``valid_options`` if the vehicle ID or mileage is invalid.
    """
    with trace_span(
        "tool.lookup_vehicle_maintenance_schedule",
        {"vehicle_id": vehicle_id, "odometer_miles": current_odometer_miles},
    ):
        try:
            validated = MaintenanceLookupInput(
                vehicle_id=vehicle_id.strip(),
                current_odometer_miles=current_odometer_miles,
            )
        except ValidationError as exc:
            return _format_validation_error(
                exc,
                (
                    "Retry with a non-empty vehicle_id and an integer "
                    "current_odometer_miles between 0 and 500000. Ask the user "
                    "to confirm their current mileage if unclear."
                ),
            )

        catalog = get_catalog()
        vehicles: dict[str, Any] = catalog["vehicles"]
        if validated.vehicle_id not in vehicles:
            valid_ids = sorted(vehicles.keys())
            return ToolErrorResponse(
                error_code="VEHICLE_NOT_FOUND",
                message=f"Vehicle '{validated.vehicle_id}' was not found in the garage catalog.",
                recovery_instructions=(
                    "Re-call lookup_vehicle_maintenance_schedule using one of the "
                    "valid_options below, or ask the user which household vehicle "
                    "they would like to inspect."
                ),
                valid_options=valid_ids,
            ).model_dump()

        vehicle = vehicles[validated.vehicle_id]
        overdue: list[MaintenanceItemStatus] = []
        due_soon: list[MaintenanceItemStatus] = []
        upcoming: list[MaintenanceItemStatus] = []

        for item in vehicle["maintenance_schedule"]:
            next_due = item["last_completed_miles"] + item["interval_miles"]
            miles_until_due = next_due - validated.current_odometer_miles
            if miles_until_due <= 0:
                due_status = "overdue"
            elif miles_until_due <= 2500:
                due_status = "due_soon"
            else:
                due_status = "upcoming"

            record = MaintenanceItemStatus(
                service_code=item["service_code"],
                service_name=item["service_name"],
                priority=item["priority"],
                due_status=due_status,
                miles_until_due=miles_until_due,
                estimated_cost_usd=float(item["estimated_cost_usd"]),
                notes=item["notes"],
            )
            if due_status == "overdue":
                overdue.append(record)
            elif due_status == "due_soon":
                due_soon.append(record)
            else:
                upcoming.append(record)

        immediate_total = round(
            sum(i.estimated_cost_usd for i in overdue + due_soon), 2
        )
        response = MaintenanceScheduleResponse(
            vehicle_id=validated.vehicle_id,
            display_name=vehicle["display_name"],
            powertrain=vehicle["powertrain"],
            evaluated_odometer_miles=validated.current_odometer_miles,
            overdue_items=overdue,
            due_soon_items=due_soon,
            upcoming_items=upcoming,
            total_immediate_cost_usd=immediate_total,
        )
        return response.model_dump()


def check_open_safety_recalls(vehicle_id: str) -> dict[str, Any]:
    """Check open manufacturer safety recall bulletins for a household vehicle.

    Returns all open synthetic safety recalls along with severity classification,
    remedy description, labor duration, zero-cost owner pricing, and whether the
    recall carries a mandatory ``do_not_defer`` flag.

    Args:
        vehicle_id: Unique synthetic vehicle identifier in the household garage
            (for example: ``veh_family_suv``, ``veh_commuter_sedan``, or
            ``veh_weekend_ev``).

    Returns:
        A dictionary serialized from ``RecallCheckResponse`` listing all open
        recalls and a ``has_critical_or_high_recall`` boolean, or a guided
        ``ToolErrorResponse`` listing valid vehicle IDs if the lookup fails.
    """
    with trace_span("tool.check_open_safety_recalls", {"vehicle_id": vehicle_id}):
        try:
            validated = RecallCheckInput(vehicle_id=vehicle_id.strip())
        except ValidationError as exc:
            return _format_validation_error(
                exc,
                "Provide a valid non-empty vehicle_id from the household garage.",
            )

        catalog = get_catalog()
        vehicles: dict[str, Any] = catalog["vehicles"]
        if validated.vehicle_id not in vehicles:
            valid_ids = sorted(vehicles.keys())
            return ToolErrorResponse(
                error_code="VEHICLE_NOT_FOUND",
                message=f"Vehicle '{validated.vehicle_id}' is not registered in the garage.",
                recovery_instructions=(
                    "Ask the user which household vehicle to inspect or retry "
                    "check_open_safety_recalls with one of the valid_options."
                ),
                valid_options=valid_ids,
            ).model_dump()

        vehicle = vehicles[validated.vehicle_id]
        recalls = [
            RecallRecord(
                recall_id=rec["recall_id"],
                title=rec["title"],
                severity=RecallSeverity(rec["severity"]),
                component=rec["component"],
                remedy=rec["remedy"],
                estimated_owner_cost_usd=float(rec["estimated_owner_cost_usd"]),
                estimated_labor_hours=float(rec["estimated_labor_hours"]),
                status=rec["status"],
                do_not_defer=bool(rec["do_not_defer"]),
            )
            for rec in vehicle["recalls"]
            if rec.get("status") == "open"
        ]
        has_urgent = any(
            r.severity in {RecallSeverity.CRITICAL, RecallSeverity.HIGH}
            for r in recalls
        )

        response = RecallCheckResponse(
            vehicle_id=validated.vehicle_id,
            display_name=vehicle["display_name"],
            open_recall_count=len(recalls),
            has_critical_or_high_recall=has_urgent,
            recalls=recalls,
        )
        return response.model_dump()


def evaluate_repair_quote_fairness(
    service_code: str,
    quoted_price_usd: float,
) -> dict[str, Any]:
    """Compare a mechanic's repair quote against regional fair-price benchmarks.

    Determines whether a quoted price is ``below_market``, ``fair``, ``high``,
    or ``significantly_overpriced``, and returns clear negotiation guidance
    anchored to the benchmark range.

    Args:
        service_code: Standard service code (for example:
            ``brake_fluid_flush``, ``transmission_fluid_service``,
            ``spark_plug_replacement``, or ``brake_pads_and_rotors_front``).
        quoted_price_usd: Positive dollar amount quoted by a repair shop in USD
            (greater than 0 and up to 25,000).

    Returns:
        A dictionary serialized from ``QuoteEvaluationResponse`` containing the
        fair market range, variance, verdict, and negotiation guidance, or a
        ``ToolErrorResponse`` listing supported ``service_code`` values if the
        code is unknown.
    """
    with trace_span(
        "tool.evaluate_repair_quote_fairness",
        {"service_code": service_code, "quoted_price_usd": quoted_price_usd},
    ):
        try:
            validated = QuoteEvaluationInput(
                service_code=service_code.strip().lower(),
                quoted_price_usd=quoted_price_usd,
            )
        except ValidationError as exc:
            return _format_validation_error(
                exc,
                (
                    "Provide a valid service_code string and a positive "
                    "quoted_price_usd between 0.01 and 25000.0."
                ),
            )

        catalog = get_catalog()
        benchmarks: dict[str, Any] = catalog["fair_price_benchmarks"]
        if validated.service_code not in benchmarks:
            valid_codes = sorted(benchmarks.keys())
            return ToolErrorResponse(
                error_code="UNKNOWN_SERVICE_CODE",
                message=(
                    f"No fair-price benchmark exists for service_code "
                    f"'{validated.service_code}'."
                ),
                recovery_instructions=(
                    "Pick the closest matching service code from valid_options "
                    "and call evaluate_repair_quote_fairness again."
                ),
                valid_options=valid_codes,
            ).model_dump()

        bench = benchmarks[validated.service_code]
        low = float(bench["low_usd"])
        high = float(bench["high_usd"])
        quote = round(validated.quoted_price_usd, 2)
        variance_from_high = round(quote - high, 2)

        if quote < low:
            assessment = "below_market"
            guidance = (
                f"Quote (${quote:.2f}) is below typical market range "
                f"(${low:.2f} to ${high:.2f}). Verify that OEM-spec fluids or "
                f"parts and labor warranty are included."
            )
        elif quote <= high:
            assessment = "fair"
            guidance = (
                f"Quote (${quote:.2f}) falls within the fair market range "
                f"(${low:.2f} to ${high:.2f}). Safe to proceed without haggling."
            )
        elif quote <= high * 1.35:
            assessment = "high"
            guidance = (
                f"Quote (${quote:.2f}) is ${variance_from_high:.2f} above the "
                f"high benchmark (${high:.2f}). Ask the shop for an itemized "
                f"parts and labor breakdown and target ${low:.2f} to ${high:.2f}."
            )
        else:
            assessment = "significantly_overpriced"
            guidance = (
                f"Quote (${quote:.2f}) is ${variance_from_high:.2f} above the "
                f"fair ceiling (${high:.2f}). Request a second estimate from "
                f"another certified shop targeting ${low:.2f} to ${high:.2f}."
            )

        response = QuoteEvaluationResponse(
            service_code=validated.service_code,
            service_label=bench["label"],
            quoted_price_usd=quote,
            fair_range_low_usd=low,
            fair_range_high_usd=high,
            assessment=assessment,
            variance_from_high_usd=variance_from_high,
            negotiation_guidance=guidance,
        )
        return response.model_dump()
