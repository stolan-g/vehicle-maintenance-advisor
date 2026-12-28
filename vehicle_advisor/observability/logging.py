"""Structured JSON logging for Cloud Logging and OpenTelemetry.

Adds ISO timestamps, Cloud Logging severity, active trace and span IDs, and
scrubs PII from every log record before printing JSON.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace

from vehicle_advisor.observability.pii_redactor import get_pii_redactor

_CONFIGURED = False


def _inject_cloud_logging_severity(
    _logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Maps Python log levels to Google Cloud Logging ``severity`` values."""
    mapping = {
        "debug": "DEBUG",
        "info": "INFO",
        "warning": "WARNING",
        "warn": "WARNING",
        "error": "ERROR",
        "critical": "CRITICAL",
        "exception": "ERROR",
    }
    event_dict["severity"] = mapping.get(method_name.lower(), "INFO")
    return event_dict


def _inject_otel_trace_context(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Correlates structured JSON logs with the active OpenTelemetry span."""
    span = trace.get_current_span()
    span_context = span.get_span_context() if span is not None else None
    if span_context is not None and span_context.is_valid:
        event_dict["trace_id"] = format(span_context.trace_id, "032x")
        event_dict["span_id"] = format(span_context.span_id, "016x")
    return event_dict


def _scrub_pii_processor(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Scrubs raw VINs, emails, phone numbers, and plates before writing logs."""
    redactor = get_pii_redactor()
    return {k: redactor.redact_value(v) for k, v in event_dict.items()}


def configure_structured_logging(level: int = logging.INFO) -> None:
    """Configures process-wide structured JSON logging once."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _inject_cloud_logging_severity,
            _inject_otel_trace_context,
            _scrub_pii_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    _CONFIGURED = True


def get_logger(name: str) -> structlog.BoundLogger:
    """Returns a bound structured JSON logger for the given module name."""
    configure_structured_logging()
    return structlog.get_logger(component=name)
