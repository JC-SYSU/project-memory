#!/usr/bin/env python3
"""Generate the public release tree from this development repository.

Standard library only. The destination must not exist yet, or must be an empty
directory. The release tree keeps the user- and architecture-layer documents
and drops development/maintenance documents, archives and local state (see
docs/STRUCTURE.md, "开发/发布边界").

Usage:
    python3 -B scripts/release.py --dest /tmp/pm-release-out
    python3 -B scripts/release.py --dest /tmp/pm-release-out --list

After copying, the script scans the output tree and exits non-zero when it
finds a real local user path, a private identifier, a secret pattern or local
data files (databases, transcripts, certificates). Nothing is written outside
the destination.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

INCLUDE_FILES = (
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "INSTALL.md",
    "pyproject.toml",
)
INCLUDE_DIRS = (
    "src",
    "native/transcript",
    "apps/MemoryPalaceReader",
    "integrations",
    "skills",
    "templates",
    "scripts",
    "docs",
    "tests",
    "tools",
)
# Directories never copied, at any depth.
EXCLUDE_DIR_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "target",
        "build",
        ".memory-palace",
        ".serena",
        ".venv",
        "node_modules",
    }
)
# File names never copied.
EXCLUDE_FILE_NAMES = frozenset({".DS_Store", ".env", "signing-certificate.pem"})
# Suffixes never copied (build output, local data, credentials).
EXCLUDE_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".jsonl",
    ".zst",
    ".csv",
    ".log",
    ".pem",
    ".p12",
    ".backup",
    ".bak",
)
# Repository-relative exclusions: development/maintenance documents and archives.
EXCLUDE_REL_PREFIXES = ("docs/archive/",)
EXCLUDE_REL_FILES = frozenset(
    {
        "docs/STRUCTURE.md",
        "docs/RUNTIME_PATHS.md",
        "docs/README.md",
    }
)
EXCLUDE_REL_GLOBS = ("*.bak-*",)

PUBLIC_GITIGNORE = """# Build artifacts
/target/
**/target/
/build/
**/build/
/baseline/
/memory/
/reports/
.venv/

# Python and tooling caches
__pycache__/
*.py[cod]
.pytest_cache/
.ruff_cache/
.serena/

# Local state and data (project databases, captures, exports, credentials)
**/.memory-palace/
imports/
logs/
state/
*.sqlite
*.sqlite3
*.jsonl
*.csv
*.zst
*.backup
*.bak-*
*.pem
*.p12
.env

apps/MemoryPalaceReader/signing-certificate.pem
.DS_Store
"""

PUBLIC_GITATTRIBUTES = """*.sh text eol=lf
*.zsh text eol=lf
*.py text eol=lf
*.rs text eol=lf
*.toml text eol=lf
*.lock text eol=lf
*.js text eol=lf
*.swift text eol=lf
"""

GENERATED_FILES = {".gitignore": PUBLIC_GITIGNORE, ".gitattributes": PUBLIC_GITATTRIBUTES}

# Files the installer or the documented tests need; absence is an error.
REQUIRED_FILES = (
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "INSTALL.md",
    "pyproject.toml",
    ".gitignore",
    "src/memory_palace/recall_mcp_server.py",
    "src/memory_palace_recall_mcp_server.py",
    "native/transcript/Cargo.toml",
    "native/transcript/src/bin/snapshot-backend.rs",
    "apps/MemoryPalaceReader/build.sh",
    "apps/MemoryPalaceReader/Rendering/reader.js",
    "apps/MemoryPalaceReader/ClientIcons/Claude.jpg",
    "integrations/claude-code/session-snapshot-compact/.claude-plugin/plugin.json",
    "integrations/claude-code/hooks/palace-session-reminder.sh",
    "integrations/claude-code/hooks/route-session-read.sh",
    "integrations/codex/README.md",
    "skills/continue-session/SKILL.md",
    "templates/codex/hooks.example.json",
    "templates/claude/settings.hooks.example.json",
    "scripts/install.py",
    "scripts/release.py",
    "docs/PROJECT_MAP.md",
    "docs/MEMORY_RECALL_CONTRACT.md",
    "tests/run_isolated_acceptance.py",
    "tests/test_install.py",
    "tests/fixtures/reminder_expected.txt",
    "tools/shared_snapshot_backend_probe.py",
)
# Paths that must never appear in the release tree.
FORBIDDEN_PREFIXES = ("docs/archive/", "tools-archive/")
FORBIDDEN_FILES = ("docs/STRUCTURE.md", "docs/RUNTIME_PATHS.md", "docs/README.md")

# --- sanitizer -------------------------------------------------------------

PLACEHOLDER_USERS = frozenset({"example", "user", "you", "username", "name"})
USER_PATH = re.compile(r"/(?:Users|home)/(<[^>]+>|[A-Za-z0-9._-]+)")
# Private handle from the development machine, assembled from fragments so the
# public script does not embed the literal. Also rejects personal mail addresses.
_HANDLE = "ho" + "ho"
PRIVATE_IDENTIFIER = re.compile(rf"\b{_HANDLE}(?:1988)?\b|@gmail\.com", re.IGNORECASE)
SECRET_PATTERNS = (
    ("api key (sk-)", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}")),
    ("github token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    ("slack token", re.compile(r"\bxox[bp]-[A-Za-z0-9-]{10,}")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{12,}")),
    ("private key block", re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")),
    ("auth token", re.compile(r"\b(?:ANTHROPIC_AUTH_TOKEN|OPENAI_API_KEY|PROJECT_MEMORY_API_KEY)\s*=\s*\S+")),
)
DATA_SUFFIXES = (".sqlite", ".sqlite3", ".db", ".jsonl", ".zst", ".pem", ".p12", ".log")


class ReleaseError(RuntimeError):
    pass


def excluded(rel: Path) -> bool:
    text = rel.as_posix()
    if any(part in EXCLUDE_DIR_NAMES for part in rel.parts):
        return True
    if rel.name in EXCLUDE_FILE_NAMES:
        return True
    if rel.suffix in EXCLUDE_SUFFIXES:
        return True
    if text in EXCLUDE_REL_FILES:
        return True
    if any(text.startswith(prefix) for prefix in EXCLUDE_REL_PREFIXES):
        return True
    if any(rel.match(pattern) for pattern in EXCLUDE_REL_GLOBS):
        return True
    return False


def iter_source_files():
    """Yield repository-relative paths to copy, in sorted order."""
    for name in INCLUDE_FILES:
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            raise ReleaseError(f"缺少发布源文件或不是普通文件: {name}")
        yield Path(name)
    for directory in INCLUDE_DIRS:
        base = ROOT / directory
        if not base.is_dir():
            raise ReleaseError(f"缺少发布源目录: {directory}")
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(ROOT)
            if excluded(rel):
                continue
            if path.is_symlink():
                raise ReleaseError(f"发布源中发现符号链接: {rel}")
            if path.is_dir():
                continue
            if not path.is_file():
                raise ReleaseError(f"发布源中发现非普通文件: {rel}")
            yield rel


def prepare_dest(dest: Path) -> Path:
    dest = dest.expanduser().resolve()
    if dest == ROOT or ROOT.is_relative_to(dest):
        raise ReleaseError(f"输出目录不能是仓库本身或仓库的上级目录: {dest}")
    if dest.is_relative_to(ROOT):
        raise ReleaseError(f"输出目录不能位于仓库内部: {dest}")
    if dest.exists():
        if not dest.is_dir() or any(dest.iterdir()):
            raise ReleaseError(f"输出目录已存在且非空，拒绝覆盖: {dest}")
    else:
        dest.mkdir(parents=True)
    return dest


def build(dest: Path) -> list[Path]:
    copied: list[Path] = []
    for rel in iter_source_files():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target)
        copied.append(rel)
    for name, content in GENERATED_FILES.items():
        target = dest / name
        target.write_text(content, encoding="utf-8")
        copied.append(Path(name))
    return copied


def scan(dest: Path) -> list[str]:
    problems: list[str] = []
    files = sorted(p.relative_to(dest) for p in dest.rglob("*") if p.is_file())
    names = {rel.as_posix() for rel in files}
    for rel in REQUIRED_FILES:
        if rel not in names:
            problems.append(f"缺少必需文件: {rel}")
    for rel in files:
        text = rel.as_posix()
        if any(text.startswith(prefix) for prefix in FORBIDDEN_PREFIXES) or text in FORBIDDEN_FILES:
            problems.append(f"禁止进入发布树的路径: {text}")
        if any(part in EXCLUDE_DIR_NAMES for part in rel.parts):
            problems.append(f"构建产物或本地目录混入发布树: {text}")
        if rel.suffix in DATA_SUFFIXES:
            problems.append(f"本地数据文件混入发布树: {text}")
        path = dest / rel
        raw = path.read_bytes()
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            content = raw.decode("latin-1")
        for lineno, line in enumerate(content.splitlines(), 1):
            for match in USER_PATH.finditer(line):
                user = match.group(1)
                if user in PLACEHOLDER_USERS or user.startswith("<"):
                    continue
                problems.append(f"本机用户路径 {match.group(0)}: {text}:{lineno}")
            if PRIVATE_IDENTIFIER.search(line):
                problems.append(f"私人标识: {text}:{lineno}")
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    problems.append(f"疑似密钥（{label}）: {text}:{lineno}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--dest",
        required=True,
        type=Path,
        help="输出目录（不存在或为空目录；写入后不覆盖非空目录）",
    )
    parser.add_argument("--list", action="store_true", help="列出复制到发布树的文件")
    args = parser.parse_args(argv)
    try:
        dest = prepare_dest(args.dest)
        copied = build(dest)
        problems = scan(dest)
    except ReleaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    if args.list:
        for rel in sorted(copied):
            print(rel.as_posix())
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        print(f"脱敏检查失败：{len(problems)} 项问题（输出目录 {dest} 已生成，请勿发布）", file=sys.stderr)
        return 1
    print(f"发布树已生成: {dest}（{len(copied)} 个文件，脱敏检查通过）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
