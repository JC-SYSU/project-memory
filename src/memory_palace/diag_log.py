"""Lightweight JSONL diagnostic logger for runtime risk points.

Writes one JSON object per line to ``<dir>/<component>.jsonl``.  ``<dir>`` is
``MEMORY_PALACE_DIAG_DIR`` (default ``/tmp/memory-palace-logs``), created with
mode 0700; files are created with mode 0600 and appended atomically per write.

Logging must never disturb the caller: every error is swallowed, and fields
that could carry message text, prompts, raw queries, titles or credentials are
dropped defensively.  Callers should still pass only metadata (IDs, counts,
status/error codes, durations, paths, byte sizes).  Standard library only.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

DIAG_DIR_ENV = "MEMORY_PALACE_DIAG_DIR"
DEFAULT_DIAG_DIR = "/tmp/memory-palace-logs"
MAX_STRING_CHARS = 300
MAX_ERROR_CHARS = 200

_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_RESERVED_FIELDS = frozenset({"ts", "pid", "event"})
_FORBIDDEN_FIELDS = frozenset({
    "body", "text", "content", "contents", "prompt", "query", "query_groups",
    "message", "messages", "summary", "preview", "title",
    "key", "api_key", "token", "access_token", "auth", "authorization",
    "password", "secret", "cookie",
})


def diag_directory() -> str:
    override = os.environ.get(DIAG_DIR_ENV, "").strip()
    return override or DEFAULT_DIAG_DIR


def short_error(exc: BaseException, limit: int = MAX_ERROR_CHARS) -> str:
    try:
        text = f"{type(exc).__name__}: {exc}"
    except Exception:
        text = "Exception"
    return text[:limit]


def _clean_value(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, BaseException):
        return short_error(value)
    if isinstance(value, str):
        return value[:MAX_STRING_CHARS]
    if isinstance(value, (list, tuple)):
        return [_clean_value(item) for item in value[:50]]
    if isinstance(value, dict):
        return {str(key)[:64]: _clean_value(item)
                for key, item in list(value.items())[:50]}
    try:
        return str(value)[:MAX_STRING_CHARS]
    except Exception:
        return "<unprintable>"


def _json_default(value):
    if isinstance(value, BaseException):
        return short_error(value)
    try:
        return str(value)[:MAX_STRING_CHARS]
    except Exception:
        return "<unprintable>"


def log_event(component: str, event: str, **fields) -> None:
    """Append one structured event line; never raises."""
    try:
        if not isinstance(component, str) or not _COMPONENT_RE.fullmatch(component):
            return
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "pid": os.getpid(),
            "event": str(event)[:120],
        }
        for key, value in fields.items():
            if not isinstance(key, str):
                continue
            lowered = key.lower()
            if lowered in _RESERVED_FIELDS or lowered in _FORBIDDEN_FIELDS:
                continue
            record[key] = _clean_value(value)
        line = json.dumps(record, ensure_ascii=False, default=_json_default) + "\n"
        directory = diag_directory()
        os.makedirs(directory, mode=0o700, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        path = os.path.join(directory, f"{component}.jsonl")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            os.write(fd, line.encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except Exception:
        return
