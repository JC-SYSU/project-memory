"""Local acceptance using disposable fixtures and the installed clients' entry points."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parent))
from palace_layout import (
    APP,
    CC_BUILDER,
    CX_HOOK,
    ENV_NAMES,
    MOD,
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
            line.startswith(b"token_budget ") and b"removed" not in line
            for line in flags.stdout.splitlines()
        ),
        "此版本未提供 token_budget，请核对 Codex 版本",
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
    proc = subprocess.run(
        [
            python_at(release),
            "-I",
            "-B",
            "-X",
            "utf8",
            Path(__file__).resolve(),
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
                "page-codex",
                "page-claude",
            )
            or s.startswith("PowerShell ")
            and s.split(" ", 1)[1]
            in ("UserPromptSubmit", "PreCompact", "SessionStart", "SessionEnd")
        ]
        raise ValueError(
            "隔离验收失败，阶段 "
            + (steps[-1] if steps else "启动 Python")
            + (
                "。检查 PowerShell、软链权限及安装路径。"
                if steps and steps[-1].startswith("PowerShell ")
                else "。检查 Python 依赖、FTS5、Rust 构建和路径。"
            )
        )
    if os.name == "nt" and "codex" in options["clients"]:
        print(
            "[OK] PowerShell 已在隔离目录运行四条 Codex 命令，验证提醒、两次入队和压缩回填"
        )
    print(
        "[OK] 临时会话 → Rust 快照 → MCP 检索、会话列表、安装器 Markdown 导出读回和压缩组件"
    )
    if (release / "src/memory_palace/session_pages.py").is_file():
        print(
            "[OK] MCP 分页结果与合成导出全文一致。客户端文件直读和真实会话接续尚需分别验证。"
        )
    else:
        print("[旧版] 当前运行版本只有文件导出，升级后再检查 MCP 分页。")


def check_windows_hooks(release, options, home, project, env, event, marker, shell):
    # Only execute generated commands against disposable data, never user hooks.
    from acceptance import receipt

    hooks, _ = registration(home, "codex", options)
    link = home / ".codex/memory-palace"
    print("PowerShell UserPromptSubmit", flush=True)
    link.symlink_to(release, target_is_directory=True)

    def invoke(name, **fields):
        print("PowerShell " + name, flush=True)
        command = hooks[name][0]["hooks"][0]["command"]
        payload = dict(
            fields,
            hook_event_name=name,
            cwd=str(project),
            session_id=event["session_id"],
        )
        result = subprocess.run(
            [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
            input=json.dumps(payload).encode(),
            cwd=project,
            env=env,
            capture_output=True,
            timeout=20,
            check=True,
        )
        require(not result.stderr.strip(), name)
        return result.stdout

    def jobs():
        db = project / ".memory-palace/memory-palace.sqlite3"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute("SELECT count(*) FROM extraction_jobs").fetchone()[0]

    try:
        prompt = json.loads(invoke("UserPromptSubmit", prompt=marker))
        require(
            "memory_recall" in prompt["hookSpecificOutput"]["additionalContext"],
            "reminder",
        )
        invoke("PreCompact", **event)
        require(jobs() == 1, "PreCompact capture")
        data = json.loads(invoke("SessionStart", source="compact"))
        require(marker in data["hookSpecificOutput"]["additionalContext"], "injection")
        require(receipt(home, "codex", 0), "Codex receipt")
        invoke("SessionEnd", transcript_path=event["transcript_path"], reason="other")
        require(jobs() == 2, "SessionEnd capture")
    finally:
        link.unlink()


async def fixture(release, options, home):
    print("imports", flush=True)
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    sys.path.insert(0, str(release / "src"))
    import memory_palace.worker_orchestrator  # noqa: F401
    import memory_palace_recall_mcp_server  # noqa: F401

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE t USING fts5(body)")
    require((release / "src/prompts/extraction_system.txt").is_file(), "prompt")
    project = home / "项目 with spaces"
    project.mkdir()
    sid = str(uuid.uuid4())
    marker = "palacetest" + uuid.uuid4().hex
    source = home / ".codex/sessions" / (sid + ".jsonl")
    source.parent.mkdir(parents=True)
    meta = {
        "type": "session_meta",
        "payload": {"id": sid, "cwd": str(project), "source": "cli"},
    }
    message = {
        "type": "event_msg",
        "ordinal": 1,
        "timestamp": "2026-01-01T00:00:00Z",
        "payload": {"type": "user_message", "message": "合成检查 " + marker},
    }
    source.write_text(
        json.dumps(meta) + "\n" + json.dumps(message) + "\n", encoding="utf-8"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "PATH",
            "SystemRoot",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "PATHEXT",
            "COMSPEC",
        )
    }
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        CLAUDE_PROJECT_DIR=str(project),
        PYTHONUTF8="1",
        CODEX_MEMORY_NO_DRAINER="1",
        CC_MEMORY_NO_DRAINER="1",
    )
    print("backend", flush=True)

    def call(args, payload=None):
        raw = subprocess.check_output(
            args,
            cwd=project,
            env=env,
            timeout=35,
            input=json.dumps(payload).encode() if payload else None,
        )
        return json.loads(raw)

    backend = exe(release, "snapshot-backend")
    ticket = call([backend, "refresh", home, project])
    require(
        ticket["status"] == "ready"
        and any(s["id"] == sid and s["state"] == "ready" for s in ticket["sessions"]),
        "refresh",
    )
    require(
        Path(ticket["database"]) == root(home) / "data/reader/snapshot-v1.sqlite",
        "wrong database",
    )
    for client in options["clients"]:
        print(client, flush=True)
        if client == "codex":
            event = dict(
                hook_event_name="PreCompact",
                trigger="manual",
                model="test",
                turn_id="1",
                session_id=sid,
                cwd=str(project),
                transcript_path=str(source),
            )
            if os.name == "nt":
                shell = (
                    Path(os.environ["SystemRoot"])
                    / "System32/WindowsPowerShell/v1.0/powershell.exe"
                )
                check_windows_hooks(
                    release, options, home, project, env, event, marker, shell
                )
            else:
                subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        release / "src/codex_precompact_hook_runner.py",
                    ],
                    cwd=project,
                    env=env,
                    input=json.dumps(event).encode(),
                    timeout=10,
                    check=True,
                )
                require(
                    (project / ".memory-palace/memory-palace.sqlite3").is_file(),
                    "capture",
                )
                data = call(
                    [exe(release, CX_HOOK)],
                    dict(source="compact", cwd=str(project), session_id=sid),
                )
                require(
                    marker in data["hookSpecificOutput"]["additionalContext"],
                    "Codex injection",
                )
        else:
            mod = release / "cc-integration" / MOD
            require(
                load(mod / ".claude-plugin/plugin.json")["name"] == MOD
                and (mod / "hooks/register.js").is_file(),
                "mod",
            )
            inbox = root(home) / "data/claude-snapshots/.inbox/1700000000000-probe"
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
                marker
                in call([exe(release, CC_BUILDER), inbox])["messages"][0]["text"],
                "Claude injection",
            )
        print("mcp-" + client, flush=True)
        _, server = registration(home, client, options)

        # Use the same command before linking, in an empty isolated HOME.
        def actual(arg):
            return arg.replace(
                str(home / ("." + client) / "memory-palace"), str(release)
            )

        params = StdioServerParameters(
            command=actual(server["command"]),
            args=list(map(actual, server["args"])),
            cwd=str(project),
            env={**env, **{k: actual(v) for k, v in server["env"].items()}},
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
                        "memory_health",
                        "memory_upstream_check",
                        "memory_search_slices",
                        "memory_read_slice",
                    }
                    <= tools,
                    "contract",
                )
                result = await session.call_tool(
                    "memory_recall",
                    {"query_groups": [marker, "合成检查", "合成", "检查"]},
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
                    path.resolve().parent == root(home) / "data/exports"
                    and path.suffix == ".md"
                    and marker in path.read_text(encoding="utf-8"),
                    "installer read back synthetic export",
                )
                if (release / "src/memory_palace/session_pages.py").is_file():
                    print("page-" + client, flush=True)
                    require("memory_read_session_page" in tools, "page tool missing")
                    reference = path.read_text(encoding="utf-8")
                    require(not report["exceeds_threshold"], "unexpected size")
                    body = ""
                    for _ in range(64):
                        result = await session.call_tool(
                            "memory_read_session_page",
                            {
                                "session_id": sid,
                                "export_id": report["export_id"],
                                "offset": len(body),
                                "limit": 100,
                            },
                        )
                        require(not result.isError, "page rejected")
                        row = result.structuredContent
                        require(
                            row["session_id"] == sid
                            and row["export_id"] == report["export_id"]
                            and row["offset"] == len(body)
                            and row["text"],
                            "page identity or gap",
                        )
                        body += row["text"]
                        require(row["end_offset"] == len(body), "short page")
                        if row["complete"]:
                            require(
                                row["next_offset"] is None and row["offset"] > 0,
                                "final page",
                            )
                            break
                        require(row["next_offset"] == len(body), "cursor")
                    else:
                        raise ValueError("missing final page")
                    require(
                        body == reference and len(body) == report["total_chars"],
                        "handoff mismatch",
                    )


def doctor(home, release, options, *, run_smoke=True, defer_claude_receipt=False):
    from palace_access import check_runtime

    check_runtime(home, options, prepare=True, installed_release=release)
    desired = links(home, release, options)
    validate_links(home, desired, desired)
    for link, target in desired.items():
        require(link.is_dir() and link.samefile(target), f"软链损坏 {link}")
    require(not plan_configs(home, options), "客户端注册与预期不符，请再次预览安装")
    if options["skill"]:
        require(
            (release / "skills/continue-session/SKILL.md").is_file(),
            "continue-session 缺失",
        )
    print("[OK] 软链、配置、MCP 入口", release)
    if options["app"]:
        subprocess.run(
            ["codesign", "--verify", "--strict", "--deep", release / APP], check=True
        )
        print("[OK] 淘记记签名。打开 ~/Applications/淘记记.app，检查项目和会话列表。")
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
                + "。在 Codex 输入 /hooks 或打开设置 → Hooks。逐项核对 memory-palace 路径下的 PreCompact、SessionEnd、UserPromptSubmit、SessionStart，信任并启用，重新运行 --check。"
            )
        if (
            not state.get("activated")
            or load(home / ".codex/config.toml").get("features", {}).get("token_budget")
            is not True
        ):
            pending.append(
                "完成信任后执行 python3 scripts/install.py --activate-codex，再重启 Desktop 或 CLI。Windows 用 py -3。"
            )
        else:
            print("[OK] token_budget 已开启")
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
    probe = subprocess.run(
        [
            python_at(release),
            "-I",
            "-B",
            "-c",
            "import sys;sys.path.insert(0,sys.argv[1]);from memory_palace.provider import profile,valid;sys.exit(0 if valid(profile()) else 1)",
            release / "src",
        ],
        capture_output=True,
        timeout=30,
    )
    missing = list(ENV_NAMES) if probe.returncode else []
    if (
        os.environ.get("PROJECT_MEMORY_MODEL_PAUSED")
        and not os.environ.get("PROJECT_MEMORY_MODEL")
        and not (root(home) / "data/keyring-enabled").exists()
    ):
        print("[暂停] 此进程未配置活动抽取模型。保留原有暂停设置，未请求外部服务。")
    elif missing:
        pending.append(
            "抽取需要 "
            + ", ".join(missing)
            + "。在自己的终端运行 python3 scripts/setup_env.py，按提示填写，随后重开客户端。请勿把密钥粘到对话。"
        )
    else:
        print(
            "[OK] 抽取配置可用，未测试外部服务。请在新客户端执行 memory_upstream_check 预览。"
        )
    print(
        "客户端验收需另做。打开新会话，确认 MCP 已连接并调用 memory_health。写入随机标记，执行 /compact，再询问标记。检查 data 下同会话新快照。"
    )
    for step, msg in enumerate(pending, 1):
        if os.name == "nt":
            msg = msg.replace("python3 scripts/", "py -3 scripts/")
        print(f"[待操作 {step}] {msg}")
    return 2 if pending else 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="palace-") as temporary:
        home = Path(temporary).resolve()
        if os.name == "nt":
            home = home / "甲 O'Brien & test"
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
