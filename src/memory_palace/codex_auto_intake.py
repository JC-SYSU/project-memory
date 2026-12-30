"""Codex rollout admission filter shared by session indexing and recall.

Subagent/exec rollouts are excluded from automatic indexing based on explicit
rollout metadata only.
"""

import json

from .rollout_io import open_rollout_binary


def excluded_from_auto_intake(transcript_path: str) -> bool:
    """Exclude only explicit rollout metadata, never infer origin from dialogue."""
    with open_rollout_binary(transcript_path) as rollout:
        for line in rollout:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                return False
            if not isinstance(record, dict):
                return False
            kind = record.get("type")
            if kind == "session_meta":
                meta = record.get("payload")
                if not isinstance(meta, dict):
                    return False
                source = meta.get("source")
                return (
                    meta.get("thread_source") == "subagent"
                    or source in ("exec", "subagent")
                    or (isinstance(source, dict) and "subagent" in source)
                )
            # Headerless legacy rollouts stay eligible without scanning their dialogue.
            if kind in ("event_msg", "response_item", "turn_context"):
                break
    return False
