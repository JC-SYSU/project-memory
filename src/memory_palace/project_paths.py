"""Project-local paths and Codex session metadata for PPR-01."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from os import PathLike

from .rollout_io import RolloutDecoderUnavailable, open_rollout_text

__all__ = [
    "ProjectPathError",
    "ProjectPaths",
    "SessionMetadata",
    "project_paths_for_cwd",
    "read_session_metadata",
]

_STATE_DIRECTORY = ".memory-palace"
_DATABASE_NAME = "memory-palace.sqlite3"
_CAPTURES_DIRECTORY = "captures"


class ProjectPathError(RuntimeError):
    """A cwd, session JSONL, or project-local state violates the PPR contract."""


@dataclass(frozen=True, slots=True)
class ProjectPaths:
    """The unmodified cwd identity and its fixed project-local locations."""

    project_path: str
    project_id: str
    state_directory: str
    database_path: str
    captures_directory: str


@dataclass(frozen=True, slots=True)
class SessionMetadata:
    """The two authoritative fields carried by a Codex session_meta record."""

    session_id: str
    cwd: str


def _require_absolute_cwd(cwd: object) -> str:
    if not isinstance(cwd, str) or not cwd or not os.path.isabs(cwd):
        raise ProjectPathError("invalid_cwd")
    return cwd


def project_paths_for_cwd(cwd: object) -> ProjectPaths:
    """Calculate local paths without normalizing or otherwise rewriting cwd."""
    project_path = _require_absolute_cwd(cwd)
    state_directory = os.path.join(project_path, _STATE_DIRECTORY)
    return ProjectPaths(
        project_path=project_path,
        project_id=project_path,
        state_directory=state_directory,
        database_path=os.path.join(state_directory, _DATABASE_NAME),
        captures_directory=os.path.join(state_directory, _CAPTURES_DIRECTORY),
    )


def read_session_metadata(session_jsonl_path: str | PathLike[str]) -> SessionMetadata:
    """Read session_id and cwd from a structured session_meta JSONL record.

    Accepts plain ``.jsonl`` and Codex-compressed ``.jsonl.zst`` rollouts.
    """
    try:
        with open_rollout_text(session_jsonl_path) as source:
            for line in source:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ProjectPathError("invalid_session_jsonl") from exc
                if not isinstance(record, dict) or record.get("type") != "session_meta":
                    continue
                payload = record.get("payload")
                if not isinstance(payload, dict):
                    raise ProjectPathError("invalid_session_meta")
                session_id = payload.get("id")
                if not isinstance(session_id, str) or not session_id:
                    raise ProjectPathError("invalid_session_id")
                return SessionMetadata(
                    session_id=session_id,
                    cwd=_require_absolute_cwd(payload.get("cwd")),
                )
    except (OSError, UnicodeDecodeError, RolloutDecoderUnavailable) as exc:
        # OSError covers RolloutDecodeError (corrupt/truncated .jsonl.zst).
        raise ProjectPathError("session_unavailable") from exc
    raise ProjectPathError("session_meta_not_found")
