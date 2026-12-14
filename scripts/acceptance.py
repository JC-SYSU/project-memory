"""Inspect only dated receipts, never the body of a user's snapshot."""

import json
from pathlib import Path
from datetime import datetime


def receipt(home, client, since):
    data = home / ".memory-palace-runtime/data"
    if client == "codex":
        log = data / "codex-snapshots/hook-log.jsonl"
        if not log.is_file():
            return False
        with log.open(encoding="utf-8") as stream:
            last = next(
                (line for line in reversed(stream.readlines()) if line.strip()), None
            )
        if not last:
            return False
        row = json.loads(last)
        path = Path(row.get("path", ""))
        return (
            row.get("status") == "injected"
            and datetime.fromisoformat(row["ts"]).timestamp() >= since
            and path.is_file()
            and path.resolve().is_relative_to(log.parent.resolve())
            and row.get("rows", 0) > 0
            and 0 < row["chars"] <= row["budget"]
        )
    for log in (data / "claude-snapshots").glob("*/last-compaction.json"):
        if log.stat().st_mtime < since:
            continue
        row = json.loads(log.read_text(encoding="utf-8"))
        if (
            row.get("trigger") in ("manual", "auto")
            and row.get("messages", 0) > 0
            and row.get("paths")
        ):
            path = Path(row["paths"][0])
            if path.is_file() and path.resolve().parent == log.resolve().parent:
                return True
    return False
