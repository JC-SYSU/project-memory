"""Global Codex UserPromptSubmit reminder for on-demand Memory Recall."""

from __future__ import annotations

import json
import sys

from memory_palace.diag_log import log_event, short_error
from memory_palace.recall_common import REMINDER


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError) as exc:
        log_event("codex_hook_runner", "hook_failed", error_type=type(exc).__name__,
                  error_code=getattr(exc, "msg", None) or "read_error",
                  error=short_error(exc))
        return 0

    if not isinstance(payload, dict):
        log_event("codex_hook_runner", "hook_skipped", reason_code="payload_not_object")
        return 0
    if payload.get("hook_event_name") != "UserPromptSubmit":
        log_event("codex_hook_runner", "hook_skipped", reason_code="other_event",
                  event_name=payload.get("hook_event_name"))
        return 0

    response = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": REMINDER,
        }
    }
    try:
        json.dump(response, sys.stdout, ensure_ascii=False, separators=(",", ":"))
        sys.stdout.write("\n")
    except (OSError, ValueError) as exc:
        log_event("codex_hook_runner", "hook_failed", error_type=type(exc).__name__,
                  error_code="write_error", error=short_error(exc))
        return 0
    log_event("codex_hook_runner", "hook_ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
