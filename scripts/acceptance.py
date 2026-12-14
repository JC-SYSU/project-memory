"""Inspect only dated receipts, never the body of a user's snapshot."""

import json
import os
import stat
import tempfile
from pathlib import Path
from datetime import datetime


def check_snapshot_access(home, *, create=False):
    """Exercise the current account's access. Never rewrite a receipt or its ACL."""
    folder = home / ".memory-palace-runtime/data/codex-snapshots"
    log = folder / "hook-log.jsonl"
    try:
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink() or folder.resolve() != folder:
            raise ValueError(f"快照目录不能是外部链接 {folder}")
        with tempfile.TemporaryDirectory(dir=folder, prefix=".access-") as temp:
            marker = Path(temp) / "probe"
            marker.write_bytes(b"ok")
            if marker.read_bytes() != b"ok":
                raise ValueError(f"无法读回快照测试文件 {folder}")
        try:
            info = log.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode) or log.resolve() != log:
            raise ValueError(f"回执文件路径异常 {log}")
        # Request append access without modifying the log or creating a new one.
        fd = os.open(log, os.O_WRONLY | os.O_APPEND)
        os.close(fd)
        with log.open("rb"):
            pass
    except OSError as error:
        raise ValueError(
            f"快照目录或回执无法读写 {folder}。请在与 Codex 相同的普通用户下运行，"
            "按指南核对目录与 hook-log.jsonl 的权限。安装器未调整访问控制。"
        ) from error


def regular_file(path):
    # Path.is_file() can silently turn access errors into missing receipts.
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return False


def receipt(home, client, since):
    data = home / ".memory-palace-runtime/data"
    if client == "codex":
        log = data / "codex-snapshots/hook-log.jsonl"
        if not regular_file(log):
            return False
        with log.open(encoding="utf-8") as stream:
            last = next(
                (line for line in reversed(stream.readlines()) if line.strip()), None
            )
        if not last:
            return False
        row = json.loads(last)
        path = Path(row.get("path", ""))
        return (
            row.get("status") == "injected"
            and datetime.fromisoformat(row["ts"]).timestamp() >= since
            and regular_file(path)
            and path.resolve().is_relative_to(log.parent.resolve())
            and row.get("rows", 0) > 0
            and 0 < row["chars"] <= row["budget"]
        )
    for log in (data / "claude-snapshots").glob("*/last-compaction.json"):
        if log.stat().st_mtime < since:
            continue
        row = json.loads(log.read_text(encoding="utf-8"))
        if (
            row.get("trigger") in ("manual", "auto")
            and row.get("messages", 0) > 0
            and row.get("paths")
        ):
            path = Path(row["paths"][0])
            if path.is_file() and path.resolve().parent == log.resolve().parent:
                return True
    return False
