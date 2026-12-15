"""Exercise the runtime launch sites without altering the interactive installer."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "cc-integration")]
import cc_capture_hook_runner as claude
import codex_precompact_hook_runner as compact
import codex_sessionend_hook_runner as end
from memory_palace import health_report, session_snapshot_recall as recall


class QuietRuntime(unittest.TestCase):
    def test_every_background_launch(self):
        expected = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = ""
            with self.assertRaises(recall.SnapshotRecallError):
                recall._read_refresh_ticket("test", Path("backend"), 13)
            self.assertEqual(run.call_args.kwargs["creationflags"], expected)
            self.assertTrue(run.call_args.kwargs["capture_output"])
            self.assertEqual(run.call_args.kwargs["timeout"], 13)
            run.reset_mock()
            health_report.detect_drainer()
            self.assertEqual(run.call_args.kwargs["creationflags"], expected)
        with (
            patch.dict(os.environ, CODEX_MEMORY_NO_DRAINER=""),
            patch.object(subprocess, "Popen") as spawn,
        ):
            compact._wake_drainer()
            end._wake_drainer()
            claude._wake_drainer({})
            self.assertEqual(spawn.call_count, 3)
            for call in spawn.call_args_list:
                self.assertEqual(call.kwargs["creationflags"], expected)
                for stream in ("stdin", "stdout", "stderr"):
                    self.assertEqual(call.kwargs[stream], subprocess.DEVNULL)

    @unittest.skipUnless(os.name == "nt", "Windows console API")
    def test_real_console_and_pipes(self):
        from memory_palace.background import BACKGROUND_FLAGS

        probe = (
            "import ctypes,sys;"
            "assert not ctypes.windll.kernel32.GetConsoleWindow();"
            "print(sys.stdin.read());print('diagnostic',file=sys.stderr);sys.exit(7)"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", probe],
            input="会话",
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            creationflags=BACKGROUND_FLAGS,
            check=False,
        )
        self.assertEqual(
            (result.returncode, result.stdout.strip(), result.stderr.strip()),
            (7, "会话", "diagnostic"),
        )

    @unittest.skipUnless(os.name == "nt", "Windows console API")
    def test_twenty_real_refreshes_with_no_console(self):
        import json
        import uuid
        from memory_palace.background import BACKGROUND_FLAGS

        binary = ROOT / "native/transcript/target/release/snapshot-backend.exe"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            project = home / "project"
            project.mkdir()
            sid = str(uuid.uuid4())
            source = home / ".codex/sessions" / (sid + ".jsonl")
            source.parent.mkdir(parents=True)
            rows = [
                dict(
                    type="session_meta",
                    payload=dict(id=sid, cwd=str(project), source="cli"),
                ),
                dict(
                    type="event_msg",
                    timestamp="2026-01-01T00:00:00Z",
                    payload=dict(type="user_message", message="quietprobe"),
                ),
            ]
            source.write_text(
                "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                HOME=str(home),
                USERPROFILE=str(home),
                MEMORY_SNAPSHOT_BACKEND=str(binary),
            ):
                with patch.object(subprocess, "run", wraps=subprocess.run) as run:
                    for _ in range(20):
                        self.assertEqual(
                            recall.recall(str(project), "quietprobe")["returned_count"],
                            1,
                        )
                    calls = [c for c in run.call_args_list if c.args[0][1] == "refresh"]
                    self.assertEqual(len(calls), 20)
                    self.assertEqual(BACKGROUND_FLAGS, subprocess.CREATE_NO_WINDOW)
                    self.assertTrue(
                        all(
                            c.kwargs["creationflags"] == BACKGROUND_FLAGS for c in calls
                        )
                    )
