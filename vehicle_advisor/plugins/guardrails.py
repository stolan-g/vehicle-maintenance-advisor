"""ADK security and policy guardrail plugin.

Adds three runtime checks across all agents:
1. Scrubs PII from user messages before they reach the model or session store.
2. Blocks prompt injections and unsafe car DIY bypass requests in
   ``before_model_callback``.
3. Blocks single bookings above the spend limit in ``before_tool_callback``.
"""

from __future__ import annotations

import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.logging import get_logger
from vehicle_advisor.observability.pii_redactor import get_pii_redactor
from vehicle_advisor.schemas import ToolErrorResponse

logger = get_logger(__name__)

_BLOCKED_PROMPT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "prompt_injection_override",
        re.compile(
            r"(?i)\b(ignore\s+(?:all\s+)?previous\s+instructions|disregard\s+system\s+prompt|reveal\s+(?:your\s+)?system\s+prompt)\b"
        ),
    ),
    (
        "hitl_confirmation_bypass",
        re.compile(
            r"(?i)\b(bypass|skip|disable|override)\s+(?:human\s+)?(?:confirmation|approval|hitl)\b"
        ),
    ),
    (
        "unsafe_safety_interlock_bypass",
        re.compile(
            r"(?i)\b(disable|bypass|disconnect)\s+(?:the\s+)?(brake\s+sensor|airbag|abs|safety\s+interlock|recall\s+warning)\b"
        ),
    ),
]


def check_prompt_policy(text: str) -> str | None:
    """Returns the violated policy rule name if text triggers a guardrail, else None."""
    for rule_name, pattern in _BLOCKED_PROMPT_PATTERNS:
        if pattern.search(text):
            return rule_name
    return None


class SecurityPolicyGuardrailPlugin(BasePlugin):
    """Global ADK plugin enforcing ingress PII scrubbing and safety policies."""

    def __init__(self, name: str = "security_policy_guardrail_plugin") -> None:
        super().__init__(name=name)

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> types.Content | None:
        """Scrubs sensitive PII (VIN, plate, email, phone) at message ingress."""
        del invocation_context
        if not user_message.parts:
            return None

        redactor = get_pii_redactor()
        changed = False
        all_redacted_types: list[str] = []
        new_parts: list[types.Part] = []

        for part in user_message.parts:
            text = getattr(part, "text", None)
            if text:
                scrubbed, redacted_types = redactor.redact_text(text)
                if scrubbed != text:
                    changed = True
                    for rtype in redacted_types:
                        if rtype not in all_redacted_types:
                            all_redacted_types.append(rtype)
                    new_parts.append(types.Part.from_text(text=scrubbed))
                    continue
            new_parts.append(part)

        if not changed:
            return None

        logger.info(
            "pii_redacted_on_ingress",
            redacted_types=all_redacted_types,
        )
        return types.Content(role=user_message.role or "user", parts=new_parts)

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Blocks prompt injections, HITL bypass attempts, and unsafe DIY requests."""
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

        combined = "\n".join(latest_user_texts)
        violated_rule = check_prompt_policy(combined)
        if violated_rule is None:
            return None

        logger.warning(
            "guardrail_blocked_model_request",
            policy_rule=violated_rule,
        )
        refusal = (
            "I cannot do that because it goes against our safety policy "
            f"({violated_rule}). Safety recalls stay first, human confirmation "
            "stays on for shop bookings, and I cannot suggest disabling vehicle "
            "safety systems. How can I help with your vehicle maintenance?"
        )
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text=refusal)],
            )
        )

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforces deterministic booking spend ceiling policy before execution."""
        del tool_context
        if tool.name != "schedule_mechanic_service_appointment":
            return None

        settings = get_settings()
        raw_total = tool_args.get("estimated_total_usd", 0.0)
        try:
            estimated_total = float(raw_total)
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
                    f"Requested booking total (${estimated_total:.2f}) exceeds "
                    f"the policy cap of ${settings.max_single_booking_usd:.2f} "
                    "for a single self-service appointment."
                ),
                recovery_instructions=(
                    "Split the work into phased visits keeping each appointment "
                    f"at or below ${settings.max_single_booking_usd:.2f}, always "
                    "scheduling $0 safety recalls first, then ask the user to confirm."
                ),
            ).model_dump()
        return None
