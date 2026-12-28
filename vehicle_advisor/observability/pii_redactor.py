"""PII redaction using Google Cloud DLP with local regex backup.

Strips out sensitive personal and car details (17-character VINs, license
plates, phone numbers, email addresses, street addresses, and payment cards)
before data is written to logs, traces, or saved memory.
"""

from __future__ import annotations

import re
from typing import Any

from vehicle_advisor.config import get_settings


# Standard 17-character VIN excludes I, O, Q and must contain both letters and digits.
_VIN_PATTERN = re.compile(
    r"\b(?=[A-HJ-NPR-Z0-9]{17}\b)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])(?=[A-HJ-NPR-Z0-9]*\d)[A-HJ-NPR-Z0-9]{17}\b"
)
_EMAIL_PATTERN = re.compile(
    r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b"
)
_PHONE_PATTERN = re.compile(
    r"(?<!\w)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)"
)
_LICENSE_PLATE_PATTERN = re.compile(
    r"(?i)\b(license\s*plate|plate\s*(?:number|no\.?|#)?)\s*[:=#-]?\s*([A-Z0-9]{2,4}[-\s]?[A-Z0-9]{2,4})\b"
)
_CREDIT_CARD_PATTERN = re.compile(
    r"\b(?:\d[ -]*?){13,16}\b"
)
_STREET_ADDRESS_PATTERN = re.compile(
    r"\b\d{1,5}\s+[A-Za-z0-9.\s]{2,35}\s+(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct)\b\.?",
    re.IGNORECASE,
)


class PiiRedactor:
    """Scrubs PII from text and nested dictionaries using Cloud DLP plus regex."""

    def __init__(
        self,
        project_id: str | None = None,
        enable_cloud_dlp: bool | None = None,
        dlp_client: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.project_id = project_id if project_id is not None else settings.gcp_project_id
        self.enable_cloud_dlp = (
            enable_cloud_dlp
            if enable_cloud_dlp is not None
            else settings.enable_cloud_dlp
        )
        self._dlp_client = dlp_client

    def _get_dlp_client(self) -> Any | None:
        """Lazily initializes the Google Cloud DLP (Sensitive Data Protection) client."""
        if self._dlp_client is not None:
            return self._dlp_client
        if not (self.enable_cloud_dlp and self.project_id):
            return None
        try:
            from google.cloud import dlp_v2

            self._dlp_client = dlp_v2.DlpServiceClient()
            return self._dlp_client
        except Exception:
            return None

    def _deidentify_with_cloud_dlp(self, text: str) -> str:
        """Calls Google Cloud Sensitive Data Protection (DLP) deidentify_content."""
        client = self._get_dlp_client()
        if client is None or not text:
            return text
        try:
            parent = f"projects/{self.project_id}/locations/global"
            inspect_config = {
                "info_types": [
                    {"name": "EMAIL_ADDRESS"},
                    {"name": "PHONE_NUMBER"},
                    {"name": "STREET_ADDRESS"},
                    {"name": "CREDIT_CARD_NUMBER"},
                    {"name": "VEHICLE_IDENTIFICATION_NUMBER"},
                ]
            }
            deidentify_config = {
                "info_type_transformations": {
                    "transformations": [
                        {
                            "primitive_transformation": {
                                "replace_with_info_type_config": {}
                            }
                        }
                    ]
                }
            }
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "inspect_config": inspect_config,
                    "deidentify_config": deidentify_config,
                    "item": {"value": text},
                }
            )
            return str(response.item.value)
        except Exception:
            # Fall back to local regex scrubbing if Cloud DLP is unreachable.
            return text

    def redact_text(self, text: str) -> tuple[str, list[str]]:
        """Redacts PII from text and returns ``(scrubbed_text, redacted_types)``."""
        if not text:
            return text, []

        redacted_types: list[str] = []
        scrubbed = self._deidentify_with_cloud_dlp(text)
        if scrubbed != text:
            redacted_types.append("CLOUD_DLP")

        def _sub(pattern: re.Pattern[str], repl: Any, label: str, current: str) -> str:
            updated, count = pattern.subn(repl, current)
            if count > 0 and label not in redacted_types:
                redacted_types.append(label)
            return updated

        scrubbed = _sub(_VIN_PATTERN, "[REDACTED_VIN]", "VIN", scrubbed)
        scrubbed = _sub(_EMAIL_PATTERN, "[REDACTED_EMAIL]", "EMAIL", scrubbed)
        scrubbed = _sub(_PHONE_PATTERN, "[REDACTED_PHONE]", "PHONE", scrubbed)
        scrubbed = _sub(
            _LICENSE_PLATE_PATTERN,
            lambda m: f"{m.group(1)}: [REDACTED_LICENSE_PLATE]",
            "LICENSE_PLATE",
            scrubbed,
        )
        scrubbed = _sub(
            _STREET_ADDRESS_PATTERN, "[REDACTED_ADDRESS]", "STREET_ADDRESS", scrubbed
        )
        scrubbed = _sub(
            _CREDIT_CARD_PATTERN, "[REDACTED_PAYMENT_CARD]", "CREDIT_CARD", scrubbed
        )
        return scrubbed, redacted_types

    def redact_value(self, value: Any) -> Any:
        """Recursively scrubs PII from strings, lists, tuples, and dictionaries."""
        if isinstance(value, str):
            scrubbed, _ = self.redact_text(value)
            return scrubbed
        if isinstance(value, dict):
            return {str(k): self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value


_DEFAULT_REDACTOR: PiiRedactor | None = None


def get_pii_redactor() -> PiiRedactor:
    """Returns a cached default PiiRedactor instance."""
    global _DEFAULT_REDACTOR
    if _DEFAULT_REDACTOR is None:
        _DEFAULT_REDACTOR = PiiRedactor()
    return _DEFAULT_REDACTOR
