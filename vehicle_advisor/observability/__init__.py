"""Observability layer: structured JSON logs, OpenTelemetry tracing, and PII redaction."""

from vehicle_advisor.observability.logging import configure_structured_logging, get_logger
from vehicle_advisor.observability.pii_redactor import PiiRedactor, get_pii_redactor
from vehicle_advisor.observability.tracing import configure_tracing, trace_span

__all__ = [
    "PiiRedactor",
    "configure_structured_logging",
    "configure_tracing",
    "get_logger",
    "get_pii_redactor",
    "trace_span",
]
