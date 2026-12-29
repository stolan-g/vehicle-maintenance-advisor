"""Persistent household memory, background saves, and ADK history compaction.

Saves non-sensitive car notes (mileage, budget, preferred shop, bookings) in
Cloud Firestore (`vehicle-advisor-db`) with a local JSON file fallback for
offline tests. Background writes run via asyncio.create_task so they do not
slow down user replies.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from google.adk.apps.app import EventsCompactionConfig

from vehicle_advisor.config import AppSettings, get_settings
from vehicle_advisor.observability.pii_redactor import get_pii_redactor
from vehicle_advisor.schemas import MemoryRecord
from vehicle_advisor.telemetry import get_logger, trace_span

logger = get_logger(__name__)

_VEHICLE_ID_RE = re.compile(r"\b(veh_[a-z0-9_]+)\b", re.IGNORECASE)
_ODOMETER_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d{4,6})\s*(?:miles|mi)\b", re.IGNORECASE)
_BUDGET_RE = re.compile(
    r"(?:budget(?:\s+(?:is|of|around|under|cap))?\s*[:=]?\s*\$?\s*(\d{2,5}(?:\.\d{1,2})?))|"
    r"(?:\$(\d{2,5}(?:\.\d{1,2})?)\s*budget)",
    re.IGNORECASE,
)
_SHOP_RE = re.compile(r"\b(shop_[a-z0-9_]+)\b", re.IGNORECASE)


def build_compaction_config(settings: AppSettings | None = None) -> EventsCompactionConfig:
    """Return ADK history compaction settings so long chats stay small."""
    cfg = settings or get_settings()
    return EventsCompactionConfig(
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
    )


class PersistentVehicleMemoryStore:
    """Saves and loads household car notes in Firestore or a local JSON file."""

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

                self._firestore = firestore.Client(
                    project=self.project_id,
                    database=self.database_name,
                )
                self._backend = "firestore"
            except Exception as exc:
                logger.warning("firestore_unavailable_using_local_file", error=str(exc))

    @property
    def backend_name(self) -> Literal["firestore", "local_file"]:
        """Return whether Firestore or the local test file is active."""
        return self._backend

    def _read_local(self) -> list[dict[str, Any]]:
        if not self.local_path.exists():
            return []
        try:
            with self.local_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_local(self, records: list[dict[str, Any]]) -> None:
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
        """Scrub personal info and save one note to Firestore or the local file."""
        with trace_span(
            "memory.save_memory",
            {"backend": self._backend, "category": category, "vehicle_id": vehicle_id or "all"},
        ):
            clean_summary, redacted_types = get_pii_redactor().redact_text(summary.strip())
            record = MemoryRecord(
                memory_id=f"mem_{uuid.uuid4().hex[:10]}",
                user_id=user_id,
                vehicle_id=vehicle_id,
                category=category,
                summary=clean_summary,
                created_at_utc=datetime.now(UTC).isoformat(),
            )
            payload = record.model_dump()

            if self._backend == "firestore" and self._firestore is not None:
                try:
                    self._firestore.collection(self.collection_name).document(
                        record.memory_id
                    ).set(payload)
                except Exception as exc:
                    logger.warning("firestore_write_failed_using_local_file", error=str(exc))
                    records = self._read_local()
                    records.append(payload)
                    self._write_local(records)
            else:
                records = self._read_local()
                records.append(payload)
                self._write_local(records)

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
        """Load saved notes for a household, optionally filtered to one car."""
        with trace_span(
            "memory.list_memories",
            {"backend": self._backend, "vehicle_id": vehicle_id or "all"},
        ):
            raw_items: list[dict[str, Any]] = []
            if self._backend == "firestore" and self._firestore is not None:
                try:
                    from google.cloud.firestore_v1.base_query import FieldFilter

                    query = self._firestore.collection(self.collection_name).where(
                        filter=FieldFilter("user_id", "==", user_id)
                    )
                    if vehicle_id:
                        query = query.where(
                            filter=FieldFilter("vehicle_id", "==", vehicle_id)
                        )
                    raw_items = [doc.to_dict() for doc in query.stream() if doc.to_dict()]
                except Exception as exc:
                    logger.warning("firestore_read_failed_using_local_file", error=str(exc))
                    raw_items = self._read_local()
            else:
                raw_items = self._read_local()

            filtered = [
                item
                for item in raw_items
                if item.get("user_id") == user_id
                and (vehicle_id is None or item.get("vehicle_id") == vehicle_id)
            ]
            filtered.sort(key=lambda row: row.get("created_at_utc", ""), reverse=True)
            return [MemoryRecord.model_validate(item) for item in filtered[:limit]]


class AsyncMemoryConsolidator:
    """Pulls out car facts from chat turns and saves them in the background."""

    def __init__(self, store: PersistentVehicleMemoryStore | None = None) -> None:
        self._store = store
        self._tasks: set[asyncio.Task[list[MemoryRecord]]] = set()

    def extract_durable_facts(self, text: str) -> list[tuple[str, str | None, str]]:
        """Pull mileage, budget, and preferred shop facts from scrubbed text."""
        clean_text, _ = get_pii_redactor().redact_text(text)
        veh_match = _VEHICLE_ID_RE.search(clean_text)
        vehicle_id = veh_match.group(1).lower() if veh_match else None
        facts: list[tuple[str, str | None, str]] = []

        odo_match = _ODOMETER_RE.search(clean_text)
        if odo_match:
            miles = int(odo_match.group(1).replace(",", ""))
            facts.append(("odometer", vehicle_id, f"Reported odometer reading: {miles:,} miles."))

        budget_match = _BUDGET_RE.search(clean_text)
        if budget_match:
            amount = float(budget_match.group(1) or budget_match.group(2))
            facts.append(("budget", vehicle_id, f"Stated maintenance budget target: ${amount:.2f}."))

        shop_match = _SHOP_RE.search(clean_text)
        if shop_match:
            shop_id = shop_match.group(1).lower()
            facts.append(("preferred_shop", vehicle_id, f"Preferred service shop referenced: {shop_id}."))

        return facts

    async def consolidate_turn(self, *, user_id: str, turn_text: str) -> list[MemoryRecord]:
        """Save any extracted facts using a worker thread so the UI never blocks."""
        with trace_span("memory.async_consolidate_turn", {"user_id": user_id}):
            facts = self.extract_durable_facts(turn_text)
            if not facts:
                return []

            store = self._store or get_memory_store()
            saved: list[MemoryRecord] = []
            for category, vehicle_id, summary in facts:
                record = await asyncio.to_thread(
                    store.save_memory,
                    user_id=user_id,
                    vehicle_id=vehicle_id,
                    category=category,  # type: ignore[arg-type]
                    summary=summary,
                )
                saved.append(record)

            logger.info(
                "async_memory_consolidation_completed",
                user_id=user_id,
                saved_count=len(saved),
                categories=[r.category for r in saved],
            )
            return saved

    def schedule_background_consolidation(
        self,
        *,
        user_id: str,
        turn_text: str,
    ) -> asyncio.Task[list[MemoryRecord]] | None:
        """Start a background asyncio task to save notes without delaying the reply."""
        if not turn_text or not turn_text.strip():
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        task: asyncio.Task[list[MemoryRecord]] = loop.create_task(
            self.consolidate_turn(user_id=user_id, turn_text=turn_text),
            name=f"memory_consolidate_{user_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        logger.info("async_memory_consolidation_scheduled", user_id=user_id)
        return task

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("async_memory_consolidation_failed", error=str(exc))

    async def flush(self) -> None:
        """Wait for all background save tasks to finish (used in tests)."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


_DEFAULT_STORE: PersistentVehicleMemoryStore | None = None
_DEFAULT_CONSOLIDATOR: AsyncMemoryConsolidator | None = None


def get_memory_store() -> PersistentVehicleMemoryStore:
    """Return the shared memory store instance."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = PersistentVehicleMemoryStore()
    return _DEFAULT_STORE


def set_memory_store_for_tests(store: PersistentVehicleMemoryStore | None) -> None:
    """Swap in a temporary memory store during unit tests."""
    global _DEFAULT_STORE
    _DEFAULT_STORE = store


def get_async_consolidator() -> AsyncMemoryConsolidator:
    """Return the shared background memory consolidator."""
    global _DEFAULT_CONSOLIDATOR
    if _DEFAULT_CONSOLIDATOR is None:
        _DEFAULT_CONSOLIDATOR = AsyncMemoryConsolidator()
    return _DEFAULT_CONSOLIDATOR
