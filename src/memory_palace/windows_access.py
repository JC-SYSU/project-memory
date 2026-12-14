"""Standard-library checks shared by the Windows installer and session exporter."""

from __future__ import annotations

import ctypes
import stat
from pathlib import Path


# Directory access rights, independent of the right to delete existing children.
LIST = 0x01
ADD_FILE = 0x02
ADD_DIRECTORY = 0x04
TRAVERSE = 0x20
READ = 0x80000000
WRITE = 0x40000000
DELETE = 0x10000


def require_access(path: Path, mask: int) -> None:
    """Ask Windows for an existing handle only. No creation, writing or truncation."""
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.restype = wintypes.HANDLE
    open_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    # Share reads, writes and deletes. OPEN_EXISTING, directory handles, no link following.
    handle = open_file(str(path), mask, 7, None, 3, 0x02000000 | 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle(handle)


def ordinary(path: Path, *, directory: bool) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"拒绝使用重解析点 {path}")
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or (not directory and info.st_nlink != 1):
        raise ValueError(f"运行路径类型不符或存在链接 {path}")
    return True


def directory(path: Path, rights: int, *, create: bool) -> bool:
    """A missing folder can be prepared only if its parent can create it."""
    if not ordinary(path, directory=True):
        require_access(path.parent, ADD_DIRECTORY)
        if not create:
            return False
        path.mkdir(mode=0o700, exist_ok=True)
        if not ordinary(path, directory=True):
            raise FileNotFoundError(str(path))
    require_access(path, LIST | TRAVERSE | rights)
    return True


def export_target(data: Path, *, create: bool, allow_local: bool = True) -> Path:
    """Keep old exports private. Only an access denial selects the new location."""
    for parent in (data.parent, data):
        if not ordinary(parent, directory=True):
            raise FileNotFoundError(str(parent))
    primary = data / "exports"
    try:
        directory(primary, ADD_FILE, create=create)
        return primary
    except PermissionError as exc:
        if not allow_local or getattr(exc, "winerror", None) not in (None, 5):
            raise
    alternate = data / "exports-local"
    directory(alternate, ADD_FILE, create=create)
    return alternate
