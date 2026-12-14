#!/usr/bin/env python3
"""Interactive local setup only. No endpoint probes, shell rc edits or key arguments."""

import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from palace_layout import root, load, python_at


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--use-environment",
        action="store_true",
        help="改用已有的四个环境变量，保留系统凭据条目",
    )
    args = parser.parse_args()
    base = root(Path.home().resolve())
    state = load(base / "installed.json")
    if not state:
        raise SystemExit("先运行 scripts/install.py --apply")
    release = base / state["release"]
    if (
        base.is_symlink()
        or release.is_symlink()
        or release.resolve().parent != base / "releases"
    ):
        raise SystemExit("安装路径异常，请先运行 --check")
    if Path(sys.prefix).resolve() != (release / "venv").resolve():
        return subprocess.call(
            [
                python_at(release),
                "-I",
                "-B",
                release / "scripts/setup_env.py",
                *sys.argv[1:],
            ]
        )
    sys.path.insert(0, str(release / "src"))
    from memory_palace import provider

    if args.use_environment:
        if not provider.valid(dict(os.environ)):
            raise SystemExit(
                "请先在当前进程提供完整的四个 PROJECT_MEMORY_* 环境变量和 HTTPS 根地址。"
            )
        provider.marker().unlink(missing_ok=True)
        print("已切换。请确保启动客户端时也继承这些变量。")
        return 0
    if not sys.stdin.isatty():
        raise SystemExit("请自行在交互终端运行本向导。不要向聊天窗口发送凭据。")
    print(
        "抽取会将可见对话窗口发送至所选服务，可能计费。仅将配置保存到本机系统凭据库。"
    )
    if input("确认启用，并允许替换原抽取配置？输入 YES 继续 ").strip() != "YES":
        return 2
    url = (
        input("HTTPS API 根地址，例如 https://api.example.org/v1 ").strip().rstrip("/")
    )
    model = input("支持强制函数调用的模型名 ").strip()
    effort = input("推理档位 [high] ").strip() or "high"
    key = getpass.getpass("API Key（隐藏输入） ").strip()
    values = dict(zip(provider.NAMES, (url, key, model, effort)))
    if not provider.valid(values):
        raise SystemExit(
            "配置不完整或地址错误。请输入 HTTPS API 根地址，不含 /chat/completions。"
        )
    try:
        vault = provider.backend()
        vault.set_password(provider.SERVICE, provider.ACCOUNT, json.dumps(values))
        if json.loads(vault.get_password(provider.SERVICE, provider.ACCOUNT)) != values:
            raise ValueError()
    except Exception:
        raise SystemExit(
            "系统凭据库写入或读回失败。请解锁凭据库，或配置四个环境变量后运行 --use-environment。"
        ) from None
    provider.marker().touch(mode=0o600)
    print(
        "已验证本地读回，未请求模型。重启客户端，在新会话用 memory_upstream_check 预览。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
