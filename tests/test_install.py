"""Release layout, client configuration merge and isolated installer smoke.

Every test runs against a temporary user directory; nothing touches the real
~/.codex, ~/.claude, ~/.local or /Applications.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import palace_access  # noqa: E402
import palace_check  # noqa: E402
import palace_config as config  # noqa: E402
import palace_layout as layout  # noqa: E402
import install  # noqa: E402
from acceptance import receipt  # noqa: E402

NATIVE = ROOT / "native" / "transcript" / "target" / "release"
MOD_NATIVE = ROOT / "integrations/claude-code/session-snapshot-compact/native"


class _TempHome(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="pm-install-")).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)

    def write_json(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def read_json(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))


def profile(clients=("codex", "claude")):
    return {"clients": list(clients), "app": False, "skill": True, "route": True}


def ensure_target(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.name == "bin" or target.suffix == ".sh" or target.name == layout.CC_WRAPPER:
        target.write_text("#!/bin/sh\n", encoding="utf-8")
        target.chmod(0o755)
    else:
        target.mkdir(parents=True, exist_ok=True)


class RegistrationTests(_TempHome):
    def test_codex_registration_uses_pm_modules(self):
        hooks, server = layout.registration(self.home, "codex", profile())
        self.assertEqual(set(hooks), {"UserPromptSubmit", "SessionStart"})
        prompt = hooks["UserPromptSubmit"][0]["hooks"][0]
        self.assertIn("-m memory_palace.codex_recall_hook", prompt["command"])
        self.assertEqual(prompt["timeout"], 5)
        start = hooks["SessionStart"][0]
        self.assertEqual(start["matcher"], "^compact$")
        self.assertIn(layout.CX_HOOK, start["hooks"][0]["command"])
        self.assertEqual(start["hooks"][0]["additionalContextLimit"], 0)
        blob = json.dumps([hooks, server])
        for retired in ("PreCompact", "SessionEnd", "token_budget", "PROJECT_MEMORY_", "cc-integration"):
            self.assertNotIn(retired, blob)
        self.assertEqual(server["args"][-2:], ["-m", "memory_palace.recall_mcp_server"])
        self.assertEqual(server["env"]["MEMORY_RECALL_BRANCH"], "snapshot")
        self.assertTrue(server["env"]["MEMORY_SNAPSHOT_BACKEND"].endswith("snapshot-backend"))
        self.assertEqual(server["startup_timeout_sec"], 10.0)

    def test_claude_registration_uses_current_components(self):
        hooks, server = layout.registration(self.home, "claude", profile())
        self.assertEqual(set(hooks), {"SessionStart", "PreToolUse"})
        self.assertIn(
            "palace-session-reminder.sh",
            hooks["SessionStart"][0]["hooks"][0]["command"],
        )
        route = hooks["PreToolUse"][0]
        self.assertEqual(route["matcher"], "Bash|Read|Grep|Glob")
        self.assertIn("route-session-read.sh", route["hooks"][0]["command"])
        self.assertEqual(server["type"], "stdio")
        self.assertTrue(server["command"].endswith("/.local/bin/" + layout.CC_WRAPPER))
        self.assertEqual(server["args"], [])
        blob = json.dumps([hooks, server])
        for retired in ("PreCompact", "SessionEnd", "cc_capture", "memory_palace_recall_mcp_server.py"):
            self.assertNotIn(retired, blob)

    def test_optional_route_and_skill_flags(self):
        options = dict(profile(["claude"]), route=False, skill=False)
        hooks, _ = layout.registration(self.home, "claude", options)
        self.assertEqual(set(hooks), {"SessionStart"})
        links = layout.links(self.home, self.home / "release", options)
        names = {link.name for link in links}
        self.assertNotIn("continue-session", names)
        self.assertNotIn("route-session-read.sh", names)

    def test_rendered_reminder_hook_uses_installed_path(self):
        source = (ROOT / layout.HOOKS_SOURCE / "palace-session-reminder.sh").read_text(
            encoding="utf-8"
        )
        rendered = layout.render_reminder_hook(source)
        self.assertIn(
            'reminder="${HOME}/.claude/memory-palace/src/memory_palace/recall_common.py"',
            rendered,
        )
        self.assertNotIn("/Users/", rendered)
        with self.assertRaisesRegex(ValueError, "reminder="):
            layout.render_reminder_hook("#!/bin/sh\necho hi\n")

    def test_rendered_wrapper_binds_project_dir_and_module(self):
        wrapper = layout.render_wrapper()
        self.assertIn('cd "${CLAUDE_PROJECT_DIR:-$PWD}"', wrapper)
        self.assertIn("-m memory_palace.recall_mcp_server", wrapper)
        self.assertIn("MEMORY_SNAPSHOT_BACKEND", wrapper)
        self.assertIn("${HOME}/.claude/memory-palace/venv/bin/python", wrapper)


class PayloadTests(_TempHome):
    def test_payload_is_adapted_and_excludes_retired_or_local_state(self):
        files = dict(install.payload(dict(profile(), app=True)))
        self.assertIn(Path("src/memory_palace/recall_mcp_server.py"), files)
        self.assertIn(Path("src/memory_palace_recall_mcp_server.py"), files)
        self.assertIn(Path("scripts/install.py"), files)
        self.assertIn(Path("native/transcript/src/bin/snapshot-backend.rs"), files)
        self.assertIn(
            Path("integrations/claude-code/session-snapshot-compact/.claude-plugin/plugin.json"),
            files,
        )
        self.assertIn(Path("integrations/claude-code/hooks/palace-session-reminder.sh"), files)
        self.assertIn(Path("templates/codex/hooks.example.json"), files)
        self.assertIn(Path("templates/claude/settings.hooks.example.json"), files)
        self.assertIn(Path("skills/continue-session/SKILL.md"), files)
        self.assertIn(Path("apps/MemoryPalaceReader/build.sh"), files)
        self.assertIn(Path("apps/MemoryPalaceReader/Rendering/reader.js"), files)
        self.assertIn(Path("apps/MemoryPalaceReader/ClientIcons/Claude.jpg"), files)
        for path in files:
            self.assertNotIn(path.parts[0], ("target", ".git"))
            text = str(path)
            for retired in (
                "cc-integration",
                "NativeTranscript",
                "extraction",
                "worker",
                "prompts/",
                "upstream",
                "windows",
                "backfill",
            ):
                self.assertNotIn(retired, text)
        self.assertFalse(any("target" in p.parts for p in files))

    def test_gui_payload_skipped_without_app(self):
        files = dict(install.payload(profile()))
        self.assertFalse(any(p.parts[0] == "apps" for p in files))

    def test_claude_payload_only_with_claude(self):
        codex_only = dict(install.payload(profile(["codex"])))
        self.assertFalse(any(str(p).startswith("integrations/claude-code") for p in codex_only))
        both = dict(install.payload(profile()))
        self.assertTrue(
            any(str(p).startswith("integrations/claude-code") for p in both)
        )


class MergeAndRollbackTests(_TempHome):
    def setUp(self):
        super().setUp()
        self.options = profile()
        self.base = layout.root(self.home)
        self.base.mkdir(mode=0o700)
        self.release = self.base / "releases/first"
        self.state = self.base / "installed.json"

    def apply(self, release=None, *, activate=False):
        dest = release or self.release
        for target in layout.links(self.home, dest, self.options).values():
            ensure_target(target)
        changes = config.plan_configs(self.home, self.options, render=True)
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
        self.assertEqual(layout.root(self.home), self.home / ".memory-palace-runtime")
        self.assertEqual(self.base.parent, self.home)
        self.assertNotIn(self.base.name, (".codex", ".claude"))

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
        server = layout.load(cfg)["mcp_servers"]["memory_palace_recall"]
        self.assertEqual(server["args"][-2:], ["-m", "memory_palace.recall_mcp_server"])
        self.assertEqual(self.apply(), first)
        for path, target in layout.links(self.home, self.release, self.options).items():
            self.assertTrue(path.is_symlink())
            self.assertTrue(path.samefile(target))
        self.assertEqual(config.plan_configs(self.home, self.options), {})

    def test_single_client_claude_only(self):
        self.options = profile(["claude"])
        self.apply()
        self.assertFalse((self.home / ".codex").exists())
        settings = layout.load(self.home / ".claude/settings.json")
        self.assertIn("SessionStart", settings["hooks"])
        self.assertIn("route-session-read.sh", settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        claude_json = layout.load(self.home / ".claude.json")
        self.assertEqual(
            claude_json["mcpServers"]["memory-palace-recall"]["command"],
            str(self.home / ".local/bin" / layout.CC_WRAPPER),
        )
        self.assertTrue((self.home / ".claude/skills" / layout.MOD).is_symlink())
        self.assertTrue((self.home / ".claude/hooks/bin" / layout.CC_BUILDER).is_symlink())

    def test_single_client_codex_only(self):
        self.options = profile(["codex"])
        self.apply()
        self.assertFalse((self.home / ".claude").exists())
        hooks = layout.load(self.home / ".codex/hooks.json")["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit", "SessionStart"})
        cfg = layout.load(self.home / ".codex/config.toml")
        self.assertNotIn("token_budget", cfg.get("features", {}))
        self.assertIn("memory_palace_recall", cfg["mcp_servers"])
        self.assertTrue((self.home / ".codex/hooks/bin" / layout.CX_HOOK).is_symlink())

    def test_upgrade_and_rollback(self):
        first = self.apply()
        second = self.apply(self.release.with_name("next"))
        config.rollback(self.home, second)
        self.assertEqual(layout.load(self.state), first)
        self.assertTrue((self.home / ".codex/memory-palace").samefile(self.release))
        self.assertTrue(
            (self.home / ".claude/hooks/bin" / layout.CC_BUILDER).samefile(
                self.release / "bin" / layout.CC_BUILDER
            )
        )
        config.rollback(self.home, first)
        self.assertFalse(self.state.exists())
        self.assertFalse(os.path.lexists(self.home / ".codex/memory-palace"))
        self.assertFalse(os.path.lexists(self.home / ".claude.json"))
        self.assertTrue(self.release.exists())

    def test_activation_only_toggles_state(self):
        first = self.apply()
        state = self.apply(activate=True)
        self.assertTrue(state["activated"])
        config.rollback(self.home, state)
        self.assertEqual(layout.load(self.state), first)
        self.assertNotIn("token_budget", layout.load(self.home / ".codex/config.toml").get("features", {}))

    def test_client_updates_survive_rollback(self):
        first = self.apply()
        cfg = self.home / ".claude.json"
        self.write_json(cfg, {**layout.load(cfg), "new_state": 77})
        toml = self.home / ".codex/config.toml"
        toml.write_text(toml.read_text() + "\n[hooks.state.other]\nenabled=true\n")
        config.rollback(self.home, first)
        self.assertEqual(layout.load(cfg), {"new_state": 77})
        self.assertTrue(layout.load(toml)["hooks"]["state"]["other"]["enabled"])

    def test_concurrent_write_preserved(self):
        for target in layout.links(self.home, self.release, self.options).values():
            ensure_target(target)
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

    def test_different_skill_is_preserved(self):
        dest = self.home / ".codex/skills/continue-session"
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("mine")
        with self.assertRaisesRegex(ValueError, "不覆盖"):
            self.apply()
        self.assertEqual((dest / "SKILL.md").read_text(), "mine")
        self.assertFalse((self.home / ".codex/hooks.json").exists())

    def test_foreign_link_not_taken_over(self):
        self.base.mkdir(mode=0o700, exist_ok=True)
        (self.home / ".codex").mkdir()
        foreign = self.home / "foreign"
        foreign.mkdir()
        os.symlink(foreign, self.home / ".codex/memory-palace")
        with self.assertRaisesRegex(ValueError, "接管"):
            self.apply()

    def test_shared_skills_are_linked_once(self):
        skills = self.home / ".codex/skills"
        skills.mkdir(parents=True)
        (self.home / ".claude").mkdir()
        os.symlink(skills, self.home / ".claude/skills")
        self.apply()
        links = layout.links(self.home, self.release, self.options)
        self.assertEqual(len([p for p in links if p.name == "continue-session"]), 1)
        self.assertTrue((skills / "continue-session").is_symlink())
        self.assertTrue((skills / layout.MOD).is_symlink())
        self.assertTrue((self.home / ".claude/skills/continue-session").samefile(
            self.release / "skills/continue-session"
        ))

    def test_existing_same_rule_is_accepted_but_different_rule_conflicts(self):
        path = self.home / ".claude/settings.json"
        hooks, _ = layout.registration(self.home, "claude", self.options)
        self.write_json(path, {"hooks": hooks})
        self.apply()
        settings = layout.load(path)
        self.assertEqual(
            len(settings["hooks"]["SessionStart"]),
            1,
        )
        # A legacy pmp-style reminder entry with the same rule name is a conflict.
        bad = self.home / ".claude/settings.json"
        self.write_json(
            bad,
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "/old/cc_session_start_reminder.zsh",
                                }
                            ]
                        }
                    ]
                }
            },
        )
        with self.assertRaisesRegex(ValueError, "不同的宫殿规则"):
            config.plan_configs(self.home, self.options)


class BuildFailureTests(_TempHome):
    def test_build_failure_isolated(self):
        options = profile()
        dest = self.home / "release"
        source = ROOT / "pyproject.toml"
        before = source.read_bytes()
        with self.assertRaisesRegex(ValueError, "复制时"):
            install.build(dest, options, {Path("pyproject.toml"): "wrong"})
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

    def test_installer_dependencies_include_runtime_and_tomlkit(self):
        release = self.home / "release"
        release.mkdir()
        (release / "pyproject.toml").write_text(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        deps = install.installer_dependencies(release)
        self.assertTrue(any(d.startswith("mcp") for d in deps))
        self.assertTrue(any(d.startswith("tomlkit") for d in deps))


class RuntimeAndReceiptTests(_TempHome):
    def test_check_runtime_prepares_private_directories(self):
        options = profile()
        palace_access.check_runtime(self.home, options, prepare=True)
        for path in palace_access.runtime_dirs(self.home, options):
            self.assertTrue(path.is_dir(), path)
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        palace_access.check_runtime(self.home, options, prepare=False)

    def test_receipts_use_client_snapshot_paths(self):
        marker = self.home / "marker"
        marker.write_text("x", encoding="utf-8")
        log = self.home / ".codex/session-snapshots/hook-log.jsonl"
        log.parent.mkdir(parents=True)
        snap = log.parent / "s1" / "snapshot.md"
        snap.parent.mkdir()
        snap.write_text("snapshot", encoding="utf-8")
        log.write_text(
            json.dumps(
                {
                    "ts": "2099-01-01T00:00:00+00:00",
                    "status": "injected",
                    "rows": 2,
                    "chars": 10,
                    "budget": 100,
                    "path": str(snap),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertTrue(receipt(self.home, "codex", 0))
        self.assertFalse(receipt(self.home, "codex", 10**12))
        cc_dir = self.home / ".claude/session-snapshots/s1"
        cc_dir.mkdir(parents=True)
        snapshot = cc_dir / "snapshot-1.md"
        snapshot.write_text("snapshot", encoding="utf-8")
        (cc_dir / "last-compaction.json").write_text(
            json.dumps(
                {
                    "trigger": "manual",
                    "messages": 2,
                    "paths": [str(snapshot)],
                }
            ),
            encoding="utf-8",
        )
        self.assertTrue(receipt(self.home, "claude", 0))


class MainTests(_TempHome):
    def fake_clients(self, *names: str) -> str:
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for name in names:
            stub = bin_dir / name
            stub.write_text("#!/bin/sh\nexit 0\n")
            stub.chmod(0o755)
        return str(bin_dir)

    def clean_env(self):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("CODEX_", "CLAUDE_", "PROJECT_MEMORY_", "ANTHROPIC_", "OPENAI_"))
            and k not in ("PYTHONPATH", "MEMORY_SNAPSHOT_BACKEND", "MEMORY_RECALL_BRANCH")
        }
        env.update(HOME=str(self.home), PYTHONUTF8="1")
        return env

    def snapshot(self) -> list[str]:
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))

    def test_dry_run_writes_nothing_and_shows_new_location(self):
        env = self.clean_env()
        env["PATH"] = self.fake_clients("codex", "claude") + ":" + env.get("PATH", "")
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
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".codex").exists())

    def test_no_client_stops(self):
        with (
            mock.patch.object(install, "detect", return_value=(False, False)),
            mock.patch("pathlib.Path.home", return_value=self.home),
            mock.patch.object(sys, "argv", ["install"]),
        ):
            with self.assertRaisesRegex(ValueError, "未检测"):
                install.main()

    def test_windows_is_rejected_explicitly(self):
        with (
            mock.patch.object(install.os, "name", "nt"),
            mock.patch.object(sys, "argv", ["install"]),
        ):
            with self.assertRaisesRegex(ValueError, "Windows"):
                install.main()


class IsolatedApplySmokeTests(_TempHome):
    def setUp(self):
        super().setUp()
        self.builder_bin = self._builder_binary()
        if not (NATIVE / "snapshot-backend").is_file() or not (
            NATIVE / layout.CX_HOOK
        ).is_file():
            self.skipTest("native/transcript release binaries are not built")

    def _builder_binary(self) -> Path:
        built = MOD_NATIVE / "target/release" / layout.CC_BUILDER
        if built.is_file():
            return built
        if not shutil.which("cargo"):
            self.skipTest("cargo not found and Claude builder is not built")
        temp = Path(tempfile.mkdtemp(prefix="pm-builder-"))
        self.addCleanup(shutil.rmtree, temp, True)
        subprocess.run(
            [
                "cargo",
                "build",
                "--locked",
                "--release",
                "--target-dir",
                str(temp),
                "--manifest-path",
                str(MOD_NATIVE / "Cargo.toml"),
            ],
            check=True,
            capture_output=True,
        )
        return temp / "release" / layout.CC_BUILDER

    def _fake_build(self, release, options, files):
        release.mkdir(mode=0o700, parents=True)
        for rel, expected in files.items():
            dst = release / rel
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dst)
            if rel.suffix == ".sh":
                dst.chmod(0o755)
        install.render_aux(release, options)
        subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-m", "venv", str(release / "venv")],
            check=True,
            capture_output=True,
        )
        packages = Path(install.purelib(layout.python_at(release)))
        (packages / "deps.pth").write_text(
            str(Path(install.purelib(sys.executable))) + "\n", encoding="utf-8"
        )
        (packages / "memory_palace_release.pth").write_text(
            str(release / "src") + "\n", encoding="utf-8"
        )
        bindir = release / "bin"
        bindir.mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(NATIVE / "snapshot-backend", bindir / "snapshot-backend")
        shutil.copy2(NATIVE / layout.CX_HOOK, bindir / layout.CX_HOOK)
        shutil.copy2(self.builder_bin, bindir / layout.CC_BUILDER)
        install.activate_python(release)
        from palace_check import smoke

        smoke(release, options)
        config.atomic(release / "ready.json", config.dump({str(k): v for k, v in files.items()}))

    def _run_main(self, argv, bin_dir, patch_build=True):
        env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "PYTHONUTF8": "1",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        }
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("pathlib.Path.home", return_value=self.home),
            mock.patch.object(sys, "argv", ["scripts/install.py", *argv]),
            mock.patch.object(palace_check, "codex_binary", return_value=str(Path(bin_dir) / "codex")),
        ):
            if patch_build:
                with mock.patch.object(install, "build", self._fake_build):
                    return install.main()
            return install.main()

    def test_isolated_apply_is_idempotent_and_rolls_back(self):
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for name in ("codex", "claude"):
            stub = bin_dir / name
            stub.write_text("#!/bin/sh\nexit 0\n")
            stub.chmod(0o755)
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        args = ["--apply", "--client", "both", "--no-app"]

        status = self._run_main(args, bin_dir)
        self.assertEqual(status, 0)
        base = layout.root(self.home)
        installed = base / "installed.json"
        first_bytes = installed.read_bytes()
        state = json.loads(first_bytes)
        release = base / state["release"]
        self.assertTrue(release.is_dir())
        self.assertTrue((release / "ready.json").is_file())
        self.assertFalse(state["activated"])
        self.assertTrue((self.home / ".codex/memory-palace").samefile(release))
        self.assertTrue((self.home / ".claude/memory-palace").samefile(release))
        self.assertTrue((self.home / ".claude/skills" / layout.MOD).is_symlink())
        self.assertTrue((self.home / ".claude/hooks/bin" / layout.CC_BUILDER).is_symlink())
        self.assertTrue((self.home / ".codex/hooks/bin" / layout.CX_HOOK).is_symlink())
        self.assertTrue((self.home / ".local/bin" / layout.CC_WRAPPER).is_symlink())
        self.assertTrue(
            (self.home / ".claude/hooks/palace-session-reminder.sh").is_file()
        )
        hooks = layout.load(self.home / ".codex/hooks.json")["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit", "SessionStart"})
        settings = layout.load(self.home / ".claude/settings.json")["hooks"]
        self.assertEqual(set(settings), {"SessionStart", "PreToolUse"})
        self.assertIn(
            "memory_palace_recall",
            layout.load(self.home / ".codex/config.toml")["mcp_servers"],
        )
        self.assertIn(
            "memory-palace-recall",
            layout.load(self.home / ".claude.json")["mcpServers"],
        )

        # Repeated apply: no rebuild, no config change, same installed.json.
        self.assertEqual(self._run_main(args, bin_dir, patch_build=False), 0)
        self.assertEqual(installed.read_bytes(), first_bytes)

        # --check reports pending client verification (exit 2).
        self.assertEqual(self._run_main(["--check"], bin_dir, patch_build=False), 2)

        # Activation refuses without trusted Codex hooks.
        with self.assertRaisesRegex(ValueError, "hooks"):
            self._run_main(["--activate-codex"], bin_dir, patch_build=False)
        self.assertFalse(json.loads(installed.read_bytes())["activated"])

        # Rollback removes registration and links, keeps the release directory.
        self.assertEqual(self._run_main(["--rollback"], bin_dir, patch_build=False), 0)
        self.assertFalse(installed.exists())
        self.assertFalse(os.path.lexists(self.home / ".codex/memory-palace"))
        self.assertFalse(os.path.lexists(self.home / ".claude/memory-palace"))
        self.assertFalse(os.path.lexists(self.home / ".claude/skills" / layout.MOD))
        self.assertFalse((self.home / ".codex/hooks.json").exists())
        self.assertFalse((self.home / ".claude.json").exists())
        self.assertTrue(release.is_dir())


if __name__ == "__main__":
    unittest.main()
