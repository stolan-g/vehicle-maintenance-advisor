"""Tests for Firestore/local memory, ADK compaction config, and async background saves."""

from __future__ import annotations

from pathlib import Path

import pytest

from vehicle_advisor.memory import (
    AsyncMemoryConsolidator,
    PersistentVehicleMemoryStore,
    build_compaction_config,
)


def test_persistent_memory_store_redacts_pii_before_saving(tmp_path: Path) -> None:
    store = PersistentVehicleMemoryStore(
        project_id="",
        local_path=tmp_path / "mem.test.json",
    )
    saved = store.save_memory(
        user_id="household_1",
        vehicle_id="veh_family_suv",
        category="general",
        summary=(
            "Owner VIN 1HGCM82633A004352 phone 555-019-4821 email driver@example.com "
            "prefers morning slots."
        ),
    )
    assert "[REDACTED_VIN]" in saved.summary
    assert "[REDACTED_PHONE]" in saved.summary
    assert "[REDACTED_EMAIL]" in saved.summary
    assert "1HGCM82633A004352" not in saved.summary

    loaded = store.list_memories(user_id="household_1", vehicle_id="veh_family_suv")
    assert len(loaded) == 1
    assert loaded[0].memory_id == saved.memory_id


def test_adk_events_compaction_config_factory() -> None:
    cfg = build_compaction_config()
    assert cfg.compaction_interval >= 1
    assert cfg.overlap_size >= 0


@pytest.mark.asyncio
async def test_async_memory_consolidation_non_blocking(tmp_path: Path) -> None:
    store = PersistentVehicleMemoryStore(
        project_id="",
        local_path=tmp_path / "async_mem.test.json",
    )
    consolidator = AsyncMemoryConsolidator(store=store)

    task = consolidator.schedule_background_consolidation(
        user_id="household_async",
        turn_text=(
            "My veh_family_suv is at 48,500 miles, my budget is $350, "
            "and I prefer shop_oakwood_auto. Call me at 555-019-4821."
        ),
    )
    assert task is not None
    await consolidator.flush()

    memories = store.list_memories(user_id="household_async", vehicle_id="veh_family_suv")
    categories = {m.category for m in memories}
    assert categories == {"odometer", "budget", "preferred_shop"}
    for mem in memories:
        assert "555-019-4821" not in mem.summary
