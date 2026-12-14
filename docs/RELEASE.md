# 发布检查

- 确认 git status 包含新增源码、两个 Cargo.lock、插件隐藏清单、Swift 资源和测试。检查暂存区排除凭据、备份、快照、真实会话、数据库、构建目录和用户绝对路径。保留 MIT 许可与 Rendering/markdown-it-LICENSE。公开版用系统符号区分客户端，不分发 App Store 图标。
- 运行以下命令。设置 PYTHONPATH 为 src。Windows 使用 PowerShell 时用 `$env:PYTHONPATH='src'` 和 `$env:PYTHONUTF8='1'`。
- macOS 从源码构建的本地签名不提供 Developer ID 或公证。分发预构建程序时另做签名、公证和完整性验收。
- Windows 与 Linux 尚待原生验收。检查 .github/workflows/portable.yml 的实际结果，尤其是链接权限、路径、锁、压缩与回退。Windows 下用创建时间和修改时间记录源变动，文件身份字段不及 Unix 完整。目录大小写及不同驱动器别名要另外复测。
- 在干净用户环境验证真实客户端信任、手动和自动压缩、收费服务授权、跨会话读取与升级回退。CI 不代替这些项目。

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
