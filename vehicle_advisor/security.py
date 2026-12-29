"""Cloud Model Armor PII/safety checks and Secret Manager access.

All PII redaction (VINs, license plates, phone numbers, emails, addresses) and
prompt-injection screening run through Google Cloud Model Armor instead of
custom Python regex rules. Runtime secrets come from Cloud Secret Manager.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any

from vehicle_advisor.config import get_settings

_IN_SANITIZE = threading.local()
_SAFE_TOKENS = frozenset(
    {
        "ok",
        "error",
        "confirmed",
        "pending_confirmation",
        "cancelled_by_user",
        "firestore",
        "local_file",
        "info",
        "warning",
        "debug",
        "critical",
    }
)
_SAFE_PREFIXES = ("cor_", "mem_", "APT-", "REC-", "e-", "fc_", "inv_", "tool.")


@dataclass(frozen=True)
class SanitizationOutcome:
    """Result returned by Google Cloud Model Armor for one text string."""

    clean_text: str
    pii_redacted: bool = False
    blocked_reasons: list[str] = field(default_factory=list)
    info_types: list[str] = field(default_factory=list)


def _is_match(match_state: Any) -> bool:
    """Return True when a Model Armor filter reports MATCH_FOUND."""
    if match_state is None:
        return False
    name = getattr(match_state, "name", None)
    if name is not None:
        return str(name) == "MATCH_FOUND"
    raw = str(match_state).upper()
    return raw == "MATCH_FOUND" or raw.endswith(".MATCH_FOUND")


def _is_plain_identifier(text: str) -> bool:
    """Skip Model Armor RPCs on short internal IDs, timestamps, and enum names."""
    if not text or len(text) < 5:
        return True
    if text.lower() in _SAFE_TOKENS or text.startswith(_SAFE_PREFIXES):
        return True
    # Pure snake_case or dotted module names with no spaces, @, or digits cannot hold PII.
    if not any(ch.isspace() or ch == "@" or ch.isdigit() for ch in text):
        return all(ch.isalnum() or ch in {"_", ".", "-", "/"} for ch in text)
    # ISO UTC timestamps and 16/32-char lowercase hex trace or span IDs.
    if len(text) >= 19 and text[:4].isdigit() and text[4] == "-" and "T" in text:
        return True
    if len(text) in {16, 32} and all(ch in "0123456789abcdef" for ch in text):
        return True
    return False


class ModelArmorSanitizer:
    """Calls Google Cloud Model Armor to scrub PII and block unsafe prompts."""

    def __init__(
        self,
        *,
        template_name: str | None = None,
        location: str | None = None,
        client: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.template_name = (
            template_name if template_name is not None else settings.model_armor_template
        )
        self.location = location or settings.model_armor_location
        self._client = client
        self._cache: dict[tuple[str, str], SanitizationOutcome] = {}

    def _get_client(self) -> Any | None:
        """Create the regional Model Armor client on first use."""
        if self._client is not None:
            return self._client
        if not self.template_name:
            return None
        try:
            from google.api_core.client_options import ClientOptions
            from google.cloud import modelarmor_v1

            self._client = modelarmor_v1.ModelArmorClient(
                transport="rest",
                client_options=ClientOptions(
                    api_endpoint=f"modelarmor.{self.location}.rep.googleapis.com"
                ),
            )
            return self._client
        except Exception:
            return None

    def _parse_result(
        self, sanitization_result: Any, original_text: str
    ) -> SanitizationOutcome:
        """Extract blocked filter reasons and scrubbed SDP text from Model Armor."""
        filters = getattr(sanitization_result, "filter_results", None) or {}
        blocked: list[str] = []

        pi_entry = filters.get("pi_and_jailbreak")
        pi_res = getattr(pi_entry, "pi_and_jailbreak_filter_result", None) if pi_entry else None
        if _is_match(getattr(pi_res, "match_state", None)):
            blocked.append("prompt_injection")

        uri_entry = filters.get("malicious_uri")
        uri_res = getattr(uri_entry, "malicious_uri_filter_result", None) if uri_entry else None
        if _is_match(getattr(uri_res, "match_state", None)):
            blocked.append("malicious_uri")

        rai_entry = filters.get("rai")
        rai_res = getattr(rai_entry, "rai_filter_result", None) if rai_entry else None
        if _is_match(getattr(rai_res, "match_state", None)):
            blocked.append("rai_safety")

        clean_text = original_text
        pii_redacted = False
        info_types: list[str] = []

        sdp_entry = filters.get("sdp")
        sdp_res = getattr(sdp_entry, "sdp_filter_result", None) if sdp_entry else None
        deid = getattr(sdp_res, "deidentify_result", None) if sdp_res else None
        deid_data = getattr(deid, "data", None) if deid else None
        scrubbed = getattr(deid_data, "text", "") if deid_data else ""
        if scrubbed and scrubbed != original_text:
            clean_text = scrubbed
            pii_redacted = True
            raw_types = getattr(deid, "info_types", None) or []
            info_types = [str(item) for item in raw_types] or ["CLOUD_MODEL_ARMOR_SDP"]

        return SanitizationOutcome(
            clean_text=clean_text,
            pii_redacted=pii_redacted,
            blocked_reasons=blocked,
            info_types=info_types,
        )

    def _call_model_armor(self, mode: str, text: str) -> SanitizationOutcome:
        if not text or not self.template_name:
            return SanitizationOutcome(clean_text=text)
        if getattr(_IN_SANITIZE, "active", False):
            return SanitizationOutcome(clean_text=text)

        cache_key = (mode, text)
        if cache_key in self._cache:
            return self._cache[cache_key]

        client = self._get_client()
        if client is None:
            return SanitizationOutcome(clean_text=text)

        _IN_SANITIZE.active = True
        try:
            from google.cloud import modelarmor_v1

            data_item = modelarmor_v1.DataItem(text=text)
            if mode == "response":
                req = modelarmor_v1.SanitizeModelResponseRequest(
                    name=self.template_name,
                    model_response_data=data_item,
                )
                resp = client.sanitize_model_response(request=req)
            else:
                req = modelarmor_v1.SanitizeUserPromptRequest(
                    name=self.template_name,
                    user_prompt_data=data_item,
                )
                resp = client.sanitize_user_prompt(request=req)

            outcome = self._parse_result(resp.sanitization_result, text)
            if len(self._cache) >= 256:
                self._cache.clear()
            self._cache[cache_key] = outcome
            return outcome
        except Exception:
            return SanitizationOutcome(clean_text=text)
        finally:
            _IN_SANITIZE.active = False

    def sanitize_prompt(self, text: str) -> SanitizationOutcome:
        """Screen and redact a user prompt with Cloud Model Armor."""
        return self._call_model_armor("prompt", text)

    def sanitize_response(self, text: str) -> SanitizationOutcome:
        """Screen and redact a model reply with Cloud Model Armor."""
        return self._call_model_armor("response", text)

    def redact_text(self, text: str) -> tuple[str, list[str]]:
        """Redact PII from text via Cloud Model Armor and return matched types."""
        outcome = self.sanitize_prompt(text)
        return outcome.clean_text, outcome.info_types

    def redact_value(self, value: Any) -> Any:
        """Recursively scrub strings in dicts or lists before logging or tracing."""
        if isinstance(value, str):
            if _is_plain_identifier(value):
                return value
            clean, _ = self.redact_text(value)
            return clean
        if isinstance(value, dict):
            return {k: self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value


class SecretManagerProvider:
    """Loads and caches runtime secrets from Google Cloud Secret Manager."""

    def __init__(
        self,
        project_id: str | None = None,
        client: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.project_id = project_id if project_id is not None else settings.gcp_project_id
        self._client = client
        self._cache: dict[str, str] = {}

    def _get_client(self) -> Any | None:
        if self._client is not None:
            return self._client
        if not self.project_id:
            return None
        try:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
            return self._client
        except Exception:
            return None

    def get_secret(
        self,
        *,
        secret_id: str,
        version: str = "latest",
        env_fallback: str | None = None,
        default: str | None = None,
    ) -> str:
        """Read a secret from cache, Cloud Run env mount, Secret Manager, or test default."""
        cache_key = f"{self.project_id}:{secret_id}:{version}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        if env_fallback:
            env_val = os.getenv(env_fallback)
            if env_val:
                self._cache[cache_key] = env_val
                return env_val

        client = self._get_client()
        if client is not None and self.project_id:
            resource_name = (
                f"projects/{self.project_id}/secrets/{secret_id}/versions/{version}"
            )
            try:
                response = client.access_secret_version(request={"name": resource_name})
                secret_value = response.payload.data.decode("utf-8").strip()
                self._cache[cache_key] = secret_value
                return secret_value
            except Exception:
                pass

        if default is not None:
            return default

        raise RuntimeError(
            f"Secret '{secret_id}' was not found in Secret Manager or environment variables."
        )


_DEFAULT_SANITIZER: ModelArmorSanitizer | None = None
_DEFAULT_SECRETS: SecretManagerProvider | None = None


def get_sanitizer() -> ModelArmorSanitizer:
    """Return the shared Cloud Model Armor sanitizer."""
    global _DEFAULT_SANITIZER
    if _DEFAULT_SANITIZER is None:
        _DEFAULT_SANITIZER = ModelArmorSanitizer()
    return _DEFAULT_SANITIZER


def set_sanitizer_for_tests(sanitizer: ModelArmorSanitizer | None) -> None:
    """Swap in a mock Model Armor sanitizer during unit tests."""
    global _DEFAULT_SANITIZER
    _DEFAULT_SANITIZER = sanitizer


def get_secret_provider() -> SecretManagerProvider:
    """Return the shared Secret Manager provider."""
    global _DEFAULT_SECRETS
    if _DEFAULT_SECRETS is None:
        _DEFAULT_SECRETS = SecretManagerProvider()
    return _DEFAULT_SECRETS
