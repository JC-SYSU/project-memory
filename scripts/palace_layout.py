"""Per-user release layout and client registrations (POSIX only, stdlib only).

The release store lives outside the client directories in
~/.memory-palace-runtime/releases/<id>.  Client configuration points at stable
paths under the home directory (the per-client ``memory-palace`` symlink, the
installed hook binaries and the Claude Code wrapper), so an upgrade only
switches links and never has to rewrite the registered command text.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
MOD = "session-snapshot-compact"
MOD_SOURCE = "integrations/claude-code/session-snapshot-compact"
HOOKS_SOURCE = "integrations/claude-code/hooks"
CX_HOOK = "codex-session-snapshot-compact-hook"
CC_BUILDER = "claude-session-snapshot-compact"
SNAPSHOT_BACKEND = "snapshot-backend"
CC_WRAPPER = "cc-memory-palace-recall"
APP = "记忆宫殿.app"
MCP = {"codex": "memory_palace_recall", "claude": "memory-palace-recall"}


def root(home):
    return home / ".memory-palace-runtime"


def python_at(release):
    return release / "venv" / "bin" / "python"


def exe(path, name):
    return path / "bin" / name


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


def render_wrapper():
    """Claude Code MCP wrapper: bind the server cwd to the project first.

    It traverses the stable ``~/.claude/memory-palace`` link so the wrapper
    text does not change between releases.
    """
    return (
        "#!/bin/sh\n"
        "set -eu\n"
        'cd "${CLAUDE_PROJECT_DIR:-$PWD}" || exit 1\n'
        "export MEMORY_RECALL_BRANCH=snapshot\n"
        'export MEMORY_SNAPSHOT_BACKEND="${HOME}/.claude/memory-palace/bin/'
        + SNAPSHOT_BACKEND
        + '"\n'
        'exec "${HOME}/.claude/memory-palace/venv/bin/python" -B -m '
        "memory_palace.recall_mcp_server\n"
    )


def render_reminder_hook(source_text):
    """Point the SessionStart reminder at the installed release's reminder text.

    The source hook resolves ``recall_common.py`` with an absolute development
    path; the installed copy resolves it through the per-user link instead.
    """
    replacement = (
        'reminder="${HOME}/.claude/memory-palace/src/memory_palace/recall_common.py"'
    )
    rendered, count = re.subn(
        r"^reminder=.*$", replacement, source_text, count=1, flags=re.MULTILINE
    )
    if count != 1:
        raise ValueError("提醒 hook 源码缺少 reminder= 行，无法生成安装副本")
    return rendered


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
            items[base / "skills" / MOD] = release / MOD_SOURCE
            items[base / "hooks/palace-session-reminder.sh"] = (
                release / "generated/palace-session-reminder.sh"
            )
            if options["route"]:
                items[base / "hooks/route-session-read.sh"] = (
                    release / HOOKS_SOURCE / "route-session-read.sh"
                )
            items[base / "hooks/bin" / CC_BUILDER] = exe(release, CC_BUILDER)
            items[home / ".local/bin" / CC_WRAPPER] = exe(release, CC_WRAPPER)
        if client == "codex":
            items[base / "hooks/bin" / CX_HOOK] = exe(release, CX_HOOK)
    if options["app"]:
        items[home / "Applications" / APP] = release / APP
    # Some users symlink the two skill roots together.
    distinct = {}
    for link, target in items.items():
        physical = link.parent.resolve() / link.name if isinstance(link, Path) else link
        distinct.setdefault(physical, (link, target))
    return dict(distinct.values())


def registration(home, client, options):
    # Client commands always traverse the managed link, even on upgrade.
    base = home / ("." + client) / "memory-palace"
    py = python_at(base)
    args = [py, "-X", "utf8", "-B"]
    hooks = {}

    def hook(event, argv, timeout, matcher=None, **extra):
        command = shlex.join(str(a) for a in argv)
        group = {
            "hooks": [dict(type="command", command=command, timeout=timeout, **extra)]
        }
        if matcher is not None:
            group["matcher"] = matcher
        hooks[event] = [group]

    if client == "codex":
        hook(
            "UserPromptSubmit",
            args + ["-m", "memory_palace.codex_recall_hook"],
            5,
        )
        hook(
            "SessionStart",
            [home / ".codex/hooks/bin" / CX_HOOK],
            30,
            "^compact$",
            additionalContextLimit=0,
        )
        server = dict(
            command=str(py),
            args=list(map(str, args[1:] + ["-m", "memory_palace.recall_mcp_server"])),
            env={
                "MEMORY_RECALL_BRANCH": "snapshot",
                "MEMORY_SNAPSHOT_BACKEND": str(
                    exe(home / ".codex/memory-palace", SNAPSHOT_BACKEND)
                ),
            },
            startup_timeout_sec=10.0,
            tool_timeout_sec=30.0,
        )
    else:
        hook(
            "SessionStart",
            [home / ".claude/hooks/palace-session-reminder.sh"],
            5,
        )
        if options["route"]:
            hook(
                "PreToolUse",
                [home / ".claude/hooks/route-session-read.sh"],
                5,
                "Bash|Read|Grep|Glob",
            )
        server = dict(
            type="stdio",
            command=str(home / ".local/bin" / CC_WRAPPER),
            args=[],
            env={},
        )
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
