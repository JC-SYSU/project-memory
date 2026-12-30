"""兼容壳，安装器迁移配置后删除：旧入口转发到 memory_palace.codex_recall_hook。"""

from memory_palace.codex_recall_hook import main

if __name__ == "__main__":
    raise SystemExit(main())
