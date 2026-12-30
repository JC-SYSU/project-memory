"""兼容壳，安装器迁移配置后删除：旧入口转发到 memory_palace.sessions_cli。"""

from memory_palace.sessions_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
