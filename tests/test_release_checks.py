import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

repo = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(repo / "src"), str(repo / "scripts")]
from memory_palace import provider
from acceptance import check_snapshot_access, receipt
from palace_config import plan_configs
from palace_layout import root


class Checks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.data = root(self.home) / "data"
        self.data.mkdir(parents=True)
        self.values = dict(
            zip(
                provider.NAMES,
                ("https://example.invalid/v1", "test-placeholder", "example", "high"),
            )
        )

    def test_vault_not_mixed_with_environment(self):
        marker = self.data / "keyring-enabled"
        marker.touch()
        with (
            patch.object(provider, "marker", return_value=marker),
            patch.object(provider, "backend") as vault,
            patch.dict(os.environ, self.values),
        ):
            vault.return_value.get_password.return_value = json.dumps(
                {"PROJECT_MEMORY_MODEL": "different"}
            )
            self.assertFalse(provider.profile())
            vault.return_value.get_password.side_effect = RuntimeError()
            self.assertFalse(provider.profile())
            marker.unlink()
            self.assertEqual(provider.profile(), self.values)

    def test_receipt_not_inferred_from_presence_alone(self):
        base = self.data / "codex-snapshots"
        base.mkdir()
        file = base / "test.md"
        log = base / "hook-log.jsonl"
        row = dict(
            status="injected",
            rows=2,
            chars=12,
            budget=24000,
            ts=datetime.now(timezone.utc).isoformat(),
            path=str(file),
        )
        log.write_text(json.dumps(row))
        self.assertFalse(receipt(self.home, "codex", 0))
        file.touch()
        self.assertTrue(receipt(self.home, "codex", 0))
        self.assertFalse(receipt(self.home, "codex", time.time() + 10))
        log.write_text(json.dumps(dict(row, status="warning")))
        self.assertFalse(receipt(self.home, "codex", 0))

    def test_snapshot_probe_preserves_receipt_and_reports_access_failure(self):
        check_snapshot_access(self.home, create=True)
        base = self.data / "codex-snapshots"
        self.assertEqual(list(base.iterdir()), [])
        log = base / "hook-log.jsonl"
        log.write_bytes(b"retained")
        check_snapshot_access(self.home)
        self.assertEqual(log.read_bytes(), b"retained")
        self.assertEqual(list(base.iterdir()), [log])
        with patch(
            "acceptance.tempfile.TemporaryDirectory", side_effect=PermissionError
        ):
            with self.assertRaisesRegex(ValueError, "快照目录或回执无法读写"):
                check_snapshot_access(self.home)
        with patch("acceptance.os.open", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "hook-log.jsonl"):
                check_snapshot_access(self.home)
        self.assertEqual(log.read_bytes(), b"retained")

    def test_activation_does_not_override_user_table(self):
        p = self.home / ".codex/config.toml"
        p.parent.mkdir()
        p.write_text("[features.token_budget]\nenabled=false\n")
        with self.assertRaisesRegex(ValueError, "token_budget"):
            plan_configs(self.home, {"clients": ["codex"]}, activate=True)
        self.assertIn("enabled=false", p.read_text())

    def test_only_claude_receipt_can_be_deferred(self):
        import palace_check
        from unittest.mock import Mock

        options = {"clients": ["claude"], "app": False, "skill": False, "route": True}
        release = self.data.parent / "releases/test"
        release.mkdir(parents=True)
        (release / "ready.json").write_text("{}")
        with (
            patch("palace_check.links", return_value={}),
            patch("palace_check.plan_configs", return_value={}),
            patch("palace_check.shutil.which", return_value="claude"),
            patch(
                "palace_check.subprocess.run", return_value=Mock(returncode=0)
            ) as run,
            patch("palace_access.check_runtime") as access,
            patch.dict(os.environ, {"PROJECT_MEMORY_MODEL_PAUSED": "held"}, clear=True),
            patch("builtins.print") as output,
        ):
            doctor = palace_check.doctor
            self.assertEqual(doctor(self.home, release, options, run_smoke=False), 2)
            self.assertEqual(
                doctor(
                    self.home,
                    release,
                    options,
                    run_smoke=False,
                    defer_claude_receipt=True,
                ),
                0,
            )
            self.assertIn("[暂缓]", str(output.call_args_list))
            run.return_value.returncode = 1
            self.assertEqual(
                doctor(
                    self.home,
                    release,
                    options,
                    run_smoke=False,
                    defer_claude_receipt=True,
                ),
                2,
            )
            access.side_effect = ValueError("denied")
            with self.assertRaisesRegex(ValueError, "denied"):
                doctor(
                    self.home,
                    release,
                    options,
                    run_smoke=False,
                    defer_claude_receipt=True,
                )

    def test_real_codex_hook_dormant_before_activation(self):
        import subprocess

        binary = (
            repo
            / "native/transcript/target/release"
            / (
                "codex-session-snapshot-compact-hook"
                + (".exe" if os.name == "nt" else "")
            )
        )
        (self.data.parent / "installed.json").write_text('{"activated":false}')
        out = subprocess.check_output(
            [binary],
            input=b'{"source":"compact"}',
            env={**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)},
        )
        self.assertEqual(out, b"")
        self.assertFalse((self.data / "reader").exists())
