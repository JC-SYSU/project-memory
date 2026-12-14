import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ENTRY = Path(__file__).resolve().parents[1] / "cc_windows_entry.py"


class WindowsEntryTests(unittest.IsolatedAsyncioTestCase):
    def test_reminder_uses_project_dir_and_stays_quiet_on_resume(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "项目 with spaces"
            state = project / ".memory-palace"
            state.mkdir(parents=True)
            def invoke(source):
                return subprocess.check_output(
                    [sys.executable, "-B", ENTRY, "reminder"],
                    input=json.dumps({"cwd": tmp, "source": source}).encode(),
                    env={**os.environ, "CLAUDE_PROJECT_DIR": str(project)},
                ).decode()
            self.assertEqual(invoke("startup"), "")
            (state / "memory-palace.sqlite3").touch()
            self.assertIn("memory_recall", invoke("startup"))
            self.assertEqual(invoke("resume"), "")

    async def test_mcp_launches_from_another_directory(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "项目 with spaces"
            project.mkdir()
            params = StdioServerParameters(command=sys.executable,
                args=["-X", "utf8", "-B", str(ENTRY), "mcp"], cwd=tmp,
                env={"CLAUDE_PROJECT_DIR": str(project)})
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    self.assertIn("memory_recall", names)
