"""Check the actual user's runtime separately from the isolated installation smoke test."""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
from pathlib import Path

from acceptance import check_snapshot_access
from palace_layout import root

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from memory_palace import windows_access as access


def file_probe(folder):
    """Create and remove only a random probe. Reader needs no subdirectory rights."""
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".access-", delete=False) as f:
        path = Path(f.name)
    try:
        path.write_bytes(b"local")
        if path.read_bytes() != b"local":
            raise ValueError("无法读回自测文件")
    finally:
        path.unlink()


def _check(home, options, *, prepare, allow_local):
    data = root(home) / "data"
    failures = []

    def check(name, operation):
        try:
            return operation()
        except (OSError, ValueError) as error:
            code = getattr(error, "winerror", None)
            if code == 5:
                detail = "拒绝访问 (Windows 5)"
            elif code in (32, 33):
                detail = "文件正被占用，请退出相关客户端后复测"
            else:
                detail = str(error)
            failures.append(f"{name}  {detail}")
            return None

    def folder(name, rights, *, probe=False):
        path = data / name

        def verify():
            exists = access.directory(path, rights, create=prepare)
            if exists and prepare and probe:
                file_probe(path)
            return exists

        return check(name, verify)

    def file(name, rights):
        path = data / name

        def verify():
            if access.ordinary(path, directory=False):
                access.require_access(path, rights)

        check(name, verify)

    def exports():
        target = access.export_target(data, create=prepare, allow_local=allow_local)
        if prepare:
            file_probe(target)
        if target.name == "exports-local":
            print(
                "[兼容] 原 exports 拒绝访问。新版仅将新导出写到 data/exports-local，保留旧文件和 ACL。"
            )
        return target

    if not access.ordinary(data.parent, directory=True) or not access.ordinary(
        data, directory=True
    ):
        raise ValueError("缺少运行数据目录，请核对安装状态")
    check(
        "data",
        lambda: access.require_access(
            data, access.LIST | access.TRAVERSE | access.ADD_FILE
        ),
    )
    file("worker-drainer.lock", access.READ | access.WRITE)
    check("exports / exports-local", exports)
    if folder("reader", access.ADD_FILE, probe=True):
        for suffix in ("", "-wal", "-shm"):
            rights = access.READ | access.WRITE
            if suffix:
                rights |= access.DELETE
            file("reader/snapshot-v1.sqlite" + suffix, rights)
    clients = options["clients"]
    if "codex" in clients and folder(
        "codex-snapshots", access.ADD_FILE | access.ADD_DIRECTORY
    ):
        file("codex-snapshots/hook-log.jsonl", access.READ | access.WRITE)
        if prepare:
            check("codex-snapshots", lambda: check_snapshot_access(home))
    if "claude" in clients:
        folder("claude-pointers", access.ADD_FILE, probe=True)
        if folder("claude-snapshots", access.ADD_DIRECTORY):
            folder("claude-snapshots/.inbox", access.ADD_DIRECTORY)
    if failures:
        raise ValueError(
            f"运行目录检查未通过 {data}\n"
            + "\n".join(f"  - {f}" for f in failures)
            + "\n请核对当前账户和上述路径。程序未更改原有权限，未写入真实数据库。"
        )


def check_runtime(home, options, *, prepare=False, installed_release=None):
    if os.name != "nt":
        return
    if ctypes.windll.shell32.IsUserAnAdmin():
        print(
            "[注意] 当前为管理员进程，结果不代表普通用户。请在日常运行客户端的普通账户下复测。"
        )
    allow_local = (
        installed_release is None
        or (installed_release / "src/memory_palace/windows_access.py").is_file()
    )
    _check(home, options, prepare=prepare, allow_local=allow_local)
    if prepare:
        print("[OK] 已检查实际运行目录、已有共享库及辅助文件的访问，临时文件读写通过")
    else:
        print("[OK] 运行目录只读预检通过，缺失目录将在应用时创建。未执行导出或写库。")
