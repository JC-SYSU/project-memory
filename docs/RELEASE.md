# 发布检查

本仓库是唯一源码真源；对外发布树（`~/project-memory-public`）不再手改。安装器位于 `scripts/`，只安装现役的整片召回、压缩快照、continue-session skill 与 macOS 阅读器，不含已退役的抽取链与 Windows 专有代码。

## 发布树生成

```sh
python3 -B scripts/release.py --dest /tmp/pm-release-out   # 输出目录必须不存在或为空
```

脚本按本文件与 `STRUCTURE.md` 的边界复制发布文件（排除 `docs/archive/`、`tools-archive/`、`docs/STRUCTURE.md`、`docs/RUNTIME_PATHS.md`、`docs/README.md` 以及本机数据与构建产物），生成公开 `.gitignore`，并在结束前扫描输出树：出现本机用户路径、私人标识、密钥模式或真实数据库/会话数据即报错退出。更新 `pmp`（`~/project-memory-public`）时先生成到临时目录，再同步到 pmp 工作树（保留其 `.git`）。

## 自动检查

```sh
python3 -B tests/run_isolated_acceptance.py
```

隔离验收会先构建 `native/transcript` 的 release 二进制并运行 Rust 单测，再用临时 HOME 运行 `tests/` 下的全部测试，包括：

- `tests/test_install.py`：安装器布局、模板与配置合并、冲突拦截、升级与回退、事务中途并发写入保护、隔离安装（预览不写盘；在临时 HOME 完成 `--apply`、重复 `--apply` 幂等、`--check` 待验证返回 2、未受信时 `--activate-codex` 拒绝、`--rollback` 清除注册但保留 release）。隔离安装测试使用当前 Python 与预先构建的二进制，通过临时 venv 的 `.pth` 复用依赖；不做网络下载。
- `tests/test_isolated_acceptance.py` 等既有测试：MCP、快照召回、切片、导出、双客户端。

本机生产门控（不在仓库内）另行检查真实配置、hook、已安装二进制与两个客户端的压缩组件：

```sh
python3 -B ~/.codex/project-memory/tests/run_production_gate.py
```

## 发布前人工核对

- 仓库内 `scripts/`、`templates/` 与 `INSTALL.md` 不得写死本机绝对路径：用 `grep -rnE "/Users/[a-z]|/home/[a-z]" scripts templates INSTALL.md` 检查应无结果（安装器生成的安装副本用 `${HOME}` / 相对路径）。
- 模板只含现役组件：`templates/codex/hooks.example.json` 只有 `UserPromptSubmit` 与 `SessionStart(compact)`；`templates/claude/` 只有 `SessionStart` 提醒、可选 `PreToolUse` 路由与 MCP wrapper；不得出现 `PreCompact` / `SessionEnd` 抽取 hook、`cc-integration`、`token_budget`、`PROJECT_MEMORY_*` 环境变量。
- 暂存区排除凭据、备份、快照、真实会话、数据库、构建目录、`.DS_Store`、`signing-certificate.pem`、`docs/archive/` 与 `tools-archive/`；保留 MIT 许可与第三方许可文件（如 `apps/MemoryPalaceReader/Rendering/markdown-it-LICENSE`）。
- 检查 `git status` 包含新增源码、Cargo.lock、Swift 资源、模板与测试；安装器 payload 白名单不包含本地状态与归档目录。
- macOS App 从源码构建使用本机签名身份；分发预构建程序需另行签名、公证与完整性验收。
- 在干净用户环境验证真实客户端信任、手动与自动压缩、升级与回退；隔离测试不代替这些项目。本机现有运行目录尚未切换到安装器，正式切换步骤见 `INSTALL.md`「当前限制与 TODO」。

## 当前未完成（TODO）

- `.github/workflows/ci.yml` 与跨平台自动验收（尚未建立）。
- 旧公开安装脚本中仍可能复用的能力（`install_codex.py` / `install_claude.py` 的精简手工渲染、历史回填等）未迁入；抽取相关脚本与 Windows 专有部分明确不迁入。
- 在真实用户目录执行安装器切换，并确认本机旧配置（兼容壳、手工软链）迁移后的客户端行为。
