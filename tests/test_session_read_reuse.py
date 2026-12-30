"""Session export reuse in isolated storage; the real temporary directory is never swept."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from mcp.server.fastmcp.exceptions import ToolError

from memory_palace import cross_project_access as access
from memory_palace import recall_mcp_server as server
from memory_palace import session_browser as browser, session_export as exports

SID = "12345678-0000-0000-0000-000000000001"
SECOND = "abcdef12-0000-0000-0000-000000000002"


class SessionReadReuseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = str(self.home / "project")
        Path(self.project).mkdir()
        self.output = self.home / "exports"
        for change in (
            patch.dict(os.environ, {"HOME": str(self.home)}),
            patch.object(exports, "export_directory", return_value=str(self.output)),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.source = self.write(self.project, SID, "first")
        self.cache = exports.SessionExporter()

    def write(self, project, sid, text):
        directory = Path(browser._cc_project_dir(project))
        directory.mkdir(parents=True, exist_ok=True)
        source = directory / (sid + ".jsonl")
        source.write_text(json.dumps(dict(
            type="user", origin=dict(kind="human"), cwd=project,
            timestamp="2026-12-20T00:00:00Z", message=dict(content=text),
        )) + "\n")
        return source

    def test_snapshot_branch_reuses_aliases_but_not_other_targets_or_servers(self):
        self.write(self.project, SECOND, "second")
        paths = set()
        with patch.dict(os.environ, {"MEMORY_RECALL_BRANCH": "snapshot"}):
            service = server._build_server(self.project)

        def read(sid):
            _, reply = asyncio.run(service.call_tool("memory_read_session", {"session_id": sid}))
            return reply

        with patch.object(exports, "_load_messages", wraps=exports._load_messages) as load:
            first = read(SID[:8])
            second = read(SECOND)
            self.assertEqual(first, read(SID))
            self.assertEqual(first, read(browser.CC_PREFIX + SID))
            self.assertEqual(second, read(SECOND[:8]))
            self.assertEqual(load.call_count, 2)
            self.assertIn("first", Path(first["path"]).read_text())
            self.assertIn("second", Path(second["path"]).read_text())
            paths.update((first["path"], second["path"]))
        self.assertEqual(len(paths), 2)

    def test_same_id_in_other_project_and_cross_project_confirmation(self):
        other = str(self.home / "other")
        Path(other).mkdir()
        self.write(other, SID, "elsewhere")
        self.write(other, SECOND, "foreign")
        original = self.cache.export(self.project, SID)
        foreign = self.cache.export(other, SID)
        self.assertNotEqual(original.path, foreign.path)
        self.assertIn("elsewhere", Path(foreign.path).read_text())
        service = server._build_server(self.project)
        args = {"session_id": SECOND[:8]}
        cold_service = server._build_server(self.project)
        with patch.object(access, "authorize", new=AsyncMock(return_value=True)) as approve:
            with self.assertRaisesRegex(ToolError, "cross_project_confirmation_required"):
                asyncio.run(
                    cold_service.call_tool(
                        "memory_read_session", {"session_id": SECOND, "project": other}
                    )
                )
            approve.assert_not_awaited()
        _, reply = asyncio.run(service.call_tool("memory_read_session", args))
        self.assertEqual(reply["status"], "other_project")
        with patch.object(access, "authorize", new=AsyncMock(return_value=False)):
            with self.assertRaisesRegex(ToolError, "cross_project_authorization_denied"):
                asyncio.run(service.call_tool("memory_read_session", dict(args, project=other)))
        # A denied system prompt consumes the one-shot offer.  The caller must
        # rediscover the exact target before trying again; the agent cannot
        # replay a previous cross-project choice as authorization.
        _, reply = asyncio.run(service.call_tool("memory_read_session", args))
        self.assertEqual(reply["status"], "other_project")
        with patch.object(access, "authorize", new=AsyncMock(return_value=True)) as approve:
            _, reply = asyncio.run(
                service.call_tool("memory_read_session", {"session_id": SECOND, "project": other})
            )
            self.assertEqual(reply["status"], "exported")
            approve.assert_awaited_once()
        with self.assertRaisesRegex(ToolError, "cross_project_confirmation_required"):
            asyncio.run(service.call_tool("memory_read_session", dict(args, project=other)))
        arbitrary = str(self.home / "arbitrary")
        Path(arbitrary).mkdir()
        with self.assertRaisesRegex(ToolError, "cross_project_target_changed"):
            asyncio.run(
                service.call_tool("memory_read_session", {"session_id": SECOND, "project": arbitrary})
            )

    def test_changes_recheck_source_output_and_size_gate(self):
        original = self.cache.export(self.project, SID)
        self.assertFalse(original.exceeds_threshold)
        self.write(self.project, SID, "new body" * 80)
        with patch.object(exports, "FULL_READ_TOKEN_THRESHOLD", 10):
            updated = self.cache.export(self.project, SID)
            self.assertNotEqual(original.path, updated.path)
            self.assertTrue(updated.exceeds_threshold)
            self.assertTrue(updated.chunks)
            self.assertEqual(self.cache.export(self.project, SID).chunks, updated.chunks)
        Path(updated.path).write_text("replaced")
        repaired = self.cache.export(self.project, SID)
        self.assertIn("new body", Path(repaired.path).read_text())
        Path(repaired.path).unlink()
        self.assertNotEqual(repaired.path, self.cache.export(self.project, SID).path)

    def test_new_ambiguity_and_missing_source_never_use_old_export(self):
        service = server._build_server(self.project)
        args = {"session_id": SID[:8]}
        asyncio.run(service.call_tool("memory_read_session", args))
        self.write(self.project, SID[:-1] + "2", "same prefix")
        with self.assertRaisesRegex(ToolError, "ambiguous_session"):
            asyncio.run(service.call_tool("memory_read_session", args))
        self.source.unlink()
        with self.assertRaisesRegex(ToolError, "unknown_session"):
            asyncio.run(service.call_tool("memory_read_session", {"session_id": SID}))

    def test_concurrent_aliases_and_expiration(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda sid: self.cache.export(self.project, sid),
                                    [SID, SID[:8], browser.CC_PREFIX + SID]))
        self.assertEqual(len({r.path for r in results}), 1)
        with patch.object(exports, "_TTL_SECONDS", 0):
            self.assertNotEqual(self.cache.export(self.project, SID).path, results[0].path)

    def test_codex_fork_edit_invalidates_the_parent(self):
        def collect(project):
            return {SID: browser.SessionInfo(SID, "codex", True, [str(self.source)])}

        with patch.object(exports, "_collect", collect), \
                patch.object(exports, "load_fork_edge", return_value=None) as edge, \
                patch.object(exports, "_load_messages", return_value=[]) as load:
            first = self.cache.export(self.project, SID)
            self.assertEqual(first.path, self.cache.export(self.project, SID).path)
            edge.return_value = {"forked_from_ordinal_exclusive": 2}
            self.assertNotEqual(first.path, self.cache.export(self.project, SID).path)
            self.assertEqual(load.call_count, 2)
