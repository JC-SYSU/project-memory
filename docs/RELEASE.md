# 发布检查

- `tests/codex_handoff.py <Codex 可执行文件>` 用隔离账户目录启动真实 App Server，通过 `thread/start` 和 `mcpServer/tool/call` 验证显式只读和默认模式。Windows 流程额外模拟原目录受限、备用目录导出成功后消费者读文件被拒绝，逐页核对同一份合成正文。测试仅在临时目录设置拒绝规则，不发起模型轮次。分别记录安装器文件读回、客户端分页传输、真实助手接续和客户端文件直读的结果。

- Windows 检查两端 MCP 实际返回的合成导出文件。NTFS 测试只在临时目录模拟原导出位置拒绝访问，核对新文件读回、旧文件保留和原权限不变。预检应汇总多个失败目标，对共享主库只请求读写。参见 [Windows 文件访问权限](https://learn.microsoft.com/en-us/windows/win32/fileio/file-access-rights-constants) 和 [SQLite WAL 生命周期](https://sqlite.org/wal.html)。

- 确认 git status 包含新增源码、两个 Cargo.lock、插件隐藏清单、Swift 资源和测试。检查暂存区排除凭据、备份、快照、真实会话、数据库、构建目录和用户绝对路径。保留 MIT 许可与 Rendering/markdown-it-LICENSE。公开版用系统符号区分客户端，不分发 App Store 图标。
- 运行以下命令。设置 PYTHONPATH 为 src。Windows 使用 PowerShell 时用 `$env:PYTHONPATH='src'` 和 `$env:PYTHONUTF8='1'`。
- macOS 从源码构建的本地签名不提供 Developer ID 或公证。分发预构建程序时另做签名、公证和完整性验收。
- [三平台自动验收](https://github.com/JC-SYSU/project-memory/actions/workflows/portable.yml)覆盖 Windows、macOS 和 Ubuntu 的 Rust、Python 测试及隔离安装、重复安装、未受信激活拦截和回退。以相应版本的运行结果为准。Windows 下用创建时间和修改时间记录源变动，文件身份字段不及 Unix 完整。普通用户的链接权限、目录大小写及不同驱动器别名要另外复测。
- 在干净用户环境验证真实客户端信任、手动和自动压缩、收费服务授权、跨会话读取与升级回退。CI 不代替这些项目。
- Windows 在 Python 3.12 和 3.14 下通过 Windows PowerShell 执行四条生成的 Codex 命令，检查提醒、入队、回填及回执。复核原版四条命令的迁移、已手动修复的安装升级、保留其他钩子和回退。真实桌面客户端需另测。参考 [PowerShell 调用运算符](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_operators#call-operator-) 与 [Codex 钩子命令执行逻辑](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/hooks/src/engine/command_runner.rs#L451-L518)。

```sh
cargo build --locked --release --bins --manifest-path native/transcript/Cargo.toml
cargo test --locked --manifest-path native/transcript/Cargo.toml
cargo test --locked --manifest-path cc-integration/session-snapshot-compact/native/Cargo.toml
python3 -m pip install -r requirements.txt pytest
python3 -m pytest tests cc-integration/tests -q
python3 tests/isolated_install.py
claude plugin validate cc-integration/session-snapshot-compact
claude plugin test cc-integration/session-snapshot-compact
```

参考 [Windows 链接权限](https://docs.python.org/3/library/os.html#os.symlink)、[Claude Code hook shell](https://code.claude.com/docs/en/hooks)、[系统凭据库](https://keyring.readthedocs.io/en/latest/) 和 [Git 稀疏检出](https://git-scm.com/docs/git-sparse-checkout)。

## Windows 后台进程

v2026.12.14.4 对运行时的 Rust 快照刷新、三个捕获入口唤醒的 Worker 和健康检查子进程使用 CREATE_NO_WINDOW。保留 MCP 标准流、超时和退出码。客户端启动 MCP、PowerShell 或插件时的窗口由启动方控制。

自动测试检查子进程控制台句柄、管道、退出码和连续 20 次刷新。另在交互桌面分别测试 Codex 与 Claude Code。记录客户端版本、操作和出现窗口的时刻。先单独提交普通消息，再分别做 20 次召回、会话读取与分页接续、手动压缩和退出。验收时确认无黑窗、前台输入焦点不变，检查回填回执。安装及手动配置终端仍应可见。
