"""Shared data contracts for the deterministic preparation pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class NormalizedMessage:
    """One retained visible message and its original source anchors."""

    source_line: int
    timestamp: str
    role: str
    body: str
    #: Codex thread-global record ordinal, when the source provides one.
    #: Claude Code and ChatGPT captures leave this None and use line cursors.
    ordinal: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the normalized representation, including the optional ordinal."""
        return {
            "source_line": self.source_line,
            "timestamp": self.timestamp,
            "role": self.role,
            "body": self.body,
            "ordinal": self.ordinal,
        }


@dataclass(frozen=True, slots=True)
class Window:
    """A segment of messages within the soft target character limit."""

    messages: tuple[NormalizedMessage, ...]
    consumed_through_line: int
    body_chars: int
    #: Highest ordinal included in this Window; None when the source has none.
    consumed_through_ordinal: int | None = None
    #: ``ordinal`` for Codex threads with global ordinals, ``line`` otherwise.
    cursor_mode: str = "line"
