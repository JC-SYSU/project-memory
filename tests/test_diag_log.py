"""Tests for the lightweight runtime diagnostic JSONL logger."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from memory_palace import diag_log


class DiagLogTests(unittest.TestCase):
    def test_writes_jsonl_with_metadata_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "diag")
            with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": directory}):
                diag_log.log_event("recall_mcp", "tool_call", tool="memory_recall",
                                   ok=True, duration_ms=12, query_groups_count=4)
                diag_log.log_event("recall_mcp", "tool_call", tool="memory_read_session",
                                   ok=False, error_code="unknown_session")
            path = os.path.join(directory, "recall_mcp.jsonl")
            self.assertTrue(os.path.isfile(path))
            self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, encoding="utf-8") as handle:
                lines = [json.loads(line) for line in handle if line.strip()]
            self.assertEqual(len(lines), 2)
            first = lines[0]
            self.assertEqual(first["pid"], os.getpid())
            self.assertEqual(first["event"], "tool_call")
            self.assertEqual(first["tool"], "memory_recall")
            self.assertTrue(first["ok"])
            self.assertEqual(first["duration_ms"], 12)
            self.assertEqual(first["query_groups_count"], 4)
            self.assertTrue(first["ts"].endswith("Z"))
            parsed = datetime.fromisoformat(first["ts"].replace("Z", "+00:00"))
            self.assertIsNotNone(parsed.tzinfo)
            self.assertEqual(lines[1]["error_code"], "unknown_session")

    def test_default_directory_used_when_env_missing_or_blank(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MEMORY_PALACE_DIAG_DIR", None)
            self.assertEqual(diag_log.diag_directory(), "/tmp/memory-palace-logs")
        with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": "   "}):
            self.assertEqual(diag_log.diag_directory(), "/tmp/memory-palace-logs")
        with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": "/custom/dir"}):
            self.assertEqual(diag_log.diag_directory(), "/custom/dir")

    def test_never_raises_on_io_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = os.path.join(tmp, "file")
            with open(blocker, "w", encoding="utf-8") as handle:
                handle.write("x")
            with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": os.path.join(blocker, "sub")}):
                self.assertIsNone(diag_log.log_event("recall_mcp", "tool_call", ok=True))

    def test_never_raises_on_serialization_errors_and_truncates(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": tmp}):
                class Weird:
                    pass

                long_text = "x" * 2000
                exc = ValueError("e" * 500)
                self.assertIsNone(diag_log.log_event(
                    "session_export", "export_completed", weird=Weird(),
                    error=exc, long=long_text, count=3))

            with open(os.path.join(tmp, "session_export.jsonl"), encoding="utf-8") as handle:
                row = json.loads(handle.readline())
            self.assertEqual(row["event"], "export_completed")
            self.assertEqual(row["count"], 3)
            self.assertLessEqual(len(row["error"]), 200)
            self.assertLessEqual(len(row["long"]), 300)
            self.assertIsInstance(row["weird"], str)

    def test_forbidden_content_fields_are_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": tmp}):
                diag_log.log_event(
                    "recall_mcp", "tool_call",
                    body="MARKER_BODY", text="MARKER_TEXT", content="MARKER_CONTENT",
                    prompt="MARKER_PROMPT", query="MARKER_QUERY",
                    query_groups=["MARKER_GROUP", "b"], message="MARKER_MSG",
                    summary="MARKER_SUMMARY", preview="MARKER_PREVIEW",
                    title="MARKER_TITLE", token="MARKER_TOKEN", api_key="MARKER_KEY",
                    authorization="MARKER_AUTH", password="MARKER_PASSWORD",
                    query_chars=42, query_groups_count=4,
                )
            with open(os.path.join(tmp, "recall_mcp.jsonl"), encoding="utf-8") as handle:
                raw = handle.read()
            self.assertNotIn("MARKER", raw)
            row = json.loads(raw)
            self.assertEqual(row["query_chars"], 42)
            self.assertEqual(row["query_groups_count"], 4)

    def test_invalid_component_name_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"MEMORY_PALACE_DIAG_DIR": tmp}):
                diag_log.log_event("../escape", "tool_call", ok=True)
                diag_log.log_event("bad/name", "tool_call", ok=True)
                diag_log.log_event("", "tool_call", ok=True)
            self.assertEqual(os.listdir(tmp), [])

    def test_short_error_truncates_and_names_type(self):
        text = diag_log.short_error(RuntimeError("y" * 500))
        self.assertTrue(text.startswith("RuntimeError: "))
        self.assertLessEqual(len(text), 200)


if __name__ == "__main__":
    unittest.main()
