"""Deterministic adapter for the frozen Codex Capture JSONL contract."""

from __future__ import annotations

import json
import os
from os import PathLike
from typing import Any

from .contracts import NormalizedMessage
from .fork_registry import load_fork_edge
from .rollout_io import open_rollout_text


class NormalizationError(ValueError):
    """A JSONL parsing error with its contract-level kind and source line."""

    def __init__(self, kind: str, source_line: int) -> None:
        self.kind = kind
        self.source_line = source_line
        super().__init__(f"{kind} at source line {source_line}")


def _resolve_fork_edge(
    path: str | PathLike[str], parsed: list[tuple[int, Any]]
) -> dict[str, Any] | None:
    """Read the parent's latest fork edge from the standard captures layout.

    Only ``<state>/captures/<file>`` participates; arbitrary test paths and
    legacy captures return None.  The session id comes from the capture's own
    ``session_meta`` so one normalizer works for parent and child captures.
    """
    parent_dir = os.path.dirname(os.path.abspath(os.fspath(path)))
    if os.path.basename(parent_dir) != "captures":
        return None
    session_id: str | None = None
    for _, record in parsed:
        if isinstance(record, dict) and record.get("type") == "session_meta":
            payload = record.get("payload")
            if isinstance(payload, dict):
                value = payload.get("id")
                if isinstance(value, str) and value:
                    session_id = value
            break
    if session_id is None:
        return None
    return load_fork_edge(os.path.dirname(parent_dir), session_id)


def _parent_has_new_turn(
    parsed: list[tuple[int, Any]], fork_ordinal: int, forked_at: str
) -> bool:
    """True when the parent started a new turn after the fork was created.

    A fork in Codex can be an edit (the parent stops) or a parallel branch (the
    user keeps working in the parent).  A ``task_started`` after the child's
    creation timestamp is the file-local signal for the live case; the parent
    tail is then legitimate work, not an abandoned branch.
    """
    for _, record in parsed:
        if not isinstance(record, dict) or record.get("type") != "event_msg":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "task_started":
            continue
        ordinal = record.get("ordinal")
        if not (
            isinstance(ordinal, int)
            and not isinstance(ordinal, bool)
            and ordinal >= fork_ordinal
        ):
            continue
        timestamp = record.get("timestamp")
        if isinstance(timestamp, str) and timestamp > forked_at:
            return True
    return False


def normalize_capture(
    path: str | PathLike[str],
    start_line: int = 1,
    *,
    start_ordinal: int | None = None,
    fork_cutoff: int | None = None,
    fork_edge: dict[str, Any] | None = None,
) -> tuple[NormalizedMessage, ...]:
    """Normalize one UTF-8 Codex Capture JSONL file.

    Only the two frozen visible carriers are retained.  A malformed JSON line
    raises ``NormalizationError`` before any result is returned.

    ``start_ordinal`` skips records whose Codex thread-global ``ordinal`` is at
    or below the already-consumed boundary.  ``start_line`` remains the line
    cursor for Claude Code, ChatGPT, and legacy Codex captures.

    ``fork_cutoff`` explicitly drops visible records whose ``ordinal`` is at or
    after that fork point.  When omitted, ``fork_edge`` or the project-local
    fork registry supplies the latest edge; the cutoff then applies only when
    the parent started no new turn after the fork was created.  Child captures
    use their own id, so a parent's cutoff never leaks into a child branch.
    """

    if start_line < 1:
        raise ValueError("start_line must be at least 1")

    with open_rollout_text(path) as capture:
        text = capture.read()
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    last_nonempty_line = next(
        (line_number for line_number in range(len(lines), 0, -1) if lines[line_number - 1].strip()),
        0,
    )

    parsed: list[tuple[int, Any]] = []
    for source_line, raw_line in enumerate(lines, start=1):
        if not raw_line.strip():
            continue

        try:
            record = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            kind = "incomplete_tail" if source_line == last_nonempty_line else "malformed_line"
            error = NormalizationError(kind, source_line)
            error.__cause__ = exc
            raise error from exc
        parsed.append((source_line, record))

    # Codex 0.148 起不再写 event_msg/user_message，用户正文改由
    # item_completed/UserMessage 承载。两种载体在同一文件里从未同时出现
    # （2026-11-05 全机 425 个 Codex Capture 实测）；仍按整文件只选一种，
    # 保证同一句话不会因格式过渡被重复收录。
    use_item_user = not any(
        isinstance(record, dict) and _is_legacy_user_message(record)
        for _, record in parsed
    )

    if fork_cutoff is None:
        edge = fork_edge if fork_edge is not None else _resolve_fork_edge(path, parsed)
        if edge is not None:
            cutoff = edge["fork_ordinal"]
            forked_at = edge.get("forked_at")
            if forked_at and _parent_has_new_turn(parsed, cutoff, forked_at):
                cutoff = None
            fork_cutoff = cutoff

    normalized: list[NormalizedMessage] = []
    for source_line, record in parsed:
        if source_line < start_line or not isinstance(record, dict):
            continue
        if start_ordinal is not None:
            ordinal = _record_ordinal(record)
            if ordinal is not None and ordinal <= start_ordinal:
                continue

        message = _normalize_record(
            record,
            source_line,
            use_item_user=use_item_user,
            fork_cutoff=fork_cutoff,
        )
        if message is not None:
            normalized.append(message)

    return tuple(normalized)


def _is_legacy_user_message(record: dict[str, Any]) -> bool:
    payload = record.get("payload")
    return (
        record.get("type") == "event_msg"
        and isinstance(payload, dict)
        and payload.get("type") == "user_message"
    )


def _user_body(message: str) -> str | None:
    """Shared exclusions for user text, whichever carrier it came from."""

    if not message:
        return None
    if message.lstrip().startswith("<codex_internal_context"):
        return None
    if message.startswith(
        "The following is the Codex agent history whose request action you are assessing."
    ):
        return None
    return message


def _item_user_text(item: dict[str, Any]) -> str:
    """Join visible text blocks of a UserMessage item.

    Images and skill blocks are multimedia/injection carriers (§3.4) and are
    skipped.  ``<in-app-browser-context`` is auto-generated UI state that the
    legacy carrier never contained, so it is dropped to keep both carriers
    equivalent.
    """

    content = item.get("content")
    if not isinstance(content, list):
        return ""
    texts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
        and block["text"].strip()
        and not block["text"].lstrip().startswith("<in-app-browser-context")
    ]
    return "\n".join(texts)


def _record_ordinal(record: dict[str, Any]) -> int | None:
    ordinal = record.get("ordinal")
    return ordinal if isinstance(ordinal, int) and not isinstance(ordinal, bool) else None


def _normalize_record(
    record: dict[str, Any],
    source_line: int,
    *,
    use_item_user: bool = False,
    fork_cutoff: int | None = None,
) -> NormalizedMessage | None:
    """Apply the frozen carrier whitelist to one already-parsed record."""

    timestamp = record.get("timestamp")
    payload = record.get("payload")
    if not isinstance(timestamp, str) or not isinstance(payload, dict):
        return None

    # Claude Code captures mark messages on a superseded /rewind branch with
    # an explicit ``active: false``.  They keep their line position for cursor
    # stability but never enter a Window.
    if record.get("active") is False:
        return None

    ordinal = _record_ordinal(record)
    if fork_cutoff is not None and ordinal is not None and ordinal >= fork_cutoff:
        return None

    if record.get("type") == "event_msg" and payload.get("type") == "user_message":
        message = payload.get("message")
        if not isinstance(message, str):
            return None
        body = _user_body(message)
        if body is None:
            return None
        return NormalizedMessage(source_line, timestamp, "user", body, ordinal)

    if (
        use_item_user
        and record.get("type") == "event_msg"
        and payload.get("type") == "item_completed"
    ):
        item = payload.get("item")
        if not isinstance(item, dict) or item.get("type") != "UserMessage":
            return None
        body = _user_body(_item_user_text(item))
        if body is None:
            return None
        return NormalizedMessage(source_line, timestamp, "user", body, ordinal)

    if (
        record.get("type") == "response_item"
        and payload.get("type") == "message"
        and payload.get("role") == "assistant"
    ):
        content = payload.get("content")
        if not isinstance(content, list):
            return None
        output_text = [
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "output_text"
            and isinstance(block.get("text"), str)
            and block["text"]
        ]
        if not output_text:
            return None
        return NormalizedMessage(
            source_line, timestamp, "assistant", "\n".join(output_text), ordinal
        )

    return None
