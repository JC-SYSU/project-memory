"""Existing Windows state is checked independently from disposable MCP smoke data."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

repo = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(repo / "src"), str(repo / "scripts")]
import palace_access
from memory_palace import windows_access as access
from memory_palace.session_export import export_session
from palace_layout import root


class RuntimeAccessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "测试 User"
        self.data = root(self.home) / "data"
        self.data.mkdir(parents=True)
        self.options = {"clients": ["codex", "claude"]}

    def check(self, *, prepare=False, allow_local=True):
        palace_access._check(
            self.home, self.options, prepare=prepare, allow_local=allow_local
        )

    def test_preview_never_creates_missing_paths(self):
        with patch.object(access, "require_access") as requested:
            self.check()
            self.assertTrue(requested.called)
            self.assertEqual(list(self.data.iterdir()), [])

    def test_reports_all_damaged_targets_and_does_not_touch_storage(self):
        for name in ("reader", "codex-snapshots", "claude-snapshots", "exports"):
            (self.data / name).mkdir()
        samples = (
            "reader/snapshot-v1.sqlite",
            "reader/snapshot-v1.sqlite-wal",
            "reader/snapshot-v1.sqlite-shm",
            "codex-snapshots/hook-log.jsonl",
        )
        for name in samples:
            (self.data / name).write_bytes(b"unchanged")

        def deny_files(path, mask):
            if path.is_file() or path.name == "exports":
                raise PermissionError("test denial")

        with patch.object(access, "require_access", side_effect=deny_files):
            with self.assertRaises(ValueError) as caught:
                self.check(allow_local=False)
        self.assertIn("exports", str(caught.exception))
        for name in samples:
            self.assertIn(name, str(caught.exception))
            self.assertEqual((self.data / name).read_bytes(), b"unchanged")

    def test_reader_needs_no_subdirectory_or_main_delete_right(self):
        reader = self.data / "reader"
        reader.mkdir()
        for suffix in ("", "-shm", "-wal"):
            (reader / ("snapshot-v1.sqlite" + suffix)).write_bytes(b"keep")
        with patch.object(access, "require_access") as calls:
            self.check(prepare=True)
        masks = {call.args[0]: call.args[1] for call in calls.call_args_list}
        self.assertFalse(masks[reader] & access.ADD_DIRECTORY)
        main = reader / "snapshot-v1.sqlite"
        self.assertEqual(masks[main], access.READ | access.WRITE)
        for suffix in ("-wal", "-shm"):
            self.assertEqual(
                masks[Path(str(main) + suffix)],
                access.READ | access.WRITE | access.DELETE,
            )
        self.assertEqual(len(list(reader.iterdir())), 3)
        for file in reader.iterdir():
            self.assertEqual(file.read_bytes(), b"keep")

    def test_denied_exports_are_not_modified(self):
        old = self.data / "exports"
        old.mkdir()
        saved = old / "session-keep.md"
        saved.write_text("retain")

        def check(path, rights):
            if path == old:
                raise PermissionError("no listing")

        with patch.object(access, "require_access", side_effect=check):
            with self.assertRaises(PermissionError):
                access.export_target(self.data, create=True, allow_local=False)
            self.assertEqual(
                access.export_target(self.data, create=False),
                self.data / "exports-local",
            )
            self.assertFalse((self.data / "exports-local").exists())
            self.check(prepare=True)
            self.assertEqual(list((self.data / "exports-local").iterdir()), [])
        self.assertEqual(list(old.iterdir()), [saved])
        self.assertEqual(saved.read_text(), "retain")

    def test_no_fallback_for_invalid_directory_or_other_io_errors(self):
        primary = self.data / "exports"
        primary.write_bytes(b"retain")
        with self.assertRaises(ValueError):
            access.export_target(self.data, create=True)
        primary.unlink()
        primary.mkdir()
        with patch.object(access, "require_access", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                access.export_target(self.data, create=True)
        self.assertFalse((self.data / "exports-local").exists())

    def test_directory_link_cannot_route_export_elsewhere(self):
        outside = self.home / "outside"
        outside.mkdir()
        (self.data / "exports").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            access.export_target(self.data, create=True)
        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Native NTFS permissions")
    def test_real_denied_export_directory(self):
        # Scope the deny rule to one newly created disposable directory only.
        old = self.data / "exports"
        old.mkdir()
        marker = old / "session-history.md"
        marker.write_bytes(b"old")
        os.utime(marker, (0, 0))
        sid = subprocess.check_output(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value",
            ],
            text=True,
        ).strip()
        self.assertRegex(sid, r"^S-1-\d+(-\d+)+$")
        identity = "*" + sid
        subprocess.run(
            ["icacls.exe", str(old), "/deny", identity + ":(RD,WD)"],
            capture_output=True,
            check=True,
        )
        try:
            with self.assertRaises(PermissionError):
                access.require_access(old, access.LIST)
            with self.assertRaises(ValueError):
                self.check(allow_local=False)
            self.check(prepare=True)
            session = str(uuid.uuid4())
            project = self.home / "project"
            project.mkdir()
            src = self.home / ".codex/sessions" / (session + ".jsonl")
            src.parent.mkdir(parents=True)
            rows = [
                dict(
                    type="session_meta",
                    payload=dict(id=session, cwd=str(project), source="cli"),
                ),
                dict(
                    type="event_msg",
                    timestamp="2026-01-01T00:00:00Z",
                    payload=dict(type="user_message", message="export-probe"),
                ),
            ]
            src.write_text(
                "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
            )
            with patch.dict(
                os.environ, HOME=str(self.home), USERPROFILE=str(self.home)
            ):
                result = export_session(str(project), session)
            path = Path(result.path)
            self.assertEqual(path.parent, self.data / "exports-local")
            self.assertIn("export-probe", path.read_text(encoding="utf-8"))
            with self.assertRaises(PermissionError):
                access.require_access(old, access.ADD_FILE)
        finally:
            subprocess.run(
                ["icacls.exe", str(old), "/remove:d", identity],
                capture_output=True,
                check=True,
            )
        self.assertEqual(marker.read_bytes(), b"old")
        self.assertEqual(list(old.iterdir()), [marker])
