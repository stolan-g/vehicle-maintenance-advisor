"""ADK plugin capturing Intent vs. Outcome audit logs and triggering async memory.

Implements global ``BasePlugin`` hooks across all sub-agents:
- ``before_tool_callback``: Records the agent's *intended* tool action before execution.
- ``after_tool_callback``: Records the *actual* outcome and latency paired by
  ``correlation_id``.
- ``on_tool_error_callback``: Logs failed outcomes and converts unhandled
  exceptions into guided ``ToolErrorResponse`` instructions for the LLM.
- ``after_agent_callback``: Schedules non-blocking background memory
  consolidation after the root coordinator finishes a turn.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace

from vehicle_advisor.memory.async_consolidator import get_async_consolidator
from vehicle_advisor.observability.logging import get_logger
from vehicle_advisor.observability.pii_redactor import get_pii_redactor
from vehicle_advisor.schemas import ToolErrorResponse

logger = get_logger(__name__)


class IntentOutcomeAuditPlugin(BasePlugin):
    """Logs paired pre-execution intent and post-execution outcome metadata."""

    def __init__(self, name: str = "intent_outcome_audit_plugin") -> None:
        super().__init__(name=name)
        self._inflight_calls: dict[str, tuple[str, float]] = {}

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
        """Records structured JSON intent log before tool execution begins."""
        correlation_id = f"cor_{uuid.uuid4().hex[:12]}"
        key = self._call_key(tool, tool_context)
        self._inflight_calls[key] = (correlation_id, time.perf_counter())

        redactor = get_pii_redactor()
        safe_args = redactor.redact_value(tool_args)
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
        """Records paired structured JSON outcome log after tool completion."""
        del tool_args
        key = self._call_key(tool, tool_context)
        correlation_id, started = self._inflight_calls.pop(
            key, (f"cor_{uuid.uuid4().hex[:12]}", time.perf_counter())
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)

        redactor = get_pii_redactor()
        safe_result = redactor.redact_value(result)
        outcome_status = (
            safe_result.get("status", "ok")
            if isinstance(safe_result, dict)
            else "ok"
        )
        error_code = (
            safe_result.get("error_code")
            if isinstance(safe_result, dict)
            else None
        )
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
        """Logs unexpected tool errors and returns guided recovery instructions."""
        del tool_args
        key = self._call_key(tool, tool_context)
        correlation_id, started = self._inflight_calls.pop(
            key, (f"cor_{uuid.uuid4().hex[:12]}", time.perf_counter())
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        agent_name = getattr(tool_context, "agent_name", "unknown_agent")

        logger.error(
            "tool_outcome",
            correlation_id=correlation_id,
            agent_name=agent_name,
            tool_name=tool.name,
            outcome_status="unhandled_exception",
            duration_ms=duration_ms,
            error_type=type(error).__name__,
            error_message=str(error),
        )
        return ToolErrorResponse(
            error_code="INTERNAL_TOOL_EXCEPTION",
            message=f"Tool '{tool.name}' encountered an unexpected error: {type(error).__name__}.",
            recovery_instructions=(
                "Verify all required parameters and formats, then retry the tool "
                "call or explain the temporary issue to the user."
            ),
        ).model_dump()

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        """Triggers non-blocking async memory consolidation after root agent turns."""
        if agent.name != "vehicle_advisor_coordinator":
            return None

        user_content = getattr(callback_context, "user_content", None)
        if user_content is None:
            inv_ctx = getattr(callback_context, "_invocation_context", None)
            user_content = getattr(inv_ctx, "user_content", None) if inv_ctx else None

        if user_content is None or not getattr(user_content, "parts", None):
            return None

        text_chunks = [
            part.text
            for part in user_content.parts
            if getattr(part, "text", None)
        ]
        turn_text = "\n".join(text_chunks).strip()
        if not turn_text:
            return None

        session = getattr(callback_context, "session", None)
        user_id = getattr(session, "user_id", None) or "default_household"
        get_async_consolidator().schedule_background_consolidation(
            user_id=str(user_id),
            turn_text=turn_text,
        )
        return None
