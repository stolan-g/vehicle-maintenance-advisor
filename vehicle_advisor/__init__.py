"""ADK package entrypoint lazily exporting ``app`` and ``root_agent``."""

from __future__ import annotations

from typing import Any

__all__ = ["app", "root_agent"]


def __getattr__(name: str) -> Any:
    """Lazily resolves ``app`` and ``root_agent`` for ADK discovery without eager import overhead."""
    if name in {"app", "root_agent"}:
        from vehicle_advisor import agent as agent_module

        return getattr(agent_module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
