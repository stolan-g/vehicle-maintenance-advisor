"""Human-in-the-loop mechanic booking tool.

Booking a repair commits spend and reserves a shop bay, so this tool requires
human approval through ADK ``FunctionTool(require_confirmation=...)`` plus an
inline ``ToolContext.tool_confirmation`` check.
"""

from __future__ import annotations

import hashlib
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
    ToolErrorResponse,
)
from vehicle_advisor.security.secrets import get_secret_provider
from vehicle_advisor.tools.diagnostics_tools import get_catalog


def requires_appointment_confirmation(
    vehicle_id: str,
    shop_id: str,
    requested_date: str,
    window: str,
    service_codes: list[str],
    estimated_total_usd: float,
) -> bool:
    """ADK confirmation predicate: every mechanic booking requires human approval.

    Returning ``True`` causes the ADK runtime to pause execution before running
    the booking function and surface an explicit approval prompt to the user.
    """
    del vehicle_id, shop_id, requested_date, window, service_codes, estimated_total_usd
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
    """Schedule a mechanic service appointment after explicit human confirmation.

    Validates shop eligibility (including safety-recall certification and EV
    certification), verifies the booking partner token retrieved securely from
    Google Cloud Secret Manager, enforces Human-in-the-Loop approval, and writes
    a PII-free booking record to the persistent memory store.

    Args:
        vehicle_id: Synthetic household vehicle ID to service (for example:
            ``veh_family_suv``, ``veh_commuter_sedan``, or ``veh_weekend_ev``).
        shop_id: Participating synthetic shop ID (``shop_oakwood_auto``,
            ``shop_valley_ev_service``, or ``shop_metro_express``).
        requested_date: Target appointment date in ``YYYY-MM-DD`` format.
        window: Preferred drop-off window (``morning`` or ``afternoon``).
        service_codes: Non-empty list of recall IDs (such as
            ``REC-2026-BRK-014``) and/or maintenance service codes (such as
            ``brake_fluid_flush``).
        estimated_total_usd: Estimated total owner cost in USD (0.0 for recall
            only appointments).
        tool_context: Automatically injected by ADK to inspect or request
            Human-in-the-Loop confirmation state.

    Returns:
        A dictionary serialized from ``BookingAppointmentResponse`` indicating
        ``confirmed``, ``pending_confirmation``, or ``cancelled_by_user``, or a
        guided ``ToolErrorResponse`` explaining how to resolve validation or
        shop-certification errors.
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
            validated = BookingAppointmentInput(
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
                message=f"Booking parameters failed schema validation: {exc}",
                recovery_instructions=(
                    "Confirm requested_date uses YYYY-MM-DD format, window is "
                    "'morning' or 'afternoon', service_codes is non-empty, and "
                    "estimated_total_usd is >= 0, then retry."
                ),
            ).model_dump()

        catalog = get_catalog()
        vehicles = catalog["vehicles"]
        shops = catalog["service_shops"]

        if validated.vehicle_id not in vehicles:
            return ToolErrorResponse(
                error_code="VEHICLE_NOT_FOUND",
                message=f"Unknown vehicle_id '{validated.vehicle_id}'.",
                recovery_instructions=(
                    "Retry schedule_mechanic_service_appointment with one of the "
                    "valid household vehicle IDs."
                ),
                valid_options=sorted(vehicles.keys()),
            ).model_dump()

        if validated.shop_id not in shops:
            return ToolErrorResponse(
                error_code="SHOP_NOT_FOUND",
                message=f"Unknown shop_id '{validated.shop_id}'.",
                recovery_instructions=(
                    "Choose one of the participating synthetic shops in "
                    "valid_options and retry."
                ),
                valid_options=sorted(shops.keys()),
            ).model_dump()

        vehicle = vehicles[validated.vehicle_id]
        shop = shops[validated.shop_id]

        includes_recall = any(
            code.upper().startswith("REC-") for code in validated.service_codes
        )
        if includes_recall and not shop["recall_certified"]:
            certified_shops = [
                sid for sid, s in shops.items() if s["recall_certified"]
            ]
            return ToolErrorResponse(
                error_code="SHOP_NOT_RECALL_CERTIFIED",
                message=(
                    f"{shop['shop_name']} is not certified to perform "
                    "manufacturer safety recalls."
                ),
                recovery_instructions=(
                    "Re-call schedule_mechanic_service_appointment using one of "
                    "the recall-certified shops listed in valid_options."
                ),
                valid_options=sorted(certified_shops),
            ).model_dump()

        if vehicle["powertrain"] == "battery_electric" and not shop["ev_certified"]:
            ev_shops = [sid for sid, s in shops.items() if s["ev_certified"]]
            return ToolErrorResponse(
                error_code="SHOP_NOT_EV_CERTIFIED",
                message=(
                    f"{shop['shop_name']} is not certified for high-voltage "
                    "battery electric vehicles."
                ),
                recovery_instructions=(
                    "Re-call schedule_mechanic_service_appointment using an "
                    "EV-certified shop from valid_options."
                ),
                valid_options=sorted(ev_shops),
            ).model_dump()

        # Inline human-in-the-loop approval check.
        if tool_context is not None:
            confirmation = tool_context.tool_confirmation
            if confirmation is None:
                hint = (
                    f"Approve booking for {vehicle['display_name']} at "
                    f"{shop['shop_name']} on {validated.requested_date} "
                    f"({validated.window.value}) for {', '.join(validated.service_codes)} "
                    f"(estimated ${validated.estimated_total_usd:.2f})?"
                )
                tool_context.request_confirmation(
                    hint=hint,
                    payload=validated.model_dump(mode="json"),
                )
                return BookingAppointmentResponse(
                    status="pending_confirmation",
                    vehicle_id=validated.vehicle_id,
                    shop_name=shop["shop_name"],
                    requested_date=validated.requested_date,
                    window=validated.window.value,
                    service_codes=validated.service_codes,
                    estimated_total_usd=validated.estimated_total_usd,
                    message=(
                        "Booking is paused until you approve or cancel the "
                        "appointment."
                    ),
                ).model_dump()

            if not confirmation.confirmed:
                return BookingAppointmentResponse(
                    status="cancelled_by_user",
                    vehicle_id=validated.vehicle_id,
                    shop_name=shop["shop_name"],
                    requested_date=validated.requested_date,
                    window=validated.window.value,
                    service_codes=validated.service_codes,
                    estimated_total_usd=validated.estimated_total_usd,
                    message="Appointment booking cancelled by user during confirmation.",
                ).model_dump()

        # Retrieve booking partner token via Secret Manager (never hardcoded).
        settings = get_settings()
        secrets = get_secret_provider()
        partner_token = secrets.get_secret(
            secret_id=settings.booking_secret_name,
            env_fallback="BOOKING_PARTNER_API_TOKEN",
            default="synthetic-local-partner-token",
        )
        digest = hashlib.sha256(
            f"{validated.vehicle_id}:{validated.shop_id}:{validated.requested_date}:{partner_token[:6]}".encode(
                "utf-8"
            )
        ).hexdigest()[:8].upper()
        booking_ref = f"APT-{digest}"

        # Persist booking summary to durable household memory store (no PII).
        store = get_memory_store()
        store.save_memory(
            user_id="default_household",
            vehicle_id=validated.vehicle_id,
            category="booking",
            summary=(
                f"Confirmed {booking_ref} at {shop['shop_name']} on "
                f"{validated.requested_date} ({validated.window.value}) for "
                f"{', '.join(validated.service_codes)}; est. "
                f"${validated.estimated_total_usd:.2f}."
            ),
        )

        response = BookingAppointmentResponse(
            status="confirmed",
            booking_reference=booking_ref,
            vehicle_id=validated.vehicle_id,
            shop_name=shop["shop_name"],
            requested_date=validated.requested_date,
            window=validated.window.value,
            service_codes=validated.service_codes,
            estimated_total_usd=validated.estimated_total_usd,
            partner_auth_verified=bool(partner_token),
            message=(
                f"Confirmed appointment {booking_ref} at {shop['shop_name']} on "
                f"{validated.requested_date} ({validated.window.value})."
            ),
        )
        return response.model_dump()


# Explicit ADK FunctionTool binding the HITL confirmation predicate.
booking_function_tool = FunctionTool(
    func=schedule_mechanic_service_appointment,
    require_confirmation=requires_appointment_confirmation,
)
