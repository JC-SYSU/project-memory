"""Bounded, ordered reads of an already authorized, clean session export."""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from .session_browser import SessionBrowserError
from .session_export import SessionExport

PAGE_CHARS = 4096
PAGE_JSON_BYTES = 6144
MAX_EXPORTS = 8
MAX_CACHED_CHARS = 8_000_000
IDLE_SECONDS = 1800


@dataclass
class _Document:
    export: SessionExport = field(repr=False)
    last_used: float
    # The full document and each selected chunk have independent cursors.
    delivered: dict[int | None, int] = field(default_factory=dict)


class SessionPages:
    """One registry per MCP server. No paths or source lookups on a page request."""

    def __init__(self):
        self._docs: OrderedDict[str, _Document] = OrderedDict()
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        while self._docs:
            oldest = next(iter(self._docs.values()))
            if now - oldest.last_used < IDLE_SECONDS:
                break
            self._docs.popitem(last=False)

    def register(self, export: SessionExport) -> str:
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            size = len(export.markdown) + sum(
                len(doc.export.markdown) for doc in self._docs.values()
            )
            # A single oversized export may be read, with no other entries retained.
            while self._docs and (
                len(self._docs) >= MAX_EXPORTS or size > MAX_CACHED_CHARS
            ):
                _, old = self._docs.popitem(last=False)
                size -= len(old.export.markdown)
            key = secrets.token_urlsafe(18)
            self._docs[key] = _Document(export, now)
            return key

    def read(
        self,
        session_id: str,
        export_id: str,
        offset: int,
        limit: int,
        confirm_large: bool,
        chunk_index: int | None,
    ) -> dict:
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            doc = self._docs.get(export_id)
            if doc is None or doc.export.session.session_id != session_id:
                raise SessionBrowserError("session_export_expired_or_mismatched")
            export = doc.export
            if export.exceeds_threshold and confirm_large is not True:
                raise SessionBrowserError("session_confirmation_required")
            start, stop = 0, len(export.markdown)
            if chunk_index is not None:
                if not 0 <= chunk_index < len(export.chunk_ranges):
                    raise SessionBrowserError("session_chunk_invalid")
                start, stop = export.chunk_ranges[chunk_index]
            total = stop - start
            previous = doc.delivered.get(chunk_index, 0)
            if not 0 <= offset < total or not 1 <= limit <= PAGE_CHARS:
                raise SessionBrowserError("invalid_argument")
            if offset > previous:
                raise SessionBrowserError("session_page_gap")
            page = export.markdown[start + offset : min(start + offset + limit, stop)]
            while (
                len(json.dumps(page, ensure_ascii=False).encode("utf-8"))
                > PAGE_JSON_BYTES
            ):
                page = page[: len(page) // 2]
            end = offset + len(page)
            doc.delivered[chunk_index] = max(previous, end)
            doc.last_used = now
            self._docs.move_to_end(export_id)
            return {
                "session_id": session_id,
                "export_id": export_id,
                "chunk_index": chunk_index,
                "offset": offset,
                "total_chars": total,
                "text": page,
                "end_offset": end,
                "next_offset": None if end == total else end,
                "complete": end == total,
            }
