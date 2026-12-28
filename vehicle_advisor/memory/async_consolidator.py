"""Asynchronous background memory consolidation to avoid blocking user turns.

Extracts durable household vehicle facts (odometer updates, budget ceilings,
preferred shops) from conversational turns, scrubs all PII before storage, and
writes asynchronously to the persistent store via ``asyncio.create_task``.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from vehicle_advisor.memory.store import PersistentVehicleMemoryStore, get_memory_store
from vehicle_advisor.observability.logging import get_logger
from vehicle_advisor.observability.pii_redactor import get_pii_redactor
from vehicle_advisor.observability.tracing import trace_span
from vehicle_advisor.schemas import MemoryRecord

logger = get_logger(__name__)

_VEHICLE_ID_RE = re.compile(r"\b(veh_[a-z0-9_]+)\b", re.IGNORECASE)
_ODOMETER_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d{4,6})\s*(?:miles|mi)\b", re.IGNORECASE)
_BUDGET_RE = re.compile(
    r"(?:budget(?:\s+(?:is|of|around|under|cap))?\s*[:=]?\s*\$?\s*(\d{2,5}(?:\.\d{1,2})?))|"
    r"(?:\$(\d{2,5}(?:\.\d{1,2})?)\s*budget)",
    re.IGNORECASE,
)
_SHOP_RE = re.compile(r"\b(shop_[a-z0-9_]+)\b", re.IGNORECASE)


class AsyncMemoryConsolidator:
    """Runs non-blocking background memory extraction and persistence tasks."""

    def __init__(self, store: PersistentVehicleMemoryStore | None = None) -> None:
        self._store = store
        self._background_tasks: set[asyncio.Task[list[MemoryRecord]]] = set()

    def _resolve_store(self) -> PersistentVehicleMemoryStore:
        return self._store or get_memory_store()

    def extract_durable_facts(
        self, text: str
    ) -> list[tuple[str, str | None, str]]:
        """Extracts ``(category, vehicle_id, summary)`` tuples from PII-scrubbed text."""
        redactor = get_pii_redactor()
        scrubbed_text, _ = redactor.redact_text(text)

        veh_match = _VEHICLE_ID_RE.search(scrubbed_text)
        vehicle_id = veh_match.group(1).lower() if veh_match else None
        facts: list[tuple[str, str | None, str]] = []

        odo_match = _ODOMETER_RE.search(scrubbed_text)
        if odo_match:
            miles = int(odo_match.group(1).replace(",", ""))
            facts.append(
                (
                    "odometer",
                    vehicle_id,
                    f"Reported odometer reading: {miles:,} miles.",
                )
            )

        budget_match = _BUDGET_RE.search(scrubbed_text)
        if budget_match:
            raw_amount = budget_match.group(1) or budget_match.group(2)
            amount = float(raw_amount)
            facts.append(
                (
                    "budget",
                    vehicle_id,
                    f"Stated maintenance budget target: ${amount:.2f}.",
                )
            )

        shop_match = _SHOP_RE.search(scrubbed_text)
        if shop_match:
            shop_id = shop_match.group(1).lower()
            facts.append(
                (
                    "preferred_shop",
                    vehicle_id,
                    f"Preferred service shop referenced: {shop_id}.",
                )
            )

        return facts

    async def consolidate_turn(
        self,
        *,
        user_id: str,
        turn_text: str,
    ) -> list[MemoryRecord]:
        """Asynchronously extracts and persists PII-redacted memories for one turn."""
        with trace_span("memory.async_consolidate_turn", {"user_id": user_id}):
            facts = self.extract_durable_facts(turn_text)
            if not facts:
                return []

            store = self._resolve_store()
            saved: list[MemoryRecord] = []
            for category, vehicle_id, summary in facts:
                # Offload blocking I/O (Firestore / disk) to a worker thread.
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
        """Fires non-blocking background consolidation on the active event loop.

        Returns the created ``asyncio.Task`` (tracked to prevent premature GC)
        or ``None`` if no running event loop is active.
        """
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
        self._background_tasks.add(task)
        task.add_done_callback(self._on_task_done)
        logger.info("async_memory_consolidation_scheduled", user_id=user_id)
        return task

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._background_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "async_memory_consolidation_failed",
                error=str(exc),
            )

    async def flush(self) -> None:
        """Awaits all in-flight background consolidation tasks (used in tests/shutdown)."""
        if self._background_tasks:
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)


_DEFAULT_CONSOLIDATOR: AsyncMemoryConsolidator | None = None


def get_async_consolidator() -> AsyncMemoryConsolidator:
    """Returns the default AsyncMemoryConsolidator singleton."""
    global _DEFAULT_CONSOLIDATOR
    if _DEFAULT_CONSOLIDATOR is None:
        _DEFAULT_CONSOLIDATOR = AsyncMemoryConsolidator()
    return _DEFAULT_CONSOLIDATOR
