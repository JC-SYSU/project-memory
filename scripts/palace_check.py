"""Local acceptance using disposable fixtures and the installed clients' entry points."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from palace_layout import (
    APP,
    CC_BUILDER,
    CC_WRAPPER,
    CX_HOOK,
    MOD,
    SNAPSHOT_BACKEND,
    codex_binary,
    exe,
    links,
    load,
    python_at,
    registration,
    root,
)
from palace_config import plan_configs, validate_links


def require(condition, error):
    if not condition:
        raise ValueError(error)


def require_trust(home, options):
    binary = codex_binary()
    require(binary, "找不到 Codex。请先安装 CLI 或选择 Desktop 自带程序")
    flags = subprocess.run(
        [binary, "features", "list"], capture_output=True, timeout=20, cwd=home
    )
    require(
        any(
            line.startswith(b"hooks ")
            and b"removed" not in line
            and b"false" not in line
            for line in flags.stdout.splitlines()
        ),
        "此版本未提供 hooks 功能，请核对 Codex 版本",
    )
    # Read the client's own assessment. Never create or infer trust hashes.
    child = subprocess.Popen(
        [binary, "app-server", "--stdio"],
        cwd=home,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    timer = threading.Timer(25, child.kill)
    timer.start()
    try:

        def send(method, params, number=None):
            packet = dict(jsonrpc="2.0", method=method, params=params)
            if number is not None:
                packet["id"] = number
            child.stdin.write((json.dumps(packet) + "\n").encode())
            child.stdin.flush()
            if number is not None:
                for message in child.stdout:
                    result = json.loads(message)
                    if result.get("id") == number and "result" in result:
                        return result["result"]
                    if result.get("id") == number and "error" in result:
                        break
                raise ValueError("Codex 未返回 hooks/list，请核对版本与信任状态")

        send(
            "initialize",
            {
                "clientInfo": {"name": "palace_check", "version": "1.0"},
                "capabilities": {"experimentalApi": True},
            },
            1,
        )
        send("initialized", {})
        listed = send("hooks/list", {"cwds": [str(home)]}, 2)
        valid = {
            (h["eventName"], h["command"])
            for row in listed["data"]
            for h in row["hooks"]
            if h.get("enabled")
            and h.get("trustStatus") in ("trusted", "managed")
            and Path(h.get("sourcePath") or "") == home / ".codex/hooks.json"
            and "command" in h
        }
        for name, groups in registration(home, "codex", options)[0].items():
            require(
                (name[0].lower() + name[1:], groups[0]["hooks"][0]["command"]) in valid,
                f"Codex 尚未确认 {name} 已启用且受信",
            )
    finally:
        timer.cancel()
        child.stdin.close()
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=5)
        child.stdout.close()


def smoke(release, options):
    script = release / "scripts/palace_check.py"
    if not script.is_file():
        script = Path(__file__).resolve()
    proc = subprocess.run(
        [
            python_at(release),
            "-I",
            "-B",
            "-X",
            "utf8",
            script,
            json.dumps(options),
            release,
        ],
        cwd=release,
        capture_output=True,
        timeout=100,
    )
    if proc.returncode:
        # Only known stage names leave the test process.
        steps = [
            s
            for s in proc.stdout.decode(errors="ignore").splitlines()
            if s
            in (
                "imports",
                "backend",
                "codex",
                "claude",
                "mcp-codex",
                "mcp-claude",
                "export-codex",
                "export-claude",
            )
        ]
        detail = proc.stderr.decode(errors="ignore").strip().splitlines()
        reason = detail[-1][:200] if detail else ""
        raise ValueError(
            "隔离验收失败，阶段 "
            + (steps[-1] if steps else "启动 Python")
            + "。检查 Python 依赖、FTS5、Rust 构建和路径。"
            + (f" {reason}" if reason else "")
        )
    print(
        "[OK] 临时会话 → Rust 快照 → MCP 召回、会话列表、安装器 Markdown 导出读回、"
        "Codex 压缩 hook 与 Claude Code 压缩 builder"
    )


def _write_codex_session(home, project, sid, marker):
    path = home / ".codex" / "sessions" / "2026" / "12" / "30" / (
        f"rollout-2026-12-30T09-10-00-{sid}.jsonl"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [
        {
            "timestamp": "2026-12-30T09:10:00Z",
            "type": "session_meta",
            "payload": {"id": sid, "cwd": str(project), "source": "cli"},
        },
        {
            "timestamp": "2026-12-30T09:10:01Z",
            "type": "event_msg",
            "ordinal": 1,
            "payload": {"type": "user_message", "message": "合成检查 " + marker},
        },
        {
            "timestamp": "2026-12-30T09:10:02Z",
            "type": "response_item",
            "ordinal": 2,
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "已记录 " + marker}],
            },
        },
    ]
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )
    return path


async def fixture(release, options, home):
    print("imports", flush=True)
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    sys.path.insert(0, str(release / "src"))
    import memory_palace.codex_recall_hook  # noqa: F401
    import memory_palace.recall_mcp_server  # noqa: F401
    import memory_palace.sessions_cli  # noqa: F401

    project = home / "项目 with spaces"
    project.mkdir()
    sid = str(uuid.uuid4())
    marker = "palacetest" + uuid.uuid4().hex
    _write_codex_session(home, project, sid, marker)

    # The smoke HOME has no installed links yet; point the stable paths at the
    # freshly built release so the registered commands run exactly as installed.
    for client in options["clients"]:
        link = home / ("." + client) / "memory-palace"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(release, target_is_directory=True)
    if "claude" in options["clients"]:
        wrapper = home / ".local/bin" / CC_WRAPPER
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.symlink_to(exe(release, CC_WRAPPER))

    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "PATH",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
        )
    }
    exports = home / "exports"
    env.update(
        HOME=str(home),
        CLAUDE_PROJECT_DIR=str(project),
        PYTHONUTF8="1",
        MEMORY_SNAPSHOT_BACKEND=str(exe(release, SNAPSHOT_BACKEND)),
        MEMORY_PALACE_EXPORT_DIR=str(exports),
        MEMORY_PALACE_DIAG_DIR=str(home / "diag-logs"),
    )

    def call(args, payload=None):
        raw = subprocess.check_output(
            args,
            cwd=project,
            env=env,
            timeout=35,
            input=json.dumps(payload).encode() if payload else None,
        )
        return json.loads(raw)

    print("backend", flush=True)
    backend = exe(release, SNAPSHOT_BACKEND)
    ticket = call([str(backend), "refresh", str(home), str(project)])
    require(
        ticket["status"] == "ready"
        and any(s["id"] == sid and s["state"] == "ready" for s in ticket["sessions"]),
        "refresh",
    )
    require(
        Path(ticket["database"]) == home / "Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite",
        "wrong database",
    )
    for client in options["clients"]:
        print(client, flush=True)
        if client == "codex":
            data = call(
                [str(exe(release, CX_HOOK))],
                dict(source="compact", cwd=str(project), session_id=sid),
            )
            require(
                marker in data["hookSpecificOutput"]["additionalContext"],
                "Codex injection",
            )
        else:
            mod = release / "integrations/claude-code" / MOD
            require(
                load(mod / ".claude-plugin/plugin.json")["name"] == MOD
                and (mod / "hooks/register.js").is_file(),
                "mod",
            )
            inbox = home / ".claude/session-snapshots/.inbox/1700000000000-probe"
            inbox.mkdir(parents=True)
            (inbox / "part-000.json").write_text(
                json.dumps(
                    dict(
                        home=str(home),
                        session_id=sid,
                        trigger="manual",
                        messages=[dict(role="user", text=marker, toolUses=[])],
                    )
                ),
                encoding="utf-8",
            )
            require(
                marker in call([str(exe(release, CC_BUILDER)), str(inbox)])["messages"][0]["text"],
                "Claude injection",
            )
        print("mcp-" + client, flush=True)
        _, server = registration(home, client, options)
        params = StdioServerParameters(
            command=server["command"],
            args=list(map(str, server["args"])),
            cwd=str(project),
            env={**env, **{k: str(v) for k, v in server.get("env", {}).items()}},
        )
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                require(
                    {
                        "memory_recall",
                        "memory_list_sessions",
                        "memory_read_session",
                        "memory_search_slices",
                        "memory_read_slice",
                    }
                    <= tools,
                    "contract",
                )
                result = await session.call_tool(
                    "memory_recall",
                    {"query_groups": [marker, "合成检查", "已记录", "记录"]},
                )
                require(
                    not result.isError
                    and any(
                        marker in row["summary"]
                        for row in result.structuredContent["results"]
                    ),
                    "recall",
                )
                print("export-" + client, flush=True)
                listing = await session.call_tool("memory_list_sessions", {})
                require(
                    not listing.isError
                    and any(
                        item["session_id"] == sid and item["available"]
                        for item in listing.structuredContent["sessions"]
                    ),
                    "session list",
                )
                exported = await session.call_tool(
                    "memory_read_session", {"session_id": sid}
                )
                require(not exported.isError, "session export")
                report = exported.structuredContent
                require(
                    report["status"] == "exported"
                    and report["session"]["session_id"] == sid,
                    "session identity",
                )
                path = Path(report["path"])
                require(
                    path.resolve().parent == exports.resolve()
                    and path.suffix == ".md"
                    and marker in path.read_text(encoding="utf-8"),
                    "installer read back synthetic export",
                )


def doctor(home, release, options, *, run_smoke=True, defer_claude_receipt=False):
    from palace_access import check_runtime

    check_runtime(home, options, prepare=True, installed_release=release)
    desired = links(home, release, options)
    validate_links(home, desired, desired)
    for link, target in desired.items():
        require(link.exists() and link.samefile(target), f"软链损坏 {link}")
    require(not plan_configs(home, options), "客户端注册与预期不符，请再次预览安装")
    if options["skill"]:
        require(
            (release / "skills/continue-session/SKILL.md").is_file(),
            "continue-session 缺失",
        )
    if "codex" in options["clients"]:
        require(
            exe(release, CX_HOOK).is_file() and os.access(exe(release, CX_HOOK), os.X_OK),
            "Codex 压缩 hook 二进制缺失",
        )
    if "claude" in options["clients"]:
        require(
            exe(release, CC_BUILDER).is_file()
            and os.access(exe(release, CC_BUILDER), os.X_OK),
            "Claude Code 压缩 builder 缺失",
        )
        require(
            (release / "integrations/claude-code" / MOD / "hooks/register.js").is_file(),
            "Claude Code 压缩 mod 缺失",
        )
    print("[OK] 软链、配置、MCP 入口", release)
    if options["app"]:
        subprocess.run(
            ["codesign", "--verify", "--strict", "--deep", release / APP], check=True
        )
        print("[OK] 记忆宫殿签名。打开 ~/Applications/记忆宫殿.app，检查项目和会话列表。")
    if run_smoke:
        smoke(release, options)
    pending = []
    state = load(root(home) / "installed.json")
    if "codex" in options["clients"]:
        try:
            require_trust(home, options)
            print("[OK] Codex 已报告宫殿 hooks 受信")
        except (OSError, ValueError, subprocess.SubprocessError, KeyError) as error:
            pending.append(
                str(error)
                + "。在 Codex 输入 /hooks 或打开设置 → Hooks。逐项核对 memory-palace 路径下的 UserPromptSubmit 与 SessionStart，信任并启用，重新运行 --check。"
            )
        if not state.get("activated"):
            pending.append(
                "完成信任后执行 python3 scripts/install.py --activate-codex，再重启客户端。"
            )
        else:
            print("[OK] Codex 激活已记录")
    if "claude" in options["clients"]:
        cli = shutil.which("claude")
        if (
            not cli
            or subprocess.run(
                [cli, "plugin", "validate", str(home / ".claude/skills" / MOD)],
                capture_output=True,
                timeout=35,
                cwd=release,
            ).returncode
        ):
            pending.append(
                "用 claude plugin validate 检查 session-snapshot-compact。更新 Claude Code，在 /plugin 中确认该 mod 已载入，受管电脑需管理员允许。"
            )
        else:
            print("[OK] Claude mod 清单校验通过")
    from acceptance import receipt

    since = state.get("installed_at", (release / "ready.json").stat().st_mtime)
    for client in options["clients"]:
        if client == "codex" and not state.get("activated"):
            continue
        if receipt(home, client, since):
            print(
                "[OK]",
                client,
                "发现本版构建后的快照记录与完整文件。请在客户端核对标记。",
            )
        elif client == "claude" and defer_claude_receipt:
            print("[暂缓] Claude 尚无本次安装后的压缩回执，按本次选项保留为未实测。")
        else:
            pending.append(
                client
                + " 尚无本次安装后的压缩回执。新会话发送随机标记 → /compact → 再发一条消息询问标记 → 重跑 --check。"
            )
    print(
        "客户端验收需另做。打开新会话，确认 MCP 已连接并调用 memory_recall、memory_list_sessions、memory_read_session。"
        "写入随机标记，执行 /compact，再询问标记。"
    )
    for step, msg in enumerate(pending, 1):
        print(f"[待操作 {step}] {msg}")
    return 2 if pending else 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="palace-") as temporary:
        home = Path(temporary).resolve() / "user home"
        home.mkdir()
        asyncio.run(
            fixture(
                Path(sys.argv[2]).resolve()
                if len(sys.argv) > 2
                else Path(__file__).resolve().parents[1],
                json.loads(sys.argv[1]),
                home,
            )
        )
