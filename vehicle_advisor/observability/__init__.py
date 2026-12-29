"""Temporary package export for PII redaction (replaced by Model Armor next)."""

from vehicle_advisor.observability.pii_redactor import PiiRedactor, get_pii_redactor

__all__ = ["PiiRedactor", "get_pii_redactor"]
