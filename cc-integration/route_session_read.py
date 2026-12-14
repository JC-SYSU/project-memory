"""Portable Claude Code session routing. No shell, jq, or transcript reads."""

import json
import os
import re
import sys


def decision(event):
    cwd = (event.get("cwd") or "").replace("\\", "/")
    for item in os.environ.get("MEMORY_PALACE_DEV_DIRS", "").split(os.pathsep):
        root = item.replace("\\", "/").rstrip("/")
        if root and (cwd == root or cwd.startswith(root + "/")):
            return
    payload = event.get("tool_input") or {}
    text = (
        "\n".join(
            payload[k]
            for k in ("command", "file_path", "path", "pattern", "glob")
            if isinstance(payload.get(k), str)
        )
        .replace("\\", "/")
        .lower()
    )
    search = event.get("tool_name") in ("Grep", "Glob") and re.search(
        r"\.claude/projects(?:/[^/]+)?/?$",
        (payload.get("path") or "").replace("\\", "/"),
    )
    if (
        search
        or re.search(r"\.codex/(archived_)?sessions\b", text)
        or (
            ".claude/projects" in text
            and re.search(
                r"jsonl|/subagents|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", text
            )
        )
    ):
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "请用 memory_read_session 按会话 ID 导出干净对话，再用 memory_read_session_page 连续读完。跨项目或超长会话先询问用户，接续用 continue-session。",
            }
        }


if __name__ == "__main__":
    try:
        result = decision(json.load(sys.stdin.buffer))
        if result:
            print(json.dumps(result))
    except (AttributeError, TypeError, ValueError):
        pass
