"""Context bloat management via ADK EventsCompactionConfig and sliding windows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from google.adk.apps.app import EventsCompactionConfig

from vehicle_advisor.config import AppSettings, get_settings


def build_compaction_config(
    settings: AppSettings | None = None,
) -> EventsCompactionConfig:
    """Creates the ADK App-level EventsCompactionConfig for sliding-window compaction.

    Every ``compaction_interval`` new user invocations, ADK summarizes older
    turns while preserving ``overlap_size`` trailing invocations to maintain
    seamless cross-turn context without bloating prompt tokens.
    """
    cfg = settings or get_settings()
    return EventsCompactionConfig(
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
    )


@dataclass
class CompactionResult:
    """Result returned by SlidingWindowHistoryCompactor for offline diagnostics."""

    compacted: bool
    summary_text: str
    retained_turns: list[dict[str, str]]
    dropped_turn_count: int
    estimated_tokens_after: int


class SlidingWindowHistoryCompactor:
    """Deterministic sliding-window and token-budget compactor for turn logs.

    Used by background memory consolidation and unit tests to verify bounded
    context growth even when running completely offline without LLM calls.
    """

    def __init__(
        self,
        *,
        max_retained_turns: int = 4,
        overlap_turns: int = 1,
        max_token_budget: int = 1200,
    ) -> None:
        if max_retained_turns < 1:
            raise ValueError("max_retained_turns must be >= 1")
        if overlap_turns < 0 or overlap_turns >= max_retained_turns:
            raise ValueError("overlap_turns must satisfy 0 <= overlap_turns < max_retained_turns")
        self.max_retained_turns = max_retained_turns
        self.overlap_turns = overlap_turns
        self.max_token_budget = max_token_budget

    @staticmethod
    def estimate_tokens(turns: list[dict[str, str]]) -> int:
        """Rough token estimate (~4 chars per token) for fast budget enforcement."""
        total_chars = sum(
            len(t.get("role", "")) + len(t.get("text", "")) for t in turns
        )
        return max(1, total_chars // 4) if turns else 0

    def compact(self, turns: list[dict[str, str]]) -> CompactionResult:
        """Compacts older turns into a concise digest once turn or token caps trigger."""
        current_tokens = self.estimate_tokens(turns)
        if len(turns) <= self.max_retained_turns and current_tokens <= self.max_token_budget:
            return CompactionResult(
                compacted=False,
                summary_text="",
                retained_turns=list(turns),
                dropped_turn_count=0,
                estimated_tokens_after=current_tokens,
            )

        keep_count = max(1, self.max_retained_turns - self.overlap_turns)
        older = turns[:-keep_count]
        recent = turns[-keep_count:]

        digest_lines = []
        for idx, turn in enumerate(older, start=1):
            snippet = turn.get("text", "").strip().replace("\n", " ")[:120]
            digest_lines.append(f"Turn {idx} ({turn.get('role', 'user')}): {snippet}")

        summary_text = "Compacted earlier history: " + " | ".join(digest_lines)
        compacted_turns: list[dict[str, str]] = [
            {"role": "system_summary", "text": summary_text},
            *recent,
        ]
        return CompactionResult(
            compacted=True,
            summary_text=summary_text,
            retained_turns=compacted_turns,
            dropped_turn_count=len(older),
            estimated_tokens_after=self.estimate_tokens(compacted_turns),
        )
