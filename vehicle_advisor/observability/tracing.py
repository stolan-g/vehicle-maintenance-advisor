"""OpenTelemetry distributed tracing with Google Cloud Trace export."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.pii_redactor import get_pii_redactor

_TRACER_INITIALIZED = False
_TRACER_PROVIDER: TracerProvider | None = None


def configure_tracing(
    *,
    service_name: str = "vehicle-maintenance-advisor",
    exporter: SpanExporter | None = None,
    force_reconfigure: bool = False,
) -> TracerProvider:
    """Initializes the OpenTelemetry TracerProvider with Cloud Trace support.

    When ``ENABLE_CLOUD_TRACE=true`` and ``GOOGLE_CLOUD_PROJECT`` is set, spans
    are batched asynchronously to Google Cloud Trace via
    ``CloudTraceSpanExporter``. In tests, a custom ``InMemorySpanExporter`` can
    be supplied directly.
    """
    global _TRACER_INITIALIZED, _TRACER_PROVIDER

    if _TRACER_INITIALIZED and _TRACER_PROVIDER is not None and not force_reconfigure:
        return _TRACER_PROVIDER

    resource = Resource.create({"service.name": service_name})
    provider = TracerProvider(resource=resource)

    selected_exporter = exporter
    settings = get_settings()
    if selected_exporter is None and settings.enable_cloud_trace and settings.gcp_project_id:
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            selected_exporter = CloudTraceSpanExporter(
                project_id=settings.gcp_project_id
            )
        except Exception:
            selected_exporter = None

    if selected_exporter is not None:
        provider.add_span_processor(BatchSpanProcessor(selected_exporter))

    if not _TRACER_INITIALIZED:
        trace.set_tracer_provider(provider)
    _TRACER_PROVIDER = provider
    _TRACER_INITIALIZED = True
    return provider


def get_tracer(name: str = "vehicle_advisor") -> trace.Tracer:
    """Returns a configured OpenTelemetry tracer."""
    provider = configure_tracing()
    return provider.get_tracer(name)


@contextmanager
def trace_span(
    span_name: str, attributes: dict[str, Any] | None = None
) -> Iterator[trace.Span]:
    """Context manager creating a linked child span with PII-scrubbed attributes."""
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
