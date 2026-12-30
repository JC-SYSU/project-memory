"""Per-connection authorization gate for reading a session from another project."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from .diag_log import log_event
from .macos_user_authorization import authorize

PENDING_SECONDS = 300


@dataclass(frozen=True, slots=True)
class PendingAccess:
    project: str
    session_id: str
    expires_at: float


class CrossProjectAccess:
    """Require discovery, exact target matching, and local-user approval.

    The pending request is intentionally in-memory and tied to one MCP server
    connection. It is not a reusable project permission and is never persisted.
    """

    def __init__(self) -> None:
        self._pending: PendingAccess | None = None
        self._busy = asyncio.Lock()

    def offer(self, project: str, session_id: str) -> None:
        self._pending = PendingAccess(project, session_id, time.monotonic() + PENDING_SECONDS)
        log_event("cross_project", "offer", project=project, session_id=session_id,
                  expires_in_seconds=PENDING_SECONDS)

    async def authorize(self, project: str, session_id: str) -> str | None:
        started = time.perf_counter()
        if self._busy.locked():
            log_event("cross_project", "authorize", project=project, session_id=session_id,
                      result="cross_project_authorization_busy",
                      duration_ms=round((time.perf_counter() - started) * 1000, 1))
            return "cross_project_authorization_busy"
        async with self._busy:
            pending, self._pending = self._pending, None
            if pending is None:
                reason_code = "no_offer"
            elif time.monotonic() >= pending.expires_at:
                reason_code = "offer_expired"
            elif pending.project != project or pending.session_id != session_id:
                reason_code = "target_mismatch"
            else:
                reason_code = None
            if reason_code is not None:
                log_event("cross_project", "authorize", project=project, session_id=session_id,
                          result="cross_project_confirmation_required",
                          reason_code=reason_code,
                          duration_ms=round((time.perf_counter() - started) * 1000, 1))
                return "cross_project_confirmation_required"
            reason = (
                "记忆宫殿：允许本次读取另一个项目中的指定历史会话？\n"
                f"项目：{project}\n会话：{session_id}\n"
                "只读取该会话的干净可见对话，不授权其他项目、会话或操作。"
            )
            approved = await authorize(reason)
            if not approved:
                log_event("cross_project", "authorize", project=project, session_id=session_id,
                          result="cross_project_authorization_denied",
                          duration_ms=round((time.perf_counter() - started) * 1000, 1))
                return "cross_project_authorization_denied"
            log_event("cross_project", "authorize", project=project, session_id=session_id,
                      result="approved",
                      duration_ms=round((time.perf_counter() - started) * 1000, 1))
            return None
