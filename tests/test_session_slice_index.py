import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memory_palace import session_slice_index as index
from memory_palace.session_browser import SessionInfo
from memory_palace_recall_mcp_server import _build_server


class SessionSliceIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.project = self.home / "project"
        (self.project / ".memory-palace").mkdir(parents=True)
        self.sid = str(uuid.uuid4())
        self.source = self.home / (self.sid + ".jsonl")
        self.source.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": self.sid, "cwd": str(self.project)}}) + "\n")
        self.info = SessionInfo(self.sid, "codex", True, [str(self.source)])
        self.patch = patch.object(index, "_collect", return_value={self.sid: self.info})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def append(self, body):
        row = {"type": "event_msg", "timestamp": "2026-12-12T10:00:00Z",
               "payload": {"type": "user_message", "message": body}}
        with self.source.open("a") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_persistent_incremental_search_and_rebuild(self):
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 0)
        self.append("项目结论 testalpha 已确认")
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 1)
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 0)
        result = subprocess.check_output(
            [sys.executable, "-c", "import json,sys;from memory_palace.session_slice_index "
             "import search,read_slice;h=search(sys.argv[1],'testalpha')[0];"
             "print(json.dumps(read_slice(sys.argv[1],h['session_id'],h['slice'])))",
             str(self.project)], env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
            text=True,
        )
        self.assertIn("testalpha", result)
        self.assertEqual(len(index.search(str(self.project), "testalpha")), 1)
        changed = self.source.read_text().replace("testalpha", "testbeta")
        self.source.write_text(changed)
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 1)
        self.assertEqual(index.search(str(self.project), "testalpha"), [])
        self.assertEqual(len(index.search(str(self.project), "testbeta")), 1)

    def test_caps_and_project_isolation(self):
        for value in ("甲", "乙", "丙"):
            self.append(value * 5500 + " unique" + value)
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 3)
        with closing(index._reader(str(self.project))) as db:
            rows = db.execute("SELECT slice,body FROM docs ORDER BY ord").fetchall()
        self.assertEqual([number for number, _ in rows], [0, 0, 1])
        self.assertTrue(all(index.estimate_tokens(body) <= index.MESSAGE_CAP for _, body in rows))
        other = self.home / "other"
        (other / ".memory-palace").mkdir(parents=True)
        with self.assertRaises(FileNotFoundError):
            index.search(str(other), "unique")

    def test_source_change_hides_stale_slice_until_refresh(self):
        self.append("原始结论 stableword")
        index.refresh(str(self.project))
        hit = index.search(str(self.project), "stableword")[0]
        self.append("追加结论 freshword")
        self.assertEqual(index.search(str(self.project), "stableword"), [])
        with self.assertRaises(LookupError):
            index.read_slice(str(self.project), self.sid, hit["slice"])
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 1)
        self.assertEqual(len(index.search(str(self.project), "freshword")), 1)
        self.source.unlink()
        self.assertEqual(index.search(str(self.project), "stableword"), [])
        with patch.object(index, "_collect", return_value={}):
            self.assertEqual(index.refresh(str(self.project))["removed_sessions"], 1)
        with closing(index._reader(str(self.project))) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM docs").fetchone()[0], 0)

    def test_explicit_exec_source_is_not_indexed(self):
        self.source.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": self.sid, "cwd": str(self.project), "source": "exec"}}) + "\n")
        self.append("不应入索引 excludedword")
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 0)
        self.assertEqual(index.search(str(self.project), "excludedword"), [])

    def test_claude_code_source(self):
        self.info.client = "claude-code"
        self.source.write_text(json.dumps({"type": "user", "origin": {"kind": "human"},
                                           "cwd": str(self.project),
                                           "timestamp": "2026-12-12T10:00:00Z",
                                           "message": {"content": "Claude 产物 claudeword"}}) + "\n")
        self.assertEqual(index.refresh(str(self.project))["updated_messages"], 1)
        hit = index.search(str(self.project), "claudeword")[0]
        self.assertEqual(index.read_slice(str(self.project), self.sid, hit["slice"])
                         ["messages"][0]["role"], "user")

    def test_read_only_mcp_tools_do_not_create_index(self):
        server = _build_server(str(self.project))
        names = [tool.name for tool in asyncio.run(server.list_tools())]
        self.assertIn("memory_search_slices", names)
        self.assertIn("memory_read_slice", names)
        self.assertFalse(index.index_path(str(self.project)).exists())
        with self.assertRaisesRegex(Exception, "session_index_unavailable"):
            asyncio.run(server.call_tool("memory_search_slices", {"query": "alpha"}))
        self.assertFalse(index.index_path(str(self.project)).exists())

    def test_mcp_search_then_read_slice(self):
        self.append("可见的结论 mcpword 已确认")
        index.refresh(str(self.project))
        server = _build_server(str(self.project))
        _, found = asyncio.run(server.call_tool("memory_search_slices", {"query": "mcpword"}))
        self.assertEqual(found["hits"][0]["session_id"], self.sid)
        number = found["hits"][0]["slice"]
        _, read = asyncio.run(server.call_tool("memory_read_slice", {
            "session_id": self.sid, "slice": number}))
        self.assertIn("mcpword", read["messages"][0]["body"])

    def test_cli_discovery_then_mcp_read_across_processes(self):
        session_dir = self.home / ".codex" / "sessions" / "2026" / "12" / "12"
        session_dir.mkdir(parents=True)
        self.source = self.source.rename(session_dir / (self.sid + ".jsonl"))
        self.info.files = [str(self.source)]
        self.append("独立进程会话 handoffword 可读取")
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home),
               "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        output = subprocess.check_output(
            [sys.executable, "-m", "memory_palace.session_slice_index", str(self.project)],
            env=env, text=True,
        )
        self.assertEqual(json.loads(output)["updated_messages"], 1)
        server = _build_server(str(self.project))
        _, found = asyncio.run(server.call_tool("memory_search_slices", {"query": "handoffword"}))
        _, read = asyncio.run(server.call_tool("memory_read_slice", {
            "session_id": self.sid, "slice": found["hits"][0]["slice"]}))
        self.assertIn("handoffword", read["messages"][0]["body"])


if __name__ == "__main__":
    unittest.main()
