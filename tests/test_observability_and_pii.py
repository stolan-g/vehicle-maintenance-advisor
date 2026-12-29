"""Tests for PII redaction, structured JSON logging, OpenTelemetry spans, and audit plugin."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from vehicle_advisor.observability.pii_redactor import PiiRedactor
from vehicle_advisor.observability.tracing import configure_tracing, trace_span
from vehicle_advisor.plugins.audit import IntentOutcomeAuditPlugin


def test_pii_redactor_scrubs_vin_plate_phone_email_and_address() -> None:
    redactor = PiiRedactor(project_id="", enable_cloud_dlp=False)
    sample = (
        "VIN 1HGCM82633A004352, license plate: ABC-1234, call 555-019-4821 or "
        "email owner@example.com, home at 742 Evergreen Terrace Street."
    )
    scrubbed, types_found = redactor.redact_text(sample)
    assert "1HGCM82633A004352" not in scrubbed
    assert "ABC-1234" not in scrubbed
    assert "555-019-4821" not in scrubbed
    assert "owner@example.com" not in scrubbed
    assert "742 Evergreen" not in scrubbed
    assert set(types_found) >= {"VIN", "LICENSE_PLATE", "PHONE", "EMAIL", "STREET_ADDRESS"}


def test_pii_redactor_invokes_cloud_dlp_when_configured() -> None:
    class FakeDlpClient:
        def __init__(self) -> None:
            self.called = False

        def deidentify_content(self, *, request: dict) -> SimpleNamespace:
            self.called = True
            val = request["item"]["value"].replace("owner@example.com", "[EMAIL_ADDRESS]")
            return SimpleNamespace(item=SimpleNamespace(value=val))

    fake_dlp = FakeDlpClient()
    redactor = PiiRedactor(
        project_id="synthetic-test-project",
        enable_cloud_dlp=True,
        dlp_client=fake_dlp,
    )
    scrubbed, types_found = redactor.redact_text("Contact owner@example.com")
    assert fake_dlp.called is True
    assert "[EMAIL_ADDRESS]" in scrubbed
    assert "CLOUD_DLP" in types_found


def test_opentelemetry_distributed_tracing_captures_scrubbed_spans() -> None:
    exporter = InMemorySpanExporter()
    provider = configure_tracing(exporter=exporter, force_reconfigure=True)
    with trace_span(
        "test.parent_request",
        {"owner_email": "driver@example.com", "vehicle_id": "veh_family_suv"},
    ):
        with trace_span("test.child_tool", {"tool": "check_open_safety_recalls"}):
            pass
    provider.force_flush()

    spans = exporter.get_finished_spans()
    names = [s.name for s in spans]
    assert "test.parent_request" in names
    assert "test.child_tool" in names
    parent_span = next(s for s in spans if s.name == "test.parent_request")
    assert parent_span.attributes["owner_email"] == "[REDACTED_EMAIL]"


@pytest.mark.asyncio
async def test_intent_outcome_audit_plugin_lifecycle_and_error_recovery() -> None:
    plugin = IntentOutcomeAuditPlugin()
    fake_tool = SimpleNamespace(name="check_open_safety_recalls")
    fake_ctx = SimpleNamespace(
        function_call_id="fc_123",
        invocation_id="inv_456",
        agent_name="diagnostics_lookup_agent",
    )

    before_res = await plugin.before_tool_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={"vehicle_id": "veh_family_suv"},
        tool_context=fake_ctx,  # type: ignore[arg-type]
    )
    assert before_res is None

    after_res = await plugin.after_tool_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={"vehicle_id": "veh_family_suv"},
        tool_context=fake_ctx,  # type: ignore[arg-type]
        result={"status": "ok", "open_recall_count": 2},
    )
    assert after_res is None

    # Simulate unexpected tool crash -> returns guided ToolErrorResponse
    error_res = await plugin.on_tool_error_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={"vehicle_id": "veh_family_suv"},
        tool_context=fake_ctx,  # type: ignore[arg-type]
        error=RuntimeError("transient backend timeout"),
    )
    assert error_res is not None
    assert error_res["status"] == "error"
    assert error_res["error_code"] == "INTERNAL_TOOL_EXCEPTION"
    assert "recovery_instructions" in error_res
