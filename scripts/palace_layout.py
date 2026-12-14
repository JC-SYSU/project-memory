"""Per-user layout and the registrations derived from it. Standard library only."""

from __future__ import annotations

import json
from pathlib import Path, PureWindowsPath
import shlex
import shutil
import sys

SOURCE = Path(__file__).resolve().parents[1]
ENV_NAMES = tuple(
    "PROJECT_MEMORY_" + n for n in ("BASE_URL", "API_KEY", "MODEL", "REASONING_EFFORT")
)
MOD = "session-snapshot-compact"
CX_HOOK = "codex-session-snapshot-compact-hook"
CC_BUILDER = "claude-session-snapshot-compact"
APP = "记忆宫殿.app"
MCP = {"codex": "memory_palace_recall", "claude": "memory-palace-recall"}


def root(home):
    return home / ".memory-palace-runtime"


def python_at(release):
    return (
        release
        / "venv"
        / (
            "Scripts/python.exe"
            if isinstance(release, PureWindowsPath)
            else "bin/python"
        )
    )


def exe(path, name):
    return path / "bin" / (name + (".exe" if isinstance(path, PureWindowsPath) else ""))


def codex_binary():
    bundled = Path(
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    )
    if sys.platform == "darwin":
        for app in (bundled, Path(str(bundled).replace("ChatGPT.app", "Codex.app"))):
            if app.is_file():
                return str(app)
    return shutil.which("codex")


def detect():
    return bool(codex_binary()), bool(shutil.which("claude"))


def links(home, release, options):
    items = {}
    for client in options["clients"]:
        base = home / ("." + client)
        items[base / "memory-palace"] = release
        if options["skill"]:
            items[base / "skills/continue-session"] = (
                release / "skills/continue-session"
            )
        if client == "claude":
            items[base / "skills" / MOD] = release / "cc-integration" / MOD
    if options["app"]:
        items[home / "Applications/淘记记.app"] = release / APP
    # Some users symlink the two skill roots together.
    distinct = {}
    for link, target in items.items():
        physical = link.parent.resolve() / link.name if isinstance(link, Path) else link
        distinct.setdefault(physical, (link, target))
    return dict(distinct.values())


def windows_codex_command(argv, *, legacy=False):
    """Keep the reviewed PowerShell repair byte-for-byte for ordinary paths."""

    def argument(value):
        if not isinstance(value, PureWindowsPath):
            return value  # fixed interpreter flags only
        text = str(value)
        if any(c in text for c in '\r\n"“”„‟'):
            raise ValueError("Codex PowerShell 路径含不支持的字符")
        if not legacy:
            text = text.replace("`", "``").replace("$", "`$")
        return f'"{text}"'

    return ("" if legacy else "& ") + " ".join(map(argument, argv))


def registration(home, client, options, *, legacy=False):
    # Client commands always traverse the managed link, even on upgrade.
    base = home / ("." + client) / "memory-palace"
    windows = isinstance(base, PureWindowsPath)
    py = python_at(base)
    args = [py, "-X", "utf8", "-B"]
    hooks = {}

    def hook(event, argv, timeout, matcher=None, **extra):
        if windows and client == "claude":
            # PowerShell literal paths, including spaces, apostrophes and non-ASCII.
            extra["shell"] = "powershell"
            command = "& " + " ".join(
                "'" + str(a).replace("'", "''") + "'" for a in argv
            )
        elif windows and client == "codex":
            command = windows_codex_command(argv, legacy=legacy)
        else:
            command = shlex.join(
                [
                    a.as_posix() if isinstance(a, PureWindowsPath) else str(a)
                    for a in argv
                ]
            )
        group = {
            "hooks": [dict(type="command", command=command, timeout=timeout, **extra)]
        }
        if matcher is not None:
            group["matcher"] = matcher
        hooks[event] = [group]

    if client == "codex":
        mcp = [base / "src/memory_palace_recall_mcp_server.py"]
        hook(
            "PreCompact",
            args + [base / "src/codex_precompact_hook_runner.py"],
            30,
            "^(manual|auto)$",
        )
        hook("SessionEnd", args + [base / "src/codex_sessionend_hook_runner.py"], 3)
        hook(
            "UserPromptSubmit",
            args + [base / "src/codex_recall_prompt_hook_runner.py"],
            5,
        )
        hook(
            "SessionStart",
            [exe(base, CX_HOOK)],
            30,
            "^compact$",
            additionalContextLimit=0,
        )
    else:
        cc = base / "cc-integration"
        entry = cc / "cc_windows_entry.py"
        mcp = [entry, "mcp"]
        for event in ("PreCompact", "SessionEnd"):
            hook(event, args + [cc / "cc_capture_hook_runner.py"], 30, "")
        hook("SessionStart", args + [entry, "reminder"], 5)
        if options["route"]:
            hook(
                "PreToolUse",
                args + [cc / "route_session_read.py"],
                5,
                "Bash|Read|Grep|Glob|PowerShell",
            )
    server = dict(
        command=str(py),
        args=list(map(str, args[1:] + mcp)),
        env={
            "MEMORY_RECALL_BRANCH": "snapshot",
            "MEMORY_SNAPSHOT_BACKEND": str(exe(base, "snapshot-backend")),
        },
    )
    if client == "codex":
        server.update(
            env_vars=[*ENV_NAMES, "PROJECT_MEMORY_HEALTH_ROOTS"],
            startup_timeout_sec=30.0,
            tool_timeout_sec=150.0,
        )
    else:
        server.update(type="stdio")
    return hooks, server


def targets(home, client):
    if client == "codex":
        return home / ".codex/hooks.json", home / ".codex/config.toml", "mcp_servers"
    return home / ".claude/settings.json", home / ".claude.json", "mcpServers"


def load(path):
    import tomllib

    if not path.exists():
        return {}
    value = (tomllib.loads if path.suffix == ".toml" else json.loads)(
        path.read_text(encoding="utf-8-sig")
    )
    if not isinstance(value, dict):
        raise ValueError(f"配置顶层必须是对象 {path}")
    return value
