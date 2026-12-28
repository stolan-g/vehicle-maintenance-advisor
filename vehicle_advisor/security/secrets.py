"""Secure runtime secret retrieval backed by Google Cloud Secret Manager.

No API keys or tokens are ever hardcoded in source code. On Cloud Run, secrets
are injected via Secret Manager environment bindings or fetched directly via
Application Default Credentials (ADC) using ``SecretManagerServiceClient``.
"""

from __future__ import annotations

import os
from typing import Any

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.logging import get_logger

logger = get_logger(__name__)


class SecretManagerProvider:
    """Fetches and caches secrets from Google Cloud Secret Manager."""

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
        """Lazily instantiates SecretManagerServiceClient using ADC."""
        if self._client is not None:
            return self._client
        if not self.project_id:
            return None
        try:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
            return self._client
        except Exception as exc:
            logger.warning(
                "secret_manager_client_unavailable",
                error=str(exc),
            )
            return None

    def get_secret(
        self,
        *,
        secret_id: str,
        version: str = "latest",
        env_fallback: str | None = None,
        default: str | None = None,
    ) -> str:
        """Resolves a secret via Cloud Run env mount, Secret Manager API, or local fallback.

        Resolution order:
        1. Process cache (avoids repeated RPCs per request).
        2. Environment variable mounted securely by Cloud Run Secret Manager
           integration (``env_fallback``).
        3. Direct Google Cloud Secret Manager API access via ADC.
        4. Optional synthetic default for local unit tests only.
        """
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
                response = client.access_secret_version(
                    request={"name": resource_name}
                )
                secret_value = response.payload.data.decode("utf-8").strip()
                self._cache[cache_key] = secret_value
                logger.info(
                    "secret_loaded_from_secret_manager",
                    secret_id=secret_id,
                    version=version,
                )
                return secret_value
            except Exception as exc:
                logger.warning(
                    "secret_manager_access_failed",
                    secret_id=secret_id,
                    error=str(exc),
                )

        if default is not None:
            return default

        raise RuntimeError(
            f"Required secret '{secret_id}' could not be resolved from "
            "Google Cloud Secret Manager or mounted environment variables."
        )


_DEFAULT_PROVIDER: SecretManagerProvider | None = None


def get_secret_provider() -> SecretManagerProvider:
    """Returns the cached SecretManagerProvider instance."""
    global _DEFAULT_PROVIDER
    if _DEFAULT_PROVIDER is None:
        _DEFAULT_PROVIDER = SecretManagerProvider()
    return _DEFAULT_PROVIDER
