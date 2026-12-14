"""End-to-end checks for the bounded session handoff MCP contract."""

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from memory_palace import session_export, session_pages
from memory_palace_recall_mcp_server import _build_server


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.project = self.home / "甲 test"
        self.project.mkdir()
        self.sid = str(uuid.uuid4())
        self.source = self.home / ".codex/sessions" / (self.sid + ".jsonl")
        self.source.parent.mkdir(parents=True)
        self.enterContext(
            patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        )
        self.server = _build_server(str(self.project))
        self.write("干净正文 " + "🌙中\n" * 1500, "last-line-93")

    def write(self, *messages):
        rows = [
            dict(
                type="session_meta",
                payload=dict(id=self.sid, cwd=str(self.project), source="cli"),
            )
        ]
        for i, text in enumerate(messages):
            rows.append(
                dict(
                    type="event_msg",
                    ordinal=i + 1,
                    timestamp="2026-01-02T03:04:05Z",
                    payload=dict(type="user_message", message=text),
                )
            )
        self.source.write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )

    async def export(self):
        _, data = await self.server.call_tool(
            "memory_read_session", {"session_id": self.sid[:8]}
        )
        self.assertEqual(data["session"]["session_id"], self.sid)
        self.assertNotIn("text", data)
        self.assertNotIn("markdown", data)
        return data

    async def page(self, export, **fields):
        _, row = await self.server.call_tool(
            "memory_read_session_page",
            {
                "session_id": self.sid,
                "export_id": export["export_id"],
                **fields,
            },
        )
        return row

    async def read_all(self, export, **fields):
        body = ""
        for _ in range(150):
            row = await self.page(export, offset=len(body), **fields)
            self.assertEqual(row["offset"], len(body))
            self.assertEqual(row["export_id"], export["export_id"])
            self.assertEqual(row["chunk_index"], fields.get("chunk_index"))
            self.assertTrue(row["text"])
            self.assertLessEqual(
                len(json.dumps(row["text"], ensure_ascii=False).encode()),
                session_pages.PAGE_JSON_BYTES,
            )
            body += row["text"]
            self.assertEqual(row["end_offset"], len(body))
            if row["complete"]:
                self.assertIsNone(row["next_offset"])
                self.assertEqual(len(body), row["total_chars"])
                return body
            self.assertEqual(row["next_offset"], len(body))
        self.fail("page sequence did not terminate")

    async def test_denied_file_and_changed_source_never_mix_versions(self):
        doc = await self.export()
        ref = Path(doc["path"]).read_text(encoding="utf-8")
        self.assertEqual(doc["total_chars"], len(ref))
        self.write("a different revision")
        other = await self.export()
        self.assertNotEqual(doc["export_id"], other["export_id"])
        with (
            patch("builtins.open", side_effect=PermissionError),
            patch("io.open", side_effect=PermissionError),
        ):
            with self.assertRaises(PermissionError):
                Path(doc["path"]).read_text(encoding="utf-8")
            self.assertEqual(await self.read_all(doc), ref)
            self.assertIn("a different revision", await self.read_all(other))
        self.assertIn("last-line-93", ref)
        self.assertFalse(list(self.project.glob("*.md")))

    async def test_skip_disallowed_retry_and_expired_id(self):
        doc = await self.export()
        row = await self.page(doc, limit=18)
        self.assertEqual(row, await self.page(doc, limit=18))
        self.assertFalse(row["complete"])
        with self.assertRaisesRegex(Exception, "session_page_gap"):
            await self.page(doc, offset=19)
        with self.assertRaisesRegex(Exception, "session_chunk_invalid"):
            await self.page(doc, chunk_index=0)
        for fields in ({"session_id": "other"}, {"export_id": doc["path"][:50]}):
            with self.assertRaisesRegex(Exception, "expired_or_mismatched"):
                await self.page(doc, **fields)
        for fields in (
            {"offset": -1},
            {"limit": 0},
            {"limit": 4097},
            {"confirm_large": "yes"},
        ):
            with self.assertRaises(Exception):
                await self.page(doc, **fields)
        with patch.object(session_pages, "IDLE_SECONDS", 0):
            with self.assertRaisesRegex(Exception, "expired_or_mismatched"):
                await self.page(doc)

    async def test_missing_source_and_project_boundary(self):
        other = self.home / "other"
        other.mkdir()
        doc = await self.export()
        self.server = _build_server(str(other))
        _, metadata = await self.server.call_tool(
            "memory_read_session", {"session_id": self.sid}
        )
        self.assertEqual(metadata["status"], "other_project")
        self.assertEqual(metadata["found_in_project"], str(self.project))
        self.assertIsNone(metadata.get("export_id"))
        with self.assertRaisesRegex(Exception, "expired_or_mismatched"):
            await self.page(doc)
        _, explicit = await self.server.call_tool(
            "memory_read_session",
            {
                "session_id": self.sid,
                "project": str(self.project),
            },
        )
        self.assertIn("last-line-93", await self.read_all(explicit))
        self.source.unlink()
        with self.assertRaisesRegex(Exception, "unknown_session"):
            await self.export()

    async def test_long_single_line_and_independent_chunks_require_confirmation(self):
        self.write("大" * 21000, "second block\nend")
        with (
            patch.object(session_export, "FULL_READ_TOKEN_THRESHOLD", 500),
            patch.object(session_export, "CHUNK_TARGET_TOKENS", 400),
        ):
            doc = await self.export()
        self.assertTrue(doc["exceeds_threshold"])
        self.assertEqual(len(doc["chunks"]), 2)
        for fields in ({}, {"chunk_index": 0}):
            with self.assertRaisesRegex(Exception, "session_confirmation_required"):
                await self.page(doc, **fields)
        text = Path(doc["path"]).read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        for chunk in reversed(doc["chunks"]):
            part = await self.read_all(
                doc, chunk_index=chunk["index"], confirm_large=True
            )
            self.assertEqual(
                part, "".join(lines[chunk["first_line"] - 1 : chunk["last_line"]])
            )
        with self.assertRaisesRegex(Exception, "session_page_gap"):
            await self.page(doc, offset=100, confirm_large=True)
        self.assertEqual(await self.read_all(doc, confirm_large=True), text)

    async def test_recent_documents_only(self):
        with patch.object(session_pages, "MAX_EXPORTS", 1):
            first = await self.export()
            second = await self.export()
            with self.assertRaisesRegex(Exception, "expired_or_mismatched"):
                await self.page(first)
            self.assertIn("last-line-93", await self.read_all(second))
