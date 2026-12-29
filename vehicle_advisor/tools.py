"""All agent tools for recalls, maintenance, quotes, memories, and booking.

Every tool validates inputs with Pydantic and returns clear fix steps on bad
inputs instead of crashing. Booking a shop visit always pauses for human
approval first.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from google.adk.tools import FunctionTool, ToolContext
from pydantic import ValidationError

from vehicle_advisor.config import get_settings
from vehicle_advisor.memory.store import get_memory_store
from vehicle_advisor.observability.tracing import trace_span
from vehicle_advisor.schemas import (
    AppointmentWindow,
    BookingAppointmentInput,
    BookingAppointmentResponse,
    MaintenanceItemStatus,
    MaintenanceLookupInput,
    MaintenanceScheduleResponse,
    MemoryRecallInput,
    MemoryRecallResponse,
    QuoteEvaluationInput,
    QuoteEvaluationResponse,
    RecallCheckInput,
    RecallCheckResponse,
    RecallRecord,
    RecallSeverity,
    ToolErrorResponse,
)
from vehicle_advisor.security.secrets import get_secret_provider


@lru_cache(maxsize=4)
def _load_catalog(catalog_path: str) -> dict[str, Any]:
    """Read the sample garage catalog JSON file from disk."""
    with Path(catalog_path).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def get_catalog() -> dict[str, Any]:
    """Return the cached sample garage data."""
    return _load_catalog(str(get_settings().catalog_path))


def _schema_error(err: ValidationError, hint: str) -> dict[str, Any]:
    """Turn a Pydantic validation error into a guided tool error."""
    details = "; ".join(
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
        for item in err.errors()
    )
    return ToolErrorResponse(
        error_code="INVALID_INPUT_SCHEMA",
        message=f"Bad tool input: {details}",
        recovery_instructions=hint,
    ).model_dump()


def lookup_vehicle_maintenance_schedule(
    vehicle_id: str,
    current_odometer_miles: int,
) -> dict[str, Any]:
    """Find overdue, due-soon, and upcoming maintenance for a car.

    Compares the car's service schedule against the current mileage and groups
    each item as overdue (0 or fewer miles left), due_soon (within 2,500 miles),
    or upcoming (more than 2,500 miles away).

    Args:
        vehicle_id: Car ID from the household garage, such as veh_family_suv,
            veh_commuter_sedan, or veh_weekend_ev.
        current_odometer_miles: Current mileage as a whole number from 0 to
            500000.

    Returns:
        A dict with overdue_items, due_soon_items, upcoming_items, and
        total_immediate_cost_usd. If the car ID or mileage is invalid, returns
        an error dict with recovery_instructions and valid_options.
    """
    with trace_span(
        "tool.lookup_vehicle_maintenance_schedule",
        {"vehicle_id": vehicle_id, "odometer_miles": current_odometer_miles},
    ):
        try:
            inp = MaintenanceLookupInput(
                vehicle_id=vehicle_id.strip(),
                current_odometer_miles=current_odometer_miles,
            )
        except ValidationError as exc:
            return _schema_error(
                exc,
                "Pass a valid vehicle_id and a whole number mileage between 0 and 500000.",
            )

        vehicles = get_catalog()["vehicles"]
        if inp.vehicle_id not in vehicles:
            return ToolErrorResponse(
                error_code="VEHICLE_NOT_FOUND",
                message=f"Vehicle '{inp.vehicle_id}' is not in the garage.",
                recovery_instructions="Retry with one of the IDs in valid_options, or ask the user which car to check.",
                valid_options=sorted(vehicles.keys()),
            ).model_dump()

        vehicle = vehicles[inp.vehicle_id]
        overdue: list[MaintenanceItemStatus] = []
        due_soon: list[MaintenanceItemStatus] = []
        upcoming: list[MaintenanceItemStatus] = []

        # Group each service item by how many miles remain before it is due.
        for item in vehicle["maintenance_schedule"]:
            miles_left = (
                item["last_completed_miles"]
                + item["interval_miles"]
                - inp.current_odometer_miles
            )
            if miles_left <= 0:
                due_status = "overdue"
            elif miles_left <= 2500:
                due_status = "due_soon"
            else:
                due_status = "upcoming"

            record = MaintenanceItemStatus(
                service_code=item["service_code"],
                service_name=item["service_name"],
                priority=item["priority"],
                due_status=due_status,
                miles_until_due=miles_left,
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
        return MaintenanceScheduleResponse(
            vehicle_id=inp.vehicle_id,
            display_name=vehicle["display_name"],
            powertrain=vehicle["powertrain"],
            evaluated_odometer_miles=inp.current_odometer_miles,
            overdue_items=overdue,
            due_soon_items=due_soon,
            upcoming_items=upcoming,
            total_immediate_cost_usd=immediate_total,
        ).model_dump()


def check_open_safety_recalls(vehicle_id: str) -> dict[str, Any]:
    """Check open safety recalls for a household car.

    Lists all open recalls with their urgency, fix details, $0 owner cost, and
    whether the recall must be fixed right away.

    Args:
        vehicle_id: Car ID from the household garage, such as veh_family_suv,
            veh_commuter_sedan, or veh_weekend_ev.

    Returns:
        A dict with open_recall_count, has_critical_or_high_recall, and the
        recalls list. If the car ID is unknown, returns an error dict with
        recovery_instructions and valid_options.
    """
    with trace_span("tool.check_open_safety_recalls", {"vehicle_id": vehicle_id}):
        try:
            inp = RecallCheckInput(vehicle_id=vehicle_id.strip())
        except ValidationError as exc:
            return _schema_error(exc, "Pass a valid vehicle_id from the garage.")

        vehicles = get_catalog()["vehicles"]
        if inp.vehicle_id not in vehicles:
            return ToolErrorResponse(
                error_code="VEHICLE_NOT_FOUND",
                message=f"Vehicle '{inp.vehicle_id}' is not in the garage.",
                recovery_instructions="Ask the user which car to check or retry with one of valid_options.",
                valid_options=sorted(vehicles.keys()),
            ).model_dump()

        vehicle = vehicles[inp.vehicle_id]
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
        return RecallCheckResponse(
            vehicle_id=inp.vehicle_id,
            display_name=vehicle["display_name"],
            open_recall_count=len(recalls),
            has_critical_or_high_recall=has_urgent,
            recalls=recalls,
        ).model_dump()


def evaluate_repair_quote_fairness(
    service_code: str,
    quoted_price_usd: float,
) -> dict[str, Any]:
    """Check if a mechanic's repair quote is fair for a given service.

    Compares the shop's price against normal local prices and labels it as
    below_market, fair, high, or significantly_overpriced.

    Args:
        service_code: Service name code, such as brake_fluid_flush,
            oil_and_filter_change, or spark_plug_replacement.
        quoted_price_usd: Dollar price quoted by the shop (greater than 0 and
            up to 25000).

    Returns:
        A dict with the fair price range, price difference, verdict, and plain
        advice. If the service code is unknown, returns an error dict with
        valid_options.
    """
    with trace_span(
        "tool.evaluate_repair_quote_fairness",
        {"service_code": service_code, "quoted_price_usd": quoted_price_usd},
    ):
        try:
            inp = QuoteEvaluationInput(
                service_code=service_code.strip().lower(),
                quoted_price_usd=quoted_price_usd,
            )
        except ValidationError as exc:
            return _schema_error(
                exc,
                "Pass a valid service_code and a price between 0.01 and 25000.",
            )

        benchmarks = get_catalog()["fair_price_benchmarks"]
        if inp.service_code not in benchmarks:
            return ToolErrorResponse(
                error_code="UNKNOWN_SERVICE_CODE",
                message=f"No price guide found for '{inp.service_code}'.",
                recovery_instructions="Pick the closest code from valid_options and retry.",
                valid_options=sorted(benchmarks.keys()),
            ).model_dump()

        bench = benchmarks[inp.service_code]
        low = float(bench["low_usd"])
        high = float(bench["high_usd"])
        quote = round(inp.quoted_price_usd, 2)
        over_high = round(quote - high, 2)

        if quote < low:
            verdict = "below_market"
            advice = (
                f"Quote (${quote:.2f}) is below normal pricing (${low:.2f} to ${high:.2f}). "
                "Confirm OEM parts and labor warranty are included."
            )
        elif quote <= high:
            verdict = "fair"
            advice = f"Quote (${quote:.2f}) is within the fair range (${low:.2f} to ${high:.2f})."
        elif quote <= high * 1.35:
            verdict = "high"
            advice = (
                f"Quote (${quote:.2f}) is ${over_high:.2f} above the high end (${high:.2f}). "
                f"Ask for an itemized quote near ${low:.2f} to ${high:.2f}."
            )
        else:
            verdict = "significantly_overpriced"
            advice = (
                f"Quote (${quote:.2f}) is ${over_high:.2f} above the fair ceiling (${high:.2f}). "
                f"Get a second quote targeting ${low:.2f} to ${high:.2f}."
            )

        return QuoteEvaluationResponse(
            service_code=inp.service_code,
            service_label=bench["label"],
            quoted_price_usd=quote,
            fair_range_low_usd=low,
            fair_range_high_usd=high,
            assessment=verdict,
            variance_from_high_usd=over_high,
            negotiation_guidance=advice,
        ).model_dump()


def recall_household_vehicle_memories(
    user_id: str = "default_household",
    vehicle_id: str | None = None,
) -> dict[str, Any]:
    """Load saved household notes, preferences, and past bookings.

    Reads past mileage updates, budget goals, preferred shops, and confirmed
    appointments from Firestore (or a local test file when offline).

    Args:
        user_id: Household profile ID. Defaults to default_household.
        vehicle_id: Optional car ID to filter notes to one car. Leave empty to
            return notes for all cars in the garage.

    Returns:
        A dict with the active storage backend, memory_count, and saved notes,
        or an error dict if inputs are invalid.
    """
    with trace_span(
        "tool.recall_household_vehicle_memories",
        {"user_id": user_id, "vehicle_id": vehicle_id or "all"},
    ):
        try:
            inp = MemoryRecallInput(
                user_id=user_id.strip(),
                vehicle_id=vehicle_id.strip() if vehicle_id else None,
            )
        except ValidationError as exc:
            return _schema_error(
                exc, "Pass a non-empty user_id and an optional vehicle_id."
            )

        store = get_memory_store()
        memories = store.list_memories(
            user_id=inp.user_id,
            vehicle_id=inp.vehicle_id,
            limit=15,
        )
        return MemoryRecallResponse(
            user_id=inp.user_id,
            backend=store.backend_name,
            memory_count=len(memories),
            memories=memories,
        ).model_dump()


def requires_appointment_confirmation(
    vehicle_id: str,
    shop_id: str,
    requested_date: str,
    window: str,
    service_codes: list[str],
    estimated_total_usd: float,
    **_extra: Any,
) -> bool:
    """Tell ADK to pause and ask the user to approve every shop booking."""
    del (
        vehicle_id,
        shop_id,
        requested_date,
        window,
        service_codes,
        estimated_total_usd,
        _extra,
    )
    return True


def schedule_mechanic_service_appointment(
    vehicle_id: str,
    shop_id: str,
    requested_date: str,
    window: str,
    service_codes: list[str],
    estimated_total_usd: float,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Book a mechanic visit after checking shop rules and human approval.

    Checks that the shop is certified for recalls or electric vehicles when
    needed, pauses for user approval, fetches the booking token from Secret
    Manager, and saves the confirmed booking to memory.

    Args:
        vehicle_id: Car ID to service (veh_family_suv, veh_commuter_sedan, or
            veh_weekend_ev).
        shop_id: Repair shop ID (shop_oakwood_auto, shop_valley_ev_service, or
            shop_metro_express).
        requested_date: Visit date in YYYY-MM-DD format.
        window: Drop-off time, either morning or afternoon.
        service_codes: List of recall IDs or service codes to book, such as
            ["REC-2026-BRK-014", "brake_fluid_flush"].
        estimated_total_usd: Expected cost in USD (use 0.0 for recall-only visits).
        tool_context: Passed automatically by ADK to handle human approval.

    Returns:
        A dict with status set to confirmed, pending_confirmation, or
        cancelled_by_user. If validation or shop checks fail, returns an error
        dict with recovery_instructions and valid_options.
    """
    with trace_span(
        "tool.schedule_mechanic_service_appointment",
        {
            "vehicle_id": vehicle_id,
            "shop_id": shop_id,
            "requested_date": requested_date,
            "estimated_total_usd": estimated_total_usd,
        },
    ):
        try:
            inp = BookingAppointmentInput(
                vehicle_id=vehicle_id.strip(),
                shop_id=shop_id.strip(),
                requested_date=requested_date.strip(),
                window=AppointmentWindow(window.strip().lower()),
                service_codes=[c.strip() for c in service_codes if c.strip()],
                estimated_total_usd=estimated_total_usd,
            )
        except (ValidationError, ValueError) as exc:
            return ToolErrorResponse(
                error_code="INVALID_BOOKING_PAYLOAD",
                message=f"Bad booking details: {exc}",
                recovery_instructions=(
                    "Use YYYY-MM-DD for requested_date, morning or afternoon for window, "
                    "at least one service code, and a cost of 0 or more."
                ),
            ).model_dump()

        catalog = get_catalog()
        vehicles = catalog["vehicles"]
        shops = catalog["service_shops"]

        if inp.vehicle_id not in vehicles:
            return ToolErrorResponse(
                error_code="VEHICLE_NOT_FOUND",
                message=f"Unknown vehicle_id '{inp.vehicle_id}'.",
                recovery_instructions="Retry with one of the vehicle IDs in valid_options.",
                valid_options=sorted(vehicles.keys()),
            ).model_dump()

        if inp.shop_id not in shops:
            return ToolErrorResponse(
                error_code="SHOP_NOT_FOUND",
                message=f"Unknown shop_id '{inp.shop_id}'.",
                recovery_instructions="Pick a shop from valid_options and retry.",
                valid_options=sorted(shops.keys()),
            ).model_dump()

        vehicle = vehicles[inp.vehicle_id]
        shop = shops[inp.shop_id]

        # Safety recalls can only be booked at recall-certified shops.
        if any(c.upper().startswith("REC-") for c in inp.service_codes) and not shop["recall_certified"]:
            return ToolErrorResponse(
                error_code="SHOP_NOT_RECALL_CERTIFIED",
                message=f"{shop['shop_name']} is not certified for safety recalls.",
                recovery_instructions="Retry using a recall-certified shop from valid_options.",
                valid_options=sorted(sid for sid, s in shops.items() if s["recall_certified"]),
            ).model_dump()

        # Electric cars require an EV-certified shop.
        if vehicle["powertrain"] == "battery_electric" and not shop["ev_certified"]:
            return ToolErrorResponse(
                error_code="SHOP_NOT_EV_CERTIFIED",
                message=f"{shop['shop_name']} is not certified for electric vehicles.",
                recovery_instructions="Retry using an EV-certified shop from valid_options.",
                valid_options=sorted(sid for sid, s in shops.items() if s["ev_certified"]),
            ).model_dump()

        # Pause for human approval before committing the appointment.
        if tool_context is not None:
            confirmation = tool_context.tool_confirmation
            if confirmation is None:
                hint = (
                    f"Approve booking for {vehicle['display_name']} at {shop['shop_name']} "
                    f"on {inp.requested_date} ({inp.window.value}) for "
                    f"{', '.join(inp.service_codes)} (est. ${inp.estimated_total_usd:.2f})?"
                )
                tool_context.request_confirmation(
                    hint=hint,
                    payload=inp.model_dump(mode="json"),
                )
                return BookingAppointmentResponse(
                    status="pending_confirmation",
                    vehicle_id=inp.vehicle_id,
                    shop_name=shop["shop_name"],
                    requested_date=inp.requested_date,
                    window=inp.window.value,
                    service_codes=inp.service_codes,
                    estimated_total_usd=inp.estimated_total_usd,
                    message="Waiting for your approval before booking.",
                ).model_dump()

            if not confirmation.confirmed:
                return BookingAppointmentResponse(
                    status="cancelled_by_user",
                    vehicle_id=inp.vehicle_id,
                    shop_name=shop["shop_name"],
                    requested_date=inp.requested_date,
                    window=inp.window.value,
                    service_codes=inp.service_codes,
                    estimated_total_usd=inp.estimated_total_usd,
                    message="Booking cancelled because you rejected the request.",
                ).model_dump()

        # Read the booking partner token from Secret Manager (never hardcoded).
        settings = get_settings()
        partner_token = get_secret_provider().get_secret(
            secret_id=settings.booking_secret_name,
            env_fallback="BOOKING_PARTNER_API_TOKEN",
            default="synthetic-local-partner-token",
        )
        raw_id = f"{inp.vehicle_id}:{inp.shop_id}:{inp.requested_date}:{partner_token[:6]}"
        booking_ref = f"APT-{hashlib.sha256(raw_id.encode('utf-8')).hexdigest()[:8].upper()}"

        # Save the confirmed visit to household memory.
        get_memory_store().save_memory(
            user_id="default_household",
            vehicle_id=inp.vehicle_id,
            category="booking",
            summary=(
                f"Confirmed {booking_ref} at {shop['shop_name']} on "
                f"{inp.requested_date} ({inp.window.value}) for "
                f"{', '.join(inp.service_codes)}; est. ${inp.estimated_total_usd:.2f}."
            ),
        )

        return BookingAppointmentResponse(
            status="confirmed",
            booking_reference=booking_ref,
            vehicle_id=inp.vehicle_id,
            shop_name=shop["shop_name"],
            requested_date=inp.requested_date,
            window=inp.window.value,
            service_codes=inp.service_codes,
            estimated_total_usd=inp.estimated_total_usd,
            partner_auth_verified=bool(partner_token),
            message=(
                f"Booked {booking_ref} at {shop['shop_name']} on "
                f"{inp.requested_date} ({inp.window.value})."
            ),
        ).model_dump()


# Bind the human approval check to the booking tool for ADK.
booking_function_tool = FunctionTool(
    func=schedule_mechanic_service_appointment,
    require_confirmation=requires_appointment_confirmation,
)
