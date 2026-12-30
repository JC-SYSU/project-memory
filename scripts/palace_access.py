"""Preflight checks for the per-user runtime directories (macOS/Linux only)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from acceptance import check_snapshot_access
from palace_layout import root


def file_probe(folder):
    """Create and remove only a random probe in the target folder."""
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".access-", delete=False) as f:
        path = Path(f.name)
    try:
        path.write_bytes(b"local")
        if path.read_bytes() != b"local":
            raise ValueError("无法读回自测文件")
    finally:
        path.unlink()


def runtime_dirs(home, options):
    dirs = [root(home), root(home) / "releases", root(home) / "backups"]
    dirs.append(home / "Library/Caches/local.memorypalace.reader")
    if "codex" in options["clients"]:
        dirs += [home / ".codex/session-snapshots", home / ".codex/hooks/bin"]
    if "claude" in options["clients"]:
        dirs += [
            home / ".claude/session-snapshots",
            home / ".claude/hooks/bin",
            home / ".local/bin",
        ]
    return dirs


def check_runtime(home, options, *, prepare=False, installed_release=None):
    if os.name == "nt":
        raise ValueError("本安装器暂不支持 Windows，详见 INSTALL.md")
    failures = []
    for path in runtime_dirs(home, options):
        try:
            if prepare:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.is_symlink():
                raise ValueError(f"运行目录不能是外部链接 {path}")
            if not path.exists():
                continue
            if not path.is_dir():
                raise ValueError(f"运行目录不是目录 {path}")
            st = path.stat()
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError(f"请核对私有目录的所有者及权限 {path}，目录应为 700")
            if prepare:
                file_probe(path)
        except (OSError, ValueError) as error:
            failures.append(f"{path}  {error}")
    if failures:
        raise ValueError(
            "运行目录检查未通过\n" + "\n".join(f"  - {f}" for f in failures)
            + "\n请核对当前账户和上述路径。程序未更改原有权限，未写入真实数据库。"
        )
    if "codex" in options["clients"] and prepare:
        check_snapshot_access(home, create=True)
    if prepare:
        print("[OK] 已检查运行目录和辅助目录，临时文件读写通过")
    else:
        print("[OK] 运行目录只读预检通过，缺失目录将在应用时创建。未执行导出或写库。")
