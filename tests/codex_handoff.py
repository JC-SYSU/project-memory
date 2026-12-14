"""Exercise the Codex App Server MCP route with isolated data and no model turn."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "memory_palace_recall"


@contextmanager
def denied(path, rights):
    # The caller supplies only disposable paths inside the synthetic profile.
    sid = subprocess.check_output(
        [
            "powershell.exe",
            "-NoProfile",
            "-Command",
            "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value",
        ],
        text=True,
    ).strip()
    assert sid.startswith("S-1-")
    subprocess.run(
        ["icacls.exe", str(path), "/deny", "*" + sid + ":" + rights],
        check=True,
        capture_output=True,
    )
    try:
        yield
    finally:
        subprocess.run(
            ["icacls.exe", str(path), "/remove:d", "*" + sid],
            check=True,
            capture_output=True,
        )


def rpc(process, method, params, number):
    packet = {"jsonrpc": "2.0", "method": method, "params": params}
    if number is not None:
        packet["id"] = number
    process.stdin.write((json.dumps(packet) + "\n").encode())
    process.stdin.flush()
    if number is None:
        return
    for line in process.stdout:
        response = json.loads(line)
        if response.get("id") == number:
            if "error" in response:
                raise RuntimeError(
                    f"{method} failed: {response['error']['message'][:180]}"
                )
            return response["result"]
    raise RuntimeError(f"Unexpected EOF during {method}")


def verify(binary, sandbox, *, restricted=False):
    with (
        tempfile.TemporaryDirectory(prefix="palace-client-") as temp,
        ExitStack() as cleanup,
    ):
        home = Path(temp).resolve()
        data = home / ".memory-palace-runtime/data"
        if restricted:
            original = data / "exports"
            original.mkdir(parents=True)
            cleanup.enter_context(denied(original, "(RD,WD)"))
        project = home / "sample project"
        project.mkdir()
        cx = home / ".codex"
        (cx / "sessions").mkdir(parents=True)
        session_id = str(uuid.uuid4())
        marker = "handoff-" + uuid.uuid4().hex
        timestamp = "2026-01-02T03:04:05Z"
        rows = [
            {
                "type": "session_meta",
                "payload": {"id": session_id, "cwd": str(project), "source": "cli"},
            },
            {
                "type": "event_msg",
                "timestamp": timestamp,
                "payload": {
                    "type": "user_message",
                    "message": "决定采用竖版 "
                    + "中🙂" * 180
                    + " 下一步核对第 37 页 "
                    + marker,
                },
            },
        ]
        source = cx / "sessions" / (session_id + ".jsonl")
        source.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

        def literal(value):
            return json.dumps(str(value), ensure_ascii=False)

        script = ROOT / "src/memory_palace_recall_mcp_server.py"
        (cx / "config.toml").write_text(
            f'[projects.{literal(project)}]\ntrust_level = "trusted"\n'
            f"[mcp_servers.{NAME}]\ncommand = {literal(sys.executable)}\n"
            f'args = ["-X","utf8","-B",{literal(script)}]\ncwd = {literal(project)}\n'
            f"[mcp_servers.{NAME}.env]\nHOME = {literal(home)}\nUSERPROFILE = {literal(home)}\n",
            encoding="utf-8",
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "PATH",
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
            CODEX_HOME=str(cx),
            LOCALAPPDATA=str(home / "local"),
            APPDATA=str(home / "roaming"),
        )
        with subprocess.Popen(
            [binary, "app-server", "--stdio"],
            cwd=project,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process:
            timer = threading.Timer(90, process.kill)
            timer.start()
            try:
                rpc(
                    process,
                    "initialize",
                    {
                        "clientInfo": {"name": "palace_handoff_test", "version": "1.0"},
                        "capabilities": {"experimentalApi": True},
                    },
                    1,
                )
                rpc(process, "initialized", {}, None)
                params = {
                    "cwd": str(project),
                    "approvalPolicy": "never",
                    "ephemeral": True,
                }
                if sandbox is not None:
                    params["sandbox"] = sandbox
                thread = rpc(process, "thread/start", params, 2)
                print(
                    "Requested",
                    sandbox or "default",
                    "effective",
                    thread.get("sandbox", {}).get("type"),
                )

                def tool(name, args, number):
                    result = rpc(
                        process,
                        "mcpServer/tool/call",
                        {
                            "threadId": thread["thread"]["id"],
                            "server": NAME,
                            "tool": name,
                            "arguments": args,
                        },
                        number,
                    )
                    if result.get("isError"):
                        raise RuntimeError(f"{name} rejected synthetic session")
                    return result["structuredContent"]

                report = tool("memory_read_session", {"session_id": session_id}, 3)
                assert report["status"] == "exported"
                assert report["session"]["session_id"] == session_id
                assert not report["exceeds_threshold"]
                path = Path(report["path"])
                assert path.resolve().parent == data / (
                    "exports-local" if restricted else "exports"
                )
                reference = path.read_text(encoding="utf-8")
                if restricted:
                    cleanup.enter_context(denied(path, "(RD)"))
                    try:
                        path.read_bytes()
                    except PermissionError:
                        print("Test consumer denied file access after export")
                    else:
                        raise AssertionError("negative control did not deny reading")
                body = ""
                for index in range(32):
                    row = tool(
                        "memory_read_session_page",
                        {
                            "session_id": session_id,
                            "export_id": report["export_id"],
                            "offset": len(body),
                            "limit": 120,
                        },
                        4 + index,
                    )
                    assert row["offset"] == len(body) and row["text"]
                    body += row["text"]
                    assert row["end_offset"] == len(body)
                    if row["complete"]:
                        assert row["next_offset"] is None and index > 0
                        break
                    assert row["next_offset"] == len(body)
                else:
                    raise AssertionError("missing final page")
                assert len(body) == report["total_chars"]
                assert body == reference
                assert all(
                    x in body for x in (timestamp, marker, "决定采用竖版", "第 37 页")
                )
                assert not list(project.glob("*.md"))
                print(
                    "App Server delivered every page via MCP. No client file read or model call."
                )
            finally:
                timer.cancel()
                process.stdin.close()
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()


if __name__ == "__main__":
    for mode in ("read-only", None):
        verify(sys.argv[1], mode)
        if os.name == "nt":
            verify(sys.argv[1], mode, restricted=True)
