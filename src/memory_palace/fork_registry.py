"""Codex fork cutoffs: drop the parent's superseded branch at extraction.

Codex edits/resends start a new rollout whose ``session_meta`` carries
``forked_from_id`` and ``forked_from_ordinal_exclusive``.  The parent rollout
keeps the old branch after that ordinal.  The child capture is the only place
that knows the split point, so the palace stores one small idempotent JSON
file per parent under ``<project>/.memory-palace/forks/``.  Extraction of the
parent then drops records whose ``ordinal`` is at or after the earliest fork
point; child captures are filtered only by forks of their own id.

The registry is auxiliary metadata.  A missing or corrupt file means "no
cutoff", never a blocked capture or extraction.
"""

from __future__ import annotations

import json
import os
import tempfile
from os import PathLike
from typing import Any

from .rollout_io import open_rollout_text

__all__ = [
    "fork_directory",
    "fork_edge_from_capture",
    "record_fork_from_capture",
    "load_fork_edge",
    "load_fork_cutoff",
    "cutoff_for_capture",
]

_FORK_DIRECTORY = "forks"
_JSON_SUFFIX = ".json"


def fork_directory(state_directory: str | PathLike[str]) -> str:
    """Return the project-local fork registry directory."""
    return os.path.join(os.fspath(state_directory), _FORK_DIRECTORY)


def _read_first_record(path: str | PathLike[str]) -> dict[str, Any] | None:
    """Read the first non-empty rollout record, requiring session_meta."""
    try:
        with open_rollout_text(path) as source:
            for line in source:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    return None
                return record if isinstance(record, dict) else None
    except (OSError, UnicodeDecodeError):
        return None
    return None


def _read_session_meta(path: str | PathLike[str]) -> dict[str, Any] | None:
    """Read the first non-empty rollout record and return its session_meta payload."""
    record = _read_first_record(path)
    if record is None or record.get("type") != "session_meta":
        return None
    payload = record.get("payload")
    return payload if isinstance(payload, dict) else None


def fork_edge_from_capture(
    capture_path: str | PathLike[str],
) -> dict[str, Any] | None:
    """Return the fork edge carried by a child capture, or None.

    Only modern rollouts carry ``forked_from_ordinal_exclusive``.  An edge
    without a usable ordinal cannot locate the parent's split and is ignored.
    ``forked_at`` is the child record's creation timestamp; extraction uses it
    to tell an abandoned parent tail from a live parallel thread.
    """
    record = _read_first_record(capture_path)
    if record is None or record.get("type") != "session_meta":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return None
    parent_id = payload.get("forked_from_id")
    child_id = payload.get("id")
    ordinal = payload.get("forked_from_ordinal_exclusive")
    if (
        not isinstance(parent_id, str)
        or not parent_id
        or not isinstance(child_id, str)
        or not child_id
        or not isinstance(ordinal, int)
        or isinstance(ordinal, bool)
    ):
        return None
    forked_at = record.get("timestamp")
    return {
        "parent_session_id": parent_id,
        "child_session_id": child_id,
        "fork_ordinal": ordinal,
        "forked_at": forked_at if isinstance(forked_at, str) and forked_at else None,
    }


def _write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    parent = os.path.dirname(path)
    fd, tmp_path = tempfile.mkstemp(prefix="fork_registry_tmp_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def record_fork_from_capture(
    state_directory: str | PathLike[str],
    capture_path: str | PathLike[str],
) -> dict[str, Any] | None:
    """Merge one child capture's fork edge into the parent's registry.

    Idempotent per ``(parent, child)`` and safe to call on every capture
    event.  A corrupt existing registry is rebuilt from the current edge;
    the caller can run the backfill to restore older edges.
    """
    edge = fork_edge_from_capture(capture_path)
    if edge is None:
        return None

    directory = fork_directory(state_directory)
    os.makedirs(directory, exist_ok=True)
    registry_path = os.path.join(directory, edge["parent_session_id"] + _JSON_SUFFIX)

    children: list[dict[str, Any]] = []
    try:
        with open(registry_path, "r", encoding="utf-8") as handle:
            existing = json.load(handle)
        if isinstance(existing, dict) and isinstance(existing.get("children"), list):
            children = existing["children"]
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError):
        children = []

    merged: dict[str, dict[str, Any]] = {}
    for child in children:
        if not isinstance(child, dict):
            continue
        child_id = child.get("child_session_id")
        ordinal = child.get("fork_ordinal")
        if (
            isinstance(child_id, str)
            and child_id
            and isinstance(ordinal, int)
            and not isinstance(ordinal, bool)
        ):
            forked_at = child.get("forked_at")
            merged[child_id] = {
                "child_session_id": child_id,
                "fork_ordinal": ordinal,
                "forked_at": forked_at if isinstance(forked_at, str) else None,
            }
    merged[edge["child_session_id"]] = {
        "child_session_id": edge["child_session_id"],
        "fork_ordinal": edge["fork_ordinal"],
        "forked_at": edge["forked_at"],
    }

    payload = {
        "parent_session_id": edge["parent_session_id"],
        "children": sorted(
            merged.values(),
            key=lambda child: (child["fork_ordinal"], child["child_session_id"]),
        ),
    }
    _write_json_atomic(registry_path, payload)
    return edge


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


def load_fork_cutoff(
    state_directory: str | PathLike[str],
    session_id: str,
) -> int | None:
    """Return the latest fork ordinal recorded for this session, if any."""
    edge = load_fork_edge(state_directory, session_id)
    return edge["fork_ordinal"] if edge else None


def cutoff_for_capture(capture_path: str | PathLike[str]) -> int | None:
    """Resolve a capture's own fork cutoff from the standard captures layout.

    Only ``<state>/captures/<file>`` is considered; arbitrary test paths and
    legacy captures simply return None.
    """
    payload = _read_session_meta(capture_path)
    if payload is None:
        return None
    session_id = payload.get("id")
    if not isinstance(session_id, str) or not session_id:
        return None
    parent_dir = os.path.dirname(os.path.abspath(os.fspath(capture_path)))
    if os.path.basename(parent_dir) != "captures":
        return None
    return load_fork_cutoff(os.path.dirname(parent_dir), session_id)
