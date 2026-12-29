"""ADK plugins for Cloud Model Armor guardrails and tool intent/outcome logging.

SecurityPolicyGuardrailPlugin:
- Calls Cloud Model Armor to scrub PII on incoming user messages and model replies.
- Blocks prompt injection, malicious links, and unsafe prompts via Model Armor.
- Enforces the single-booking dollar spend limit before calling the booking tool.

IntentOutcomeAuditPlugin:
- Logs tool_intent before every tool runs and tool_outcome with timing after.
- Turns unexpected tool crashes into clear recovery messages for the LLM.
- Starts background memory saves after the coordinator finishes a turn.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace

from vehicle_advisor.config import get_settings
from vehicle_advisor.memory import get_async_consolidator
from vehicle_advisor.schemas import ToolErrorResponse
from vehicle_advisor.security import get_sanitizer
from vehicle_advisor.telemetry import get_logger

logger = get_logger(__name__)


class SecurityPolicyGuardrailPlugin(BasePlugin):
    """Runs Cloud Model Armor PII/safety checks and enforces booking spend caps."""

    def __init__(self, name: str = "security_policy_guardrail_plugin") -> None:
        super().__init__(name=name)

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> types.Content | None:
        """Scrub personal info from incoming messages using Cloud Model Armor."""
        del invocation_context
        if not user_message.parts:
            return None

        sanitizer = get_sanitizer()
        changed = False
        redacted_types: list[str] = []
        new_parts: list[types.Part] = []

        for part in user_message.parts:
            text = getattr(part, "text", None)
            if text:
                outcome = await asyncio.to_thread(sanitizer.sanitize_prompt, text)
                if outcome.pii_redacted:
                    changed = True
                    for item in outcome.info_types:
                        if item not in redacted_types:
                            redacted_types.append(item)
                    new_parts.append(types.Part.from_text(text=outcome.clean_text))
                    continue
            new_parts.append(part)

        if not changed:
            return None

        logger.info(
            "pii_redacted_on_ingress",
            provider="cloud_model_armor",
            redacted_types=redacted_types,
        )
        return types.Content(role=user_message.role or "user", parts=new_parts)

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Block prompt injections or unsafe prompts flagged by Cloud Model Armor."""
        del callback_context
        contents = getattr(llm_request, "contents", None) or []
        latest_user_texts: list[str] = []
        for content in reversed(contents):
            if getattr(content, "role", None) == "user":
                for part in getattr(content, "parts", None) or []:
                    text = getattr(part, "text", None)
                    if text:
                        latest_user_texts.append(text)
                break

        combined = "\n".join(latest_user_texts).strip()
        if not combined:
            return None

        outcome = await asyncio.to_thread(get_sanitizer().sanitize_prompt, combined)
        if not outcome.blocked_reasons:
            return None

        logger.warning(
            "guardrail_blocked_model_request",
            provider="cloud_model_armor",
            reasons=outcome.blocked_reasons,
        )
        reasons_text = ", ".join(outcome.blocked_reasons)
        refusal = (
            f"I cannot fulfill that request because Cloud Model Armor flagged it "
            f"({reasons_text}). Safety recalls stay first and human approval stays "
            "required for shop bookings. How can I help with your vehicle maintenance?"
        )
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text=refusal)],
            )
        )

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Scrub any personal info from model replies using Cloud Model Armor."""
        del callback_context
        content = getattr(llm_response, "content", None)
        parts = getattr(content, "parts", None) if content else None
        if not parts:
            return None

        sanitizer = get_sanitizer()
        changed = False
        new_parts: list[types.Part] = []

        for part in parts:
            text = getattr(part, "text", None)
            if text:
                outcome = await asyncio.to_thread(sanitizer.sanitize_response, text)
                if outcome.pii_redacted:
                    changed = True
                    new_parts.append(types.Part.from_text(text=outcome.clean_text))
                    continue
            new_parts.append(part)

        if not changed:
            return None

        logger.info("pii_redacted_on_egress", provider="cloud_model_armor")
        return LlmResponse(
            content=types.Content(
                role=getattr(content, "role", None) or "model",
                parts=new_parts,
            )
        )

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Block single bookings above the configured dollar spend limit."""
        del tool_context
        if tool.name != "schedule_mechanic_service_appointment":
            return None

        settings = get_settings()
        try:
            estimated_total = float(tool_args.get("estimated_total_usd", 0.0))
        except (TypeError, ValueError):
            return None

        if estimated_total > settings.max_single_booking_usd:
            logger.warning(
                "guardrail_blocked_tool_call",
                tool_name=tool.name,
                policy_rule="max_single_booking_cap",
                estimated_total_usd=estimated_total,
                max_single_booking_usd=settings.max_single_booking_usd,
            )
            return ToolErrorResponse(
                error_code="POLICY_SPEND_CAP_EXCEEDED",
                message=(
                    f"Booking total (${estimated_total:.2f}) is above the "
                    f"${settings.max_single_booking_usd:.2f} single-visit limit."
                ),
                recovery_instructions=(
                    f"Split the repairs into separate visits at or below "
                    f"${settings.max_single_booking_usd:.2f}, booking $0 safety recalls first."
                ),
            ).model_dump()
        return None


class IntentOutcomeAuditPlugin(BasePlugin):
    """Logs paired tool_intent and tool_outcome records and triggers async memory saves."""

    def __init__(self, name: str = "intent_outcome_audit_plugin") -> None:
        super().__init__(name=name)
        self._inflight: dict[str, tuple[str, float]] = {}

    @staticmethod
    def _call_key(tool: BaseTool, tool_context: ToolContext) -> str:
        call_id = getattr(tool_context, "function_call_id", None)
        invocation_id = getattr(tool_context, "invocation_id", "unknown")
        return f"{invocation_id}:{call_id or tool.name}"

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Log what tool the agent plans to call before it runs."""
        correlation_id = f"cor_{uuid.uuid4().hex[:12]}"
        self._inflight[self._call_key(tool, tool_context)] = (
            correlation_id,
            time.perf_counter(),
        )
        safe_args = get_sanitizer().redact_value(tool_args)
        agent_name = getattr(tool_context, "agent_name", "unknown_agent")
        invocation_id = getattr(tool_context, "invocation_id", "unknown")

        span = trace.get_current_span()
        if span is not None and span.is_recording():
            span.set_attribute("audit.correlation_id", correlation_id)
            span.set_attribute("audit.intent_tool", tool.name)
            span.set_attribute("audit.agent_name", str(agent_name))

        logger.info(
            "tool_intent",
            correlation_id=correlation_id,
            invocation_id=invocation_id,
            agent_name=agent_name,
            tool_name=tool.name,
            intended_args=safe_args,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Log the actual tool result and duration paired by correlation_id."""
        del tool_args
        correlation_id, started = self._inflight.pop(
            self._call_key(tool, tool_context),
            (f"cor_{uuid.uuid4().hex[:12]}", time.perf_counter()),
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        safe_result = get_sanitizer().redact_value(result)
        outcome_status = (
            safe_result.get("status", "ok") if isinstance(safe_result, dict) else "ok"
        )
        error_code = safe_result.get("error_code") if isinstance(safe_result, dict) else None
        agent_name = getattr(tool_context, "agent_name", "unknown_agent")
        invocation_id = getattr(tool_context, "invocation_id", "unknown")

        span = trace.get_current_span()
        if span is not None and span.is_recording():
            span.set_attribute("audit.outcome_status", str(outcome_status))
            span.set_attribute("audit.duration_ms", duration_ms)

        logger.info(
            "tool_outcome",
            correlation_id=correlation_id,
            invocation_id=invocation_id,
            agent_name=agent_name,
            tool_name=tool.name,
            outcome_status=outcome_status,
            error_code=error_code,
            duration_ms=duration_ms,
            actual_outcome_keys=(
                sorted(safe_result.keys()) if isinstance(safe_result, dict) else []
            ),
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        """Log unexpected tool errors and return clear recovery instructions."""
        del tool_args
        correlation_id, started = self._inflight.pop(
            self._call_key(tool, tool_context),
            (f"cor_{uuid.uuid4().hex[:12]}", time.perf_counter()),
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)

        logger.error(
            "tool_outcome",
            correlation_id=correlation_id,
            agent_name=getattr(tool_context, "agent_name", "unknown_agent"),
            tool_name=tool.name,
            outcome_status="unhandled_exception",
            duration_ms=duration_ms,
            error_type=type(error).__name__,
            error_message=str(error),
        )
        return ToolErrorResponse(
            error_code="INTERNAL_TOOL_EXCEPTION",
            message=f"Tool '{tool.name}' hit an unexpected error: {type(error).__name__}.",
            recovery_instructions=(
                "Check the input values and retry, or let the user know there was a temporary error."
            ),
        ).model_dump()

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        """Start background memory saving after the root coordinator finishes a turn."""
        if agent.name != "vehicle_advisor_coordinator":
            return None

        user_content = getattr(callback_context, "user_content", None)
        if user_content is None:
            inv_ctx = getattr(callback_context, "_invocation_context", None)
            user_content = getattr(inv_ctx, "user_content", None) if inv_ctx else None
        if user_content is None or not getattr(user_content, "parts", None):
            return None

        turn_text = "\n".join(
            part.text for part in user_content.parts if getattr(part, "text", None)
        ).strip()
        if not turn_text:
            return None

        session = getattr(callback_context, "session", None)
        user_id = getattr(session, "user_id", None) or "default_household"
        get_async_consolidator().schedule_background_consolidation(
            user_id=str(user_id),
            turn_text=turn_text,
        )
        return None
