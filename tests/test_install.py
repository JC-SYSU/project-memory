"""Independent release layout, client configuration and legacy template compatibility.

Every test runs against a temporary user directory; nothing touches the real ~/.codex or ~/.claude.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from tomllib import loads
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import palace_layout as layout
import palace_config as config
import install  # noqa: E402
import install_claude  # noqa: E402
import install_codex  # noqa: E402

PY = "/usr/bin/python3-example"


class _TempHome(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="pm-install-")).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)

    def home_env(self) -> dict[str, str]:
        return {"HOME": str(self.home), "USERPROFILE": str(self.home)}

    def symlink(self, target: Path, link: Path, *, directory: bool = False) -> None:
        try:
            os.symlink(target, link, target_is_directory=directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest(
                    "symbolic links require Windows Developer Mode or elevated privileges"
                )
            raise

    def write_json(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def read_json(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))


class ClaudeMergeTests(_TempHome):
    def incoming(self, repo: PurePath = PurePosixPath("/opt/pm")) -> tuple[dict, dict]:
        base = install_claude.render(
            ROOT / "templates" / "claude.example.json", repo, PY
        )
        return base["hooks"], base["mcpServers"][install_claude.MCP_NAME]

    def test_fresh_settings_get_three_events(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        hooks, _ = self.incoming()
        install_claude.merge_hooks(settings, hooks, apply=True)
        data = self.read_json(settings)["hooks"]
        self.assertEqual(sorted(data), ["PreCompact", "SessionEnd", "SessionStart"])
        self.assertIn(
            f"{PY} -B /opt/pm/cc-integration/cc_capture_hook_runner.py",
            data["PreCompact"][0]["hooks"][0]["command"],
        )

    def test_existing_hooks_kept_and_same_script_not_duplicated(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        old_runner = "/venv/python3 -B /old/place/cc_capture_hook_runner.py"
        self.write_json(
            settings,
            {
                "model": "keep-me",
                "hooks": {
                    "PreCompact": [
                        {
                            "matcher": "",
                            "hooks": [{"type": "command", "command": old_runner}],
                        }
                    ],
                    "SessionEnd": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "/x/other-sweep.py --sweep",
                                }
                            ]
                        }
                    ],
                },
            },
        )
        hooks, _ = self.incoming()
        install_claude.merge_hooks(settings, hooks, apply=True)
        data = self.read_json(settings)
        self.assertEqual(data["model"], "keep-me")
        pre = [h["command"] for g in data["hooks"]["PreCompact"] for h in g["hooks"]]
        self.assertEqual(pre, [old_runner])
        end = [h["command"] for g in data["hooks"]["SessionEnd"] for h in g["hooks"]]
        self.assertEqual(len(end), 2)
        self.assertTrue(any("cc_capture_hook_runner.py" in c for c in end))
        self.assertTrue(list(settings.parent.glob("settings.json.bak-*")))

    def test_second_run_changes_nothing(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        hooks, _ = self.incoming()
        install_claude.merge_hooks(settings, hooks, apply=True)
        first = settings.read_text()
        messages = install_claude.merge_hooks(settings, hooks, apply=True)
        self.assertEqual(settings.read_text(), first)
        self.assertIn("settings.json: nothing to change", messages)

    def test_dry_run_writes_nothing(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        hooks, server = self.incoming()
        install_claude.merge_hooks(settings, hooks, apply=False)
        install_claude.merge_mcp(self.home / ".claude.json", server, apply=False)
        self.assertFalse(settings.exists())
        self.assertFalse((self.home / ".claude.json").exists())

    def test_mcp_added_with_python_and_other_keys_kept(self) -> None:
        target = self.home / ".claude.json"
        self.write_json(
            target, {"numStartups": 7, "mcpServers": {"other": {"command": "x"}}}
        )
        if os.name != "nt":
            target.chmod(0o600)
        _, server = self.incoming()
        install_claude.merge_mcp(target, server, apply=True)
        data = self.read_json(target)
        self.assertEqual(data["numStartups"], 7)
        self.assertIn("other", data["mcpServers"])
        entry = data["mcpServers"][install_claude.MCP_NAME]
        self.assertEqual(
            entry["command"],
            "/opt/pm/cc-integration/cc_memory_palace_recall_wrapper.zsh",
        )
        self.assertEqual(entry["env"], {"PROJECT_MEMORY_PYTHON": PY})
        if os.name != "nt":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_existing_mcp_server_left_alone(self) -> None:
        target = self.home / ".claude.json"
        self.write_json(
            target, {"mcpServers": {install_claude.MCP_NAME: {"command": "/mine"}}}
        )
        _, server = self.incoming()
        messages = install_claude.merge_mcp(target, server, apply=True)
        self.assertEqual(
            self.read_json(target)["mcpServers"][install_claude.MCP_NAME],
            {"command": "/mine"},
        )
        self.assertIn("already present", messages[0])


class CodexTemplateTests(unittest.TestCase):
    def test_windows_paths_survive_json_and_toml(self) -> None:
        repo = PureWindowsPath("D:/Projects with spaces/记忆宫殿")
        python = r"C:\Program Files\Python\python.exe"
        with (
            mock.patch.object(install_codex.os, "name", "nt"),
            mock.patch.object(install_codex, "REPO", repo),
            mock.patch.object(install_codex, "TEMPLATES", ROOT / "templates"),
            mock.patch.object(install_codex, "PYTHON", python),
        ):
            hooks = json.loads(install_codex.render("hooks.example.json"))["hooks"]
            config = loads(install_codex.render("config.mcp.example.toml"))
        server = config["mcp_servers"]["memory_palace_recall"]
        self.assertEqual(server["command"], python)
        self.assertEqual(server["args"][0], "-B")
        self.assertEqual(
            PureWindowsPath(server["args"][1]),
            repo / "src/memory_palace_recall_mcp_server.py",
        )
        self.assertEqual(
            hooks["SessionEnd"][0]["hooks"][0]["command"],
            f'& "{python}" -B "{repo / "src" / "codex_sessionend_hook_runner.py"}"',
        )
        self.assertEqual(
            set(server["env_vars"]), {*install.ENV_NAMES, "PROJECT_MEMORY_HEALTH_ROOTS"}
        )

    def test_claude_json_preserves_windows_paths(self) -> None:
        repo = PureWindowsPath("D:/Projects with spaces/记忆宫殿")
        python = r"C:\Program Files\Python\python.exe"
        data = install_claude.render(
            ROOT / "templates" / "claude.example.json", repo, python
        )
        import shlex

        server = data["mcpServers"][install_claude.MCP_NAME]
        self.assertEqual(server["command"], python)
        self.assertEqual(
            server["args"][-2:],
            [str(repo / "cc-integration/cc_windows_entry.py"), "mcp"],
        )
        for event, groups in data["hooks"].items():
            argv = shlex.split(groups[0]["hooks"][0]["command"])
            self.assertEqual(argv[0], PureWindowsPath(python).as_posix())
            script = (
                "cc_windows_entry.py"
                if event == "SessionStart"
                else "cc_capture_hook_runner.py"
            )
            self.assertIn((repo / "cc-integration" / script).as_posix(), argv)


class MainTests(_TempHome):
    def fake_clients(self, *names: str) -> str:
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for name in names:
            if os.name == "nt":
                (bin_dir / f"{name}.cmd").write_text("@exit /b 0\n")
            else:
                stub = bin_dir / name
                stub.write_text("#!/bin/sh\nexit 0\n")
                stub.chmod(0o755)
        return str(bin_dir)

    def snapshot(self) -> list[str]:
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))

    def test_dry_run_writes_nothing_and_shows_new_location(self) -> None:
        env = {
            **os.environ,
            **self.home_env(),
            "PATH": self.fake_clients("codex", "claude"),
        }
        env.pop("CODEX_HOME", None)
        env.pop("CLAUDE_CONFIG_DIR", None)
        env["PYTHONUTF8"] = "1"
        before = self.snapshot()
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "install.py")],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(self.snapshot(), before)
        self.assertIn("codex, claude", result.stdout)
        location = self.home / ".memory-palace-runtime"
        self.assertIn(str(location), result.stdout)
        self.assertIn("session-snapshot-compact", result.stdout)
        self.assertTrue(ROOT.exists())

    def test_no_client_stops(self) -> None:
        with (
            mock.patch.object(install, "detect", return_value=(False, False)),
            mock.patch.object(sys, "argv", ["install"]),
        ):
            with self.assertRaisesRegex(ValueError, "未检测"):
                install.main()


def profile(clients=("codex", "claude")):
    return {"clients": list(clients), "app": False, "skill": True, "route": True}


class ReleaseTests(_TempHome):
    def setUp(self):
        super().setUp()
        self.options = profile()
        self.base = layout.root(self.home)
        self.release = self.base / "releases/first"
        self.state = self.base / "installed.json"

    def apply(self, release=None, *, activate=False):
        dest = release or self.release
        for target in layout.links(self.home, dest, self.options).values():
            target.mkdir(exist_ok=True, parents=True)
        changes = config.plan_configs(
            self.home, self.options, render=True, activate=activate
        )
        config.commit(
            self.home,
            self.options,
            dest,
            changes,
            layout.load(self.state),
            activated=activate,
        )
        return layout.load(self.state)

    def test_independent_home(self):
        for has_codex in (True, False):
            self.assertEqual(install.standard_location(self.home, has_codex), self.base)
        self.assertEqual(self.base.parent, self.home)
        self.assertNotIn(self.base.name, (".codex", ".claude"))

    def test_payload_skips_gui_and_local_state(self):
        files = dict(install.payload(self.options))
        self.assertFalse(
            any(
                p.parts[0] == "apps" or "target" in p.parts or ".git" in p.parts
                for p in files
            )
        )
        self.assertIn(Path("native/transcript/src/bin/snapshot-backend.rs"), files)
        self.assertIn(
            Path("cc-integration/session-snapshot-compact/.claude-plugin/plugin.json"),
            files,
        )
        self.assertIn(Path("src/prompts/extraction_system.txt"), files)
        self.assertTrue((ROOT / ".git").exists() or (ROOT / "LICENSE").is_file())

    def test_build_failure_isolated(self):
        dest = self.release
        source = ROOT / "requirements.txt"
        before = source.read_bytes()
        with self.assertRaisesRegex(ValueError, "复制时"):
            install.build(dest, self.options, {Path("requirements.txt"): "wrong"})
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse((self.home / ".claude").exists())

    def test_dependency_error_names_stage_without_publishing_stderr(self):
        args = ["python", "-I", "-X", "utf8", "-m", "pip", "install", "-r", "input"]
        failed = subprocess.CompletedProcess(
            args, 2, b"", b"private-url UnicodeEncodeError"
        )
        with mock.patch("install.subprocess.run", return_value=failed):
            with self.assertRaisesRegex(
                ValueError, "pip install.*UnicodeEncodeError"
            ) as caught:
                install.checked(args)
        self.assertNotIn("private-url", str(caught.exception))

    def test_different_skill_is_preserved(self):
        dest = self.home / ".codex/skills/continue-session"
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("mine")
        with self.assertRaisesRegex(ValueError, "不覆盖"):
            self.apply()
        self.assertEqual((dest / "SKILL.md").read_text(), "mine")
        self.assertFalse((self.home / ".codex/hooks.json").exists())

    def test_foreign_link(self):
        self.base.mkdir()
        self.symlink(self.base, self.home / ".claude", directory=True)
        self.symlink(self.home, self.base / "memory-palace", directory=True)
        with self.assertRaisesRegex(ValueError, "接管"):
            self.apply()

    def test_shared_skills_are_linked_once(self):
        skills = self.home / ".codex/skills"
        skills.mkdir(parents=True)
        (self.home / ".claude").mkdir()
        self.symlink(skills, self.home / ".claude/skills", directory=True)
        self.apply()
        self.assertEqual(len(layout.links(self.home, self.release, self.options)), 4)
        self.assertTrue((skills / "continue-session").is_symlink())

    def test_first_install_is_idempotent_and_preserves_comments(self):
        cfg = self.home / ".codex/config.toml"
        cfg.parent.mkdir()
        cfg.write_text(
            '# keep\n[features]\nhooks = true\n[mcp_servers.other]\ncommand="other"\n'
        )
        first = self.apply()
        self.assertIn("# keep", cfg.read_text())
        self.assertNotIn("token_budget", layout.load(cfg)["features"])
        self.assertIn("other", layout.load(cfg)["mcp_servers"])
        self.assertEqual(self.apply(), first)
        for path, target in layout.links(self.home, self.release, self.options).items():
            self.assertTrue(path.is_symlink())
            self.assertTrue(path.samefile(target))
        self.assertEqual(config.plan_configs(self.home, self.options), {})

    def test_single_client(self):
        self.options = profile(["claude"])
        self.apply()
        self.assertFalse((self.home / ".codex").exists())
        hooks = layout.load(self.home / ".claude/settings.json")["hooks"]
        self.assertIn(
            "route_session_read.py", hooks["PreToolUse"][0]["hooks"][0]["command"]
        )

    def test_upgrade_and_rollback(self):
        first = self.apply()
        second = self.apply(self.release.with_name("next"))
        config.rollback(self.home, second)
        self.assertEqual(layout.load(self.state), first)
        self.assertTrue((self.home / ".claude/memory-palace").samefile(self.release))
        config.rollback(self.home, first)
        self.assertFalse(os.path.lexists(self.home / ".codex/memory-palace"))
        self.assertTrue(self.release.exists())

    def test_client_updates_survive_rollback(self):
        first = self.apply()
        cfg = self.home / ".claude.json"
        self.write_json(cfg, {**layout.load(cfg), "new_state": 77})
        toml = self.home / ".codex/config.toml"
        toml.write_text(toml.read_text() + "\n[hooks.state.other]\nenabled=true\n")
        config.rollback(self.home, first)
        self.assertEqual(layout.load(cfg), {"new_state": 77})
        self.assertTrue(layout.load(toml)["hooks"]["state"]["other"]["enabled"])

    def test_activation_rollback_only_touches_budget(self):
        self.apply()
        state = self.apply(activate=True)
        cfg = self.home / ".codex/config.toml"
        self.assertTrue(layout.load(cfg)["features"]["token_budget"])
        config.rollback(self.home, state)
        self.assertNotIn("token_budget", layout.load(cfg).get("features", {}))
        self.assertTrue((self.home / ".codex/memory-palace").is_symlink())

    def test_concurrent_write_preserved(self):
        self.release.mkdir(parents=True)
        for target in layout.links(self.home, self.release, self.options).values():
            target.mkdir(exist_ok=True, parents=True)
        changes = config.plan_configs(self.home, self.options, render=True)
        cfg = self.home / ".claude.json"
        self.write_json(cfg, {"concurrent": True})
        with self.assertRaisesRegex(ValueError, "其他进程"):
            config.commit(self.home, self.options, self.release, changes, {})
        self.assertEqual(layout.load(cfg), {"concurrent": True})
        self.assertFalse((self.home / ".codex/hooks.json").exists())
        self.assertFalse(os.path.lexists(self.home / ".codex/memory-palace"))

    def test_conflicts_block_before_write(self):
        cfg = self.home / ".claude.json"
        self.write_json(
            cfg, {"mcpServers": {"memory-palace-recall": {"command": "custom"}}}
        )
        with self.assertRaisesRegex(ValueError, "已注册"):
            self.apply()
        self.assertFalse((self.home / ".codex/hooks.json").exists())

    def test_windows_paths_both_clients(self):
        home = PureWindowsPath("D:/Users/example 用户 O'Brien & Work")
        for client in ("codex", "claude"):
            hooks, server = layout.registration(home, client, self.options)
            self.assertTrue(server["command"].endswith("python.exe"))
            self.assertTrue(server["env"]["MEMORY_SNAPSHOT_BACKEND"].endswith(".exe"))
            self.assertIn("memory-palace", server["command"])
            cmd = hooks["PreCompact"][0]["hooks"][0]
            if client == "claude":
                self.assertEqual(cmd["shell"], "powershell")
                self.assertIn("O''Brien", cmd["command"])
            else:
                self.assertTrue(cmd["command"].startswith('& "D:'))
                self.assertEqual(
                    hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"], 0
                )
        self.assertFalse(
            any(
                "Applications" in str(p)
                for p in layout.links(home, layout.root(home), self.options)
            )
        )

    def test_powershell_reviewed_commands_are_identical(self):
        home = PureWindowsPath("D:/Test/甲 O'Brien & work")
        old, server = layout.registration(home, "codex", self.options, legacy=True)
        desired, current = layout.registration(home, "codex", self.options)
        self.assertEqual(current, server)
        self.assertEqual(
            set(old), {"SessionStart", "SessionEnd", "PreCompact", "UserPromptSubmit"}
        )
        for groups in old.values():
            entry = groups[0]["hooks"][0]
            entry["command"] = "& " + entry["command"]
        self.assertEqual(old, desired)
        data = {"hooks": old}
        before = json.dumps(data)
        config.merge_hooks(data, desired)
        self.assertEqual(json.dumps(data), before)

    def test_powershell_variable_and_backtick_are_literal(self):
        home = PureWindowsPath("D:/Test/$HOME `files")
        groups, server = layout.registration(home, "codex", self.options)
        for entries in groups.values():
            self.assertIn("`$HOME ``files", entries[0]["hooks"][0]["command"])
        self.assertIn("$HOME `files", server["command"])

    def test_only_exact_complete_legacy_group_set_is_repaired(self):
        home = PureWindowsPath("D:/Test")
        old = layout.registration(home, "codex", self.options, legacy=True)[0]
        new = layout.registration(home, "codex", self.options)[0]
        for change in ("custom", "duplicate", "missing"):
            data = json.loads(json.dumps({"hooks": old}))
            groups = data["hooks"]["SessionStart"]
            if change == "custom":
                groups[0]["hooks"][0]["timeout"] += 1
            elif change == "duplicate":
                groups.append(groups[0])
            else:
                groups.pop()
            before = json.dumps(data)
            self.assertFalse(config.repair_legacy_hooks(data, old, new))
            self.assertEqual(before, json.dumps(data))
            with self.assertRaises(ValueError):
                config.merge_hooks(data, new)

    @unittest.skipUnless(os.name == "nt", "Windows upgrade")
    def test_windows_upgrade_from_managed_legacy_and_reviewed_install(self):
        first = self.apply()
        path = self.home / ".codex/hooks.json"
        old = layout.registration(self.home, "codex", self.options, legacy=True)[0]
        other = {"hooks": [{"type": "command", "command": "other.py"}]}
        old["UserPromptSubmit"].insert(0, other)
        self.write_json(path, {"hooks": old})
        before = path.read_bytes()
        self.assertIn(path, config.plan_configs(self.home, self.options))
        self.assertEqual(before, path.read_bytes())
        upgraded = self.apply(self.release.with_name("new"))
        self.assertFalse(upgraded["activated"])
        current = layout.load(path)
        self.assertEqual(current["hooks"]["UserPromptSubmit"][0], other)
        self.assertEqual(config.plan_configs(self.home, self.options), {})
        self.write_json(path, {**current, "keep": True})
        config.rollback(self.home, upgraded)
        self.assertEqual(layout.load(path), {"hooks": old, "keep": True})
        self.assertEqual(layout.load(self.state), first)
        self.write_json(path, current)
        active = self.apply(activate=True)
        reviewed = path.read_bytes()
        upgraded = self.apply(self.release.with_name("final"))
        self.assertTrue(upgraded["activated"])
        self.assertEqual(reviewed, path.read_bytes())
        config.rollback(self.home, upgraded)
        self.assertEqual(layout.load(self.state), active)
        self.assertEqual(reviewed, path.read_bytes())
        self.write_json(path, {"hooks": old})
        with self.assertRaisesRegex(ValueError, "撤回旧激活"):
            self.apply(self.release.with_name("blocked"))
        self.assertEqual(layout.load(path)["hooks"], old)
        self.assertEqual(layout.load(self.state), active)


if __name__ == "__main__":
    unittest.main()
