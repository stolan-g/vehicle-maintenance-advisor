"""Package entrypoint that loads agent, app, and root_agent on demand for ADK."""

from __future__ import annotations

import importlib
from typing import Any

__all__ = ["agent", "app", "root_agent"]


def __getattr__(name: str) -> Any:
    """Load agent.py only when ADK asks for agent, app, or root_agent."""
    if name in {"agent", "app", "root_agent"}:
        agent_module = importlib.import_module("vehicle_advisor.agent")
        if name == "agent":
            return agent_module
        return getattr(agent_module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
