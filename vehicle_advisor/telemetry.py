"""Structured JSON logging and OpenTelemetry Cloud Trace helpers.

Adds timestamps, Cloud Logging severity, and active trace IDs to every JSON log
line, and scrubs personal info before logs or trace spans are written.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import structlog
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.pii_redactor import get_pii_redactor

_LOGGING_READY = False
_TRACER_READY = False
_TRACER_PROVIDER: TracerProvider | None = None

_SEVERITY_MAP = {
    "debug": "DEBUG",
    "info": "INFO",
    "warning": "WARNING",
    "warn": "WARNING",
    "error": "ERROR",
    "critical": "CRITICAL",
    "exception": "ERROR",
}


def _add_severity(_logger: Any, method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    event_dict["severity"] = _SEVERITY_MAP.get(method_name.lower(), "INFO")
    return event_dict


def _add_trace_ids(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    span = trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    return event_dict


def _scrub_log_fields(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    redactor = get_pii_redactor()
    return {key: redactor.redact_value(val) for key, val in event_dict.items()}


def configure_structured_logging(level: int = logging.INFO) -> None:
    """Turn on structured JSON logging once per process."""
    global _LOGGING_READY
    if _LOGGING_READY:
        return

    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_severity,
            _add_trace_ids,
            _scrub_log_fields,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    _LOGGING_READY = True


def get_logger(name: str) -> structlog.BoundLogger:
    """Return a JSON logger tagged with the module name."""
    configure_structured_logging()
    return structlog.get_logger(component=name)


def configure_tracing(
    *,
    service_name: str = "vehicle-maintenance-advisor",
    exporter: SpanExporter | None = None,
    force_reconfigure: bool = False,
) -> TracerProvider:
    """Set up OpenTelemetry tracing and export spans to Cloud Trace when enabled."""
    global _TRACER_READY, _TRACER_PROVIDER
    if _TRACER_READY and _TRACER_PROVIDER is not None and not force_reconfigure:
        return _TRACER_PROVIDER

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    selected_exporter = exporter
    settings = get_settings()

    if selected_exporter is None and settings.enable_cloud_trace and settings.gcp_project_id:
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            selected_exporter = CloudTraceSpanExporter(project_id=settings.gcp_project_id)
        except Exception:
            selected_exporter = None

    if selected_exporter is not None:
        provider.add_span_processor(BatchSpanProcessor(selected_exporter))

    if not _TRACER_READY:
        trace.set_tracer_provider(provider)
    _TRACER_PROVIDER = provider
    _TRACER_READY = True
    return provider


def get_tracer(name: str = "vehicle_advisor") -> trace.Tracer:
    """Return the OpenTelemetry tracer."""
    return configure_tracing().get_tracer(name)


@contextmanager
def trace_span(
    span_name: str, attributes: dict[str, Any] | None = None
) -> Iterator[trace.Span]:
    """Create a child trace span and scrub any sensitive attributes first."""
    tracer = get_tracer()
    redactor = get_pii_redactor()
    with tracer.start_as_current_span(span_name) as span:
        if attributes:
            for key, raw_val in attributes.items():
                clean_val = redactor.redact_value(raw_val)
                if isinstance(clean_val, (str, bool, int, float)):
                    span.set_attribute(key, clean_val)
                else:
                    span.set_attribute(key, str(clean_val))
        yield span
