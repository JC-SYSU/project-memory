"""Fail-closed macOS user authorization for sensitive one-shot operations."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import anyio

from .diag_log import log_event, short_error

AUTH_SECONDS = 15


async def authorize(reason: str) -> bool:
    """Ask the logged-in macOS user; never accept an agent-supplied approval."""
    started = time.perf_counter()
    if sys.platform != "darwin" or not isinstance(reason, str) or not reason.strip():
        log_event("macos_auth", "authorize", approved=False, result="invalid_request",
                  platform=sys.platform)
        return False
    helper = Path(__file__).resolve().with_name("UpstreamApproval.swift")
    if not helper.is_file():
        log_event("macos_auth", "authorize", approved=False, result="helper_missing",
                  helper_present=False)
    try:
        with anyio.fail_after(AUTH_SECONDS):
            result = await anyio.run_process(
                ["/usr/bin/swift", str(helper)],
                input=reason.encode("utf-8"),
                check=False,
                cwd="/",
                env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"},
            )
    except TimeoutError as exc:
        log_event("macos_auth", "authorize", approved=False, result="timeout",
                  helper_present=helper.is_file(), error_type=type(exc).__name__,
                  error=short_error(exc),
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        return False
    except (OSError, UnicodeError, anyio.BrokenResourceError) as exc:
        log_event("macos_auth", "authorize", approved=False, result="helper_failed",
                  helper_present=helper.is_file(), error_type=type(exc).__name__,
                  error=short_error(exc),
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        return False
    approved = result.returncode == 0 and result.stdout == b"approved\n"
    log_event("macos_auth", "authorize", approved=approved,
              result="approved" if approved else "denied",
              returncode=result.returncode, helper_present=helper.is_file(),
              duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return approved
