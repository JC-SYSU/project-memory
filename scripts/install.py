#!/usr/bin/env python3
"""Install a versioned per-user release. Without --apply this only inspects the plan.

macOS/Linux only.  The Python package is installed into a private venv inside
~/.memory-palace-runtime/releases/<id>; client links, hook registrations and
MCP servers point at stable per-user paths that follow the release link.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from palace_layout import (
    APP,
    CC_BUILDER,
    CC_WRAPPER,
    CX_HOOK,
    HOOKS_SOURCE,
    MOD,
    MOD_SOURCE,
    SNAPSHOT_BACKEND,
    SOURCE,
    detect,
    exe,
    links,
    load,
    python_at,
    render_reminder_hook,
    render_wrapper,
    root,
)
from palace_config import atomic, commit, dump, plan_configs, rollback, validate_links
from palace_access import check_runtime


def payload(options):
    patterns = [
        "pyproject.toml",
        "LICENSE",
        "src/*.py",
        "src/memory_palace/*.py",
        "src/memory_palace/*.swift",
        "scripts/*.py",
        "native/transcript/Cargo.*",
        "native/transcript/src/**/*.rs",
        "skills/continue-session/SKILL.md",
        "skills/continue-session/agents/*.yaml",
        "templates/codex/*",
        "templates/claude/*",
        "docs/*.md",
        "INSTALL*.md",
        "README*.md",
    ]
    if "claude" in options["clients"]:
        mod = MOD_SOURCE + "/"
        patterns += ["integrations/claude-code/hooks/*.sh"] + [
            mod + p
            for p in (
                ".claude-plugin/plugin.json",
                "LICENSE",
                "README.md",
                "hooks/*.js",
                "hooks/hooks.json",
                "native/Cargo.*",
                "native/src/*.rs",
            )
        ]
    if options["app"]:
        patterns += [
            "apps/MemoryPalaceReader/" + p
            for p in (
                "*.swift",
                "Handoff.c",
                "Info.plist",
                "build.sh",
                "signing-certificate.pem",
                "Rendering/*",
                "ClientIcons/*",
                "AppIcons/MemoryPalace.icon/**/*",
            )
        ]
    for pattern in patterns:
        for f in sorted(SOURCE.glob(pattern)):
            if f.name == ".DS_Store" or not f.is_file():
                continue
            if f.is_symlink() or not f.resolve().is_relative_to(SOURCE):
                raise ValueError(f"发布源文件是链接或位于仓库外 {f}")
            yield f.relative_to(SOURCE), hashlib.sha256(f.read_bytes()).hexdigest()


def release_id(files, options):
    return hashlib.sha256(
        dump(
            [
                [(str(k), v) for k, v in files.items()],
                options,
                platform.machine(),
                sys.platform,
                list(sys.version_info[:2]),
            ]
        )
    ).hexdigest()[:16]


def checked(args, *, env=None, cwd=None, timeout=1200):
    # Avoid forwarding provider config, command lines and install URLs to agent logs.
    result = subprocess.run(
        list(map(str, args)), cwd=cwd, env=env, timeout=timeout, capture_output=True
    )
    if result.returncode:
        step = f"{Path(args[0]).name} {args[1]}"
        if "-m" in args:
            module = args.index("-m") + 1
            step = "venv" if args[module] == "venv" else "pip " + args[module + 1]
        reason = next(
            (
                name
                for name in (
                    "UnicodeEncodeError",
                    "UnicodeDecodeError",
                    "PermissionError",
                    "FileNotFoundError",
                    "SSLError",
                    "ProxyError",
                    "TimeoutError",
                    "ReadTimeout",
                    "No matching distribution",
                    "OSError",
                )
                if name.encode() in result.stderr
            ),
            "",
        )
        raise ValueError(
            f"{step} 失败 (exit {result.returncode}) {reason}。请按 INSTALL.md 的依赖与构建排查步骤操作。"
        )


def purelib(py):
    return subprocess.check_output(
        [
            py,
            "-I",
            "-X",
            "utf8",
            "-c",
            "import sysconfig;print(sysconfig.get_path('purelib'))",
        ],
        timeout=15,
        encoding="utf-8",
    ).strip()


def activate_python(release):
    # Only the installer needs tomlkit. Resolve it from the managed venv,
    # without installing anything into the interpreter running the agent.
    sys.path.insert(0, purelib(python_at(release)))


def installer_dependencies(release):
    data = tomllib.loads((release / "pyproject.toml").read_text(encoding="utf-8"))
    deps = [str(item) for item in data.get("project", {}).get("dependencies", [])]
    if not deps:
        raise ValueError("pyproject.toml 未声明依赖，无法创建独立环境")
    # tomlkit is installer-only: used to merge [mcp_servers.*] without
    # rewriting the user's TOML formatting and comments.
    deps.append("tomlkit>=0.13,<1")
    return deps


def render_aux(release, options):
    """Generate files derived from the release sources (no source edits)."""
    bindir = release / "bin"
    bindir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if "claude" not in options["clients"]:
        return
    wrapper = bindir / CC_WRAPPER
    wrapper.write_text(render_wrapper(), encoding="utf-8")
    wrapper.chmod(0o755)
    source = release / HOOKS_SOURCE / "palace-session-reminder.sh"
    generated = release / "generated"
    generated.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = generated / "palace-session-reminder.sh"
    target.write_text(
        render_reminder_hook(source.read_text(encoding="utf-8")), encoding="utf-8"
    )
    target.chmod(0o755)


def build(release, options, files):
    release.mkdir(mode=0o700, parents=True)
    for rel, expected in files.items():
        dst = release / rel
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(SOURCE / rel, dst)
        if hashlib.sha256(dst.read_bytes()).hexdigest() != expected:
            raise ValueError(f"复制时源文件变化 {rel}")
        if rel.suffix == ".sh":
            dst.chmod(0o755)
    render_aux(release, options)
    print("准备独立 Python 环境和依赖…", flush=True)
    # Isolated mode ignores PYTHONUTF8. Keep redirected output and paths in UTF-8.
    checked([sys.executable, "-I", "-X", "utf8", "-m", "venv", release / "venv"])
    py = python_at(release)
    checked(
        [
            py,
            "-I",
            "-X",
            "utf8",
            "-m",
            "pip",
            "install",
            "--no-input",
            "--quiet",
            "--disable-pip-version-check",
            *installer_dependencies(release),
        ]
    )
    checked([py, "-I", "-X", "utf8", "-m", "pip", "check"])
    # Make `python -m memory_palace.*` resolve to the release source tree.
    (Path(purelib(py)) / "memory_palace_release.pth").write_text(
        str(release / "src") + "\n", encoding="utf-8"
    )
    print("构建锁定依赖的 Rust 后端和压缩组件…", flush=True)
    with tempfile.TemporaryDirectory(prefix="compile-", dir=release.parent) as temp:
        for module, binaries in [
            (
                "native/transcript",
                [SNAPSHOT_BACKEND]
                + ([CX_HOOK] if "codex" in options["clients"] else []),
            ),
            (
                MOD_SOURCE + "/native",
                [CC_BUILDER] if "claude" in options["clients"] else [],
            ),
        ]:
            if not binaries:
                continue
            cmd = ["cargo", "build", "--locked", "--release", "--target-dir", temp]
            for name in binaries:
                cmd.extend(["--bin", name])
            checked(cmd, cwd=release / module)
            for name in binaries:
                dest = exe(release, name)
                shutil.copy2(Path(temp) / "release" / name, dest)
        if options["app"]:
            print("本机编译记忆宫殿，使用本地签名。", flush=True)
            env = dict(os.environ, BUILD_DIR=str(Path(temp) / "reader"))
            checked(
                ["sh", release / "apps/MemoryPalaceReader/build.sh", "--build-only"],
                env=env,
            )
            shutil.copytree(Path(temp) / "reader" / APP, release / APP)
            checked(["codesign", "--verify", "--deep", "--strict", release / APP])
    activate_python(release)
    from palace_check import smoke

    smoke(release, options)
    atomic(release / "ready.json", dump({str(k): v for k, v in files.items()}))


def check_root(base):
    for path in (
        base,
        base / "releases",
        base / "backups",
        base / "installed.json",
    ):
        if path.is_symlink() or (
            os.path.lexists(path)
            and path.resolve() != path.parent.resolve() / path.name
        ):
            raise ValueError(f"运行目录不能是外部链接 {path}")
        if path.exists():
            st = path.stat()
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError(
                    f"请核对私有目录的所有者及权限 {path}，目录应为 700，文件应为 600"
                )
    if (
        base.exists()
        and not (base / "installed.json").exists()
        and any(base.iterdir())
        and not (base / ".managed").is_file()
    ):
        raise ValueError(
            f"独立目录已被占用，拒绝接管 {base}。首次迁移的手工备份应留在运行目录之外。"
        )


@contextlib.contextmanager
def install_lock(base):
    base.mkdir(mode=0o700, exist_ok=True)
    lock = base / ".installing"
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError(
            f"存在安装锁 {lock}，确认没有并行安装或未完成的配置变更后再处理"
        )
    try:
        (base / ".managed").touch(mode=0o600, exist_ok=True)
        yield
    finally:
        lock.rmdir()


def selected(args, previous):
    detected = detect()
    chosen = [k for k, present in zip(("codex", "claude"), detected) if present]
    if args.client != "auto":
        chosen = ["codex", "claude"] if args.client == "both" else [args.client]
    if not chosen:
        raise ValueError(
            "未检测到客户端。请安装一个客户端，或指定 --client codex / claude / both。"
        )
    if previous:
        chosen = [
            c
            for c in ("codex", "claude")
            if c in chosen or c in previous["options"]["clients"]
        ]
    return dict(
        clients=chosen,
        app=sys.platform == "darwin" and not args.no_app,
        skill=not args.no_skill,
        route=not args.no_route_hook,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    op = p.add_mutually_exclusive_group()
    for flag in ("apply", "check", "check-access", "activate-codex", "rollback"):
        op.add_argument("--" + flag, action="store_true")
    p.add_argument(
        "--client", choices=["auto", "codex", "claude", "both"], default="auto"
    )
    p.add_argument("--no-app", action="store_true")
    p.add_argument("--no-skill", action="store_true")
    p.add_argument("--no-route-hook", action="store_true")
    p.add_argument(
        "--defer-claude-receipt",
        action="store_true",
        help="仅适用 --check，明确暂缓 Claude 实际压缩回执，仍检查本地组件",
    )
    args = p.parse_args()
    if args.defer_claude_receipt and not args.check:
        p.error("--defer-claude-receipt 只能与 --check 一起使用")
    if os.name == "nt":
        raise ValueError("本安装器暂不支持 Windows，详见 INSTALL.md")
    if sys.version_info < (3, 11):
        raise ValueError("请安装 Python 3.11 或更新版本并使用该解释器重试")
    home = Path.home().resolve()
    base = root(home)
    check_root(base)
    previous = load(base / "installed.json")
    if previous:
        if (
            previous.get("schema") != 1
            or (base / previous["release"]).resolve().parent != base / "releases"
            or not (base / previous["release"] / "ready.json").is_file()
            or Path(previous["journal"]).name != previous["journal"]
            or not previous["journal"].isalnum()
        ):
            raise ValueError(
                "安装记录不完整或目录异常，请核对 installed.json 与 backups"
            )
        for client, var in (("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")):
            if (
                client in previous["options"]["clients"]
                and os.environ.get(var)
                and Path(os.environ[var]).resolve() != home / ("." + client)
            ):
                raise ValueError(f"{var} 指向非标准用户目录，请核对环境")

    if args.check_access:
        options = previous["options"] if previous else selected(args, previous)
        check_runtime(home, options)
        return 0

    if args.rollback or args.check or args.activate_codex:
        if not previous:
            raise ValueError("没有已安装版本。先预览，再执行 --apply")
        release = base / previous["release"]
        options = previous["options"]
        if args.rollback:
            with install_lock(base):
                activate_python(release)
                rollback(home, previous)
            return 0
        from palace_check import doctor, require_trust, smoke

        if args.check:
            return doctor(
                home, release, options, defer_claude_receipt=args.defer_claude_receipt
            )
        if "codex" not in options["clients"]:
            raise ValueError("未安装 Codex 集成")
        with install_lock(base):
            validate_links(
                home, links(home, release, options), links(home, release, options)
            )
            activate_python(release)
            if plan_configs(home, options):
                raise ValueError("注册不完整，先检查 --check")
            check_runtime(home, options, prepare=True, installed_release=release)
            smoke(release, options)
            require_trust(home, options)
            commit(home, options, release, {}, previous, activated=True)
        print("请完整退出并重开 Codex，然后按 --check 指引验证 /compact")
        return 0

    options = selected(args, previous)
    clients = options["clients"]
    for client, var in (("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")):
        if (
            client in clients
            and os.environ.get(var)
            and Path(os.environ[var]).resolve() != home / ("." + client)
        ):
            raise ValueError(
                f"{var} 指向非默认目录。当前版本只支持标准客户端目录，请使用对应用户的默认配置环境。"
            )
    files = dict(payload(options))
    release = base / "releases" / release_id(files, options)
    desired = links(home, release, options)
    old = (
        links(home, base / previous["release"], previous["options"]) if previous else {}
    )
    if old.keys() - desired.keys():
        raise ValueError("上次安装含本次要跳过的组件，请保持原选项或先回退")
    print(
        "安装对象", ", ".join(clients), "  独立目录", base, "\n源目录保持不变", SOURCE
    )
    print("记忆宫殿", "本地构建" if options["app"] else "跳过。不会下载或构建 GUI")
    for key, value in desired.items():
        print("软链", key, "→", value)
    validate_links(home, desired, old)
    changes = plan_configs(home, options)
    for path in changes:
        print("合并配置", path)
    print(
        "依赖检查",
        "Python",
        platform.python_version(),
        "Cargo",
        shutil.which("cargo") or "缺失",
    )
    if not args.apply:
        if previous:
            check_runtime(home, options)
        print("预览完成。使用同样选项加 --apply 安装。")
        return 0
    if not shutil.which("cargo") and not (release / "ready.json").exists():
        raise ValueError(
            "未找到 Cargo。请在 rustup.rs 安装稳定版 Rust，重开终端运行 cargo --version。"
        )
    if options["app"] and not shutil.which("xcrun"):
        raise ValueError(
            "记忆宫殿需要 macOS 15+ 和 Xcode。安装并首次打开 Xcode，完成引导后重试。"
        )
    with install_lock(base):
        if previous != load(base / "installed.json"):
            raise ValueError("安装状态已变化，请重试")
        # Test symlink permission before downloading dependencies or building.
        from palace_config import set_link

        test_link = base / (".probe-" + uuid.uuid4().hex)
        set_link(test_link, base, None)
        test_link.unlink()
        check_runtime(home, options, prepare=True)
        if (
            release.is_symlink()
            or release.resolve().parent != (base / "releases").resolve()
        ):
            raise ValueError("版本路径不能是软链")
        if not (release / "ready.json").exists():
            if release.exists():
                raise ValueError(f"存在未完成构建，请将其移到备份位置 {release}")
            try:
                build(release, options, files)
            except BaseException:
                if release.exists():
                    release.rename(release.with_name("failed-" + uuid.uuid4().hex))
                raise
        else:
            activate_python(release)
            for rel, digest in files.items():
                if hashlib.sha256((release / rel).read_bytes()).hexdigest() != digest:
                    raise ValueError(f"本地程序被改动，请先备份 {release / rel}")
            from palace_check import smoke

            smoke(release, options)
        changes = plan_configs(home, options, render=True)
        if previous and previous.get("activated"):
            from palace_check import require_trust

            require_trust(home, options)
        check_runtime(home, options)
        commit(home, options, release, changes, previous)
    from palace_check import doctor

    status = doctor(home, release, options, run_smoke=False)
    return 1 if status == 1 else 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.stdout.reconfigure(errors="backslashreplace")
    try:
        raise SystemExit(main())
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ImportError,
        subprocess.SubprocessError,
    ) as exc:
        print(
            "[STOP]",
            str(exc)
            if isinstance(exc, (ValueError, OSError, ImportError))
            else type(exc).__name__,
            "请核对安装指南和上面的路径。",
            file=sys.stderr,
        )
        raise SystemExit(1)
