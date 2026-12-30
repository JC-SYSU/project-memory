"""Shared visible-message contract."""

from __future__ import annotations

from dataclasses import dataclass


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
