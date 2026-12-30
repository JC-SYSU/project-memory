"""Codex fork registry (read side): drop the parent's superseded branch.

Codex edits/resends start a new rollout whose ``session_meta`` carries
``forked_from_id`` and ``forked_from_ordinal_exclusive``.  The parent rollout
keeps the old branch after that ordinal; a small JSON file per parent under
``<project>/.memory-palace/forks/`` records the earliest fork point, and the
session reader drops parent records whose ``ordinal`` is at or after it.

The registry is auxiliary metadata.  A missing or corrupt file means "no
fork", never a blocked read.
"""

from __future__ import annotations

import json
import os
from os import PathLike
from typing import Any

__all__ = [
    "fork_directory",
    "load_fork_edge",
]

_FORK_DIRECTORY = "forks"
_JSON_SUFFIX = ".json"


def fork_directory(state_directory: str | PathLike[str]) -> str:
    """Return the project-local fork registry directory."""
    return os.path.join(os.fspath(state_directory), _FORK_DIRECTORY)


def load_fork_edge(
    state_directory: str | PathLike[str],
    session_id: str,
) -> dict[str, Any] | None:
    """Return the latest direct fork of this session, if any.

    The latest fork point is the split that separates the session's currently
    visible tail from the branch its newest child inherited.  Records before it
    are shared history; records at or after it are the tail under test.
    """
    if not isinstance(session_id, str) or not session_id:
        return None
    registry_path = os.path.join(
        fork_directory(state_directory), session_id + _JSON_SUFFIX
    )
    try:
        with open(registry_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    children = data.get("children") if isinstance(data, dict) else None
    if not isinstance(children, list):
        return None
    edges = [
        child
        for child in children
        if isinstance(child, dict)
        and isinstance(child.get("fork_ordinal"), int)
        and not isinstance(child.get("fork_ordinal"), bool)
    ]
    if not edges:
        return None
    latest = max(
        edges,
        key=lambda child: (
            child["fork_ordinal"],
            child.get("forked_at") or "",
            child.get("child_session_id") or "",
        ),
    )
    forked_at = latest.get("forked_at")
    return {
        "fork_ordinal": latest["fork_ordinal"],
        "forked_at": forked_at if isinstance(forked_at, str) else None,
        "child_session_id": latest.get("child_session_id"),
    }
