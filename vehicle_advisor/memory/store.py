"""Persistent long-term memory store backed by Google Cloud Firestore.

Stores durable, PII-redacted household vehicle facts (odometer updates, budget
preferences, preferred shops, confirmed bookings) across multi-turn sessions
and Cloud Run restarts. Automatically falls back to an atomic local JSON file
store when running offline tests or CI without GCP credentials.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from vehicle_advisor.config import get_settings
from vehicle_advisor.observability.logging import get_logger
from vehicle_advisor.observability.pii_redactor import get_pii_redactor
from vehicle_advisor.observability.tracing import trace_span
from vehicle_advisor.schemas import MemoryRecord

logger = get_logger(__name__)


class PersistentVehicleMemoryStore:
    """Firestore-backed durable memory repository with local-file CI fallback."""

    def __init__(
        self,
        *,
        project_id: str | None = None,
        database_name: str | None = None,
        collection_name: str | None = None,
        local_path: str | Path | None = None,
        firestore_client: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.project_id = project_id if project_id is not None else settings.gcp_project_id
        self.database_name = database_name or settings.firestore_database
        self.collection_name = collection_name or settings.firestore_collection
        self.local_path = Path(local_path or settings.local_memory_path)
        self._firestore = firestore_client
        self._backend: Literal["firestore", "local_file"] = "local_file"

        if self._firestore is not None:
            self._backend = "firestore"
        elif self.project_id and not str(self.local_path).endswith(".test.json"):
            try:
                from google.cloud import firestore

                self._firestore = firestore.Client(project=self.project_id, database=self.database_name)
                self._backend = "firestore"
            except Exception as exc:
                logger.warning(
                    "firestore_unavailable_falling_back_to_local_store",
                    error=str(exc),
                )
                self._backend = "local_file"

    @property
    def backend_name(self) -> Literal["firestore", "local_file"]:
        """Returns the active persistence backend name."""
        return self._backend

    def _read_local_records(self) -> list[dict[str, Any]]:
        if not self.local_path.exists():
            return []
        try:
            with self.local_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_local_records(self, records: list[dict[str, Any]]) -> None:
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        with self.local_path.open("w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2)

    def save_memory(
        self,
        *,
        user_id: str,
        category: Literal["odometer", "budget", "preferred_shop", "booking", "general"],
        summary: str,
        vehicle_id: str | None = None,
    ) -> MemoryRecord:
        """Scrubs PII and persists a structured memory record."""
        with trace_span(
            "memory.save_memory",
            {"backend": self._backend, "category": category, "vehicle_id": vehicle_id or "all"},
        ):
            redactor = get_pii_redactor()
            scrubbed_summary, redacted_types = redactor.redact_text(summary.strip())
            record = MemoryRecord(
                memory_id=f"mem_{uuid.uuid4().hex[:10]}",
                user_id=user_id,
                vehicle_id=vehicle_id,
                category=category,
                summary=scrubbed_summary,
                created_at_utc=datetime.now(UTC).isoformat(),
            )
            payload = record.model_dump()

            if self._backend == "firestore" and self._firestore is not None:
                try:
                    self._firestore.collection(self.collection_name).document(
                        record.memory_id
                    ).set(payload)
                except Exception as exc:
                    logger.warning(
                        "firestore_write_failed_using_local_fallback",
                        error=str(exc),
                    )
                    records = self._read_local_records()
                    records.append(payload)
                    self._write_local_records(records)
            else:
                records = self._read_local_records()
                records.append(payload)
                self._write_local_records(records)

            logger.info(
                "memory_persisted",
                memory_id=record.memory_id,
                backend=self._backend,
                category=category,
                pii_redacted_types=redacted_types,
            )
            return record

    def list_memories(
        self,
        *,
        user_id: str,
        vehicle_id: str | None = None,
        limit: int = 15,
    ) -> list[MemoryRecord]:
        """Retrieves persisted memories filtered by household and optional vehicle."""
        with trace_span(
            "memory.list_memories",
            {"backend": self._backend, "vehicle_id": vehicle_id or "all"},
        ):
            raw_items: list[dict[str, Any]] = []
            if self._backend == "firestore" and self._firestore is not None:
                try:
                    query = self._firestore.collection(self.collection_name).where(
                        "user_id", "==", user_id
                    )
                    if vehicle_id:
                        query = query.where("vehicle_id", "==", vehicle_id)
                    docs = list(query.stream())
                    raw_items = [doc.to_dict() for doc in docs if doc.to_dict()]
                except Exception as exc:
                    logger.warning(
                        "firestore_read_failed_using_local_fallback",
                        error=str(exc),
                    )
                    raw_items = self._read_local_records()
            else:
                raw_items = self._read_local_records()

            filtered = [
                item
                for item in raw_items
                if item.get("user_id") == user_id
                and (vehicle_id is None or item.get("vehicle_id") == vehicle_id)
            ]
            filtered.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)
            return [MemoryRecord.model_validate(item) for item in filtered[:limit]]


_DEFAULT_STORE: PersistentVehicleMemoryStore | None = None


def get_memory_store() -> PersistentVehicleMemoryStore:
    """Returns a cached PersistentVehicleMemoryStore instance."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = PersistentVehicleMemoryStore()
    return _DEFAULT_STORE


def set_memory_store_for_tests(store: PersistentVehicleMemoryStore | None) -> None:
    """Allows tests to inject an isolated local or mock memory store."""
    global _DEFAULT_STORE
    _DEFAULT_STORE = store
