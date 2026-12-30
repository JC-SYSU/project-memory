# 安装记忆宫殿

本文说明如何从本仓库安装、验证和回退记忆宫殿的现役组件（整片召回 MCP、压缩快照、continue-session skill 与 macOS 阅读器）。旧的后台抽取链已退役，不在安装范围内。

## 平台与前置条件

- **macOS / Linux**。Windows 暂不支持：旧公开树的 Windows 专有安装代码（`cc_windows_entry.py`、PowerShell 分支等）未迁入本仓库，将另行保存。
- **Python 3.11+**，带 `venv`、`pip` 与 SQLite FTS5。
- **稳定版 Rust 与 Cargo**（<https://rustup.rs/>），以及 C 编译器。首次构建会下载 PyPI 与 Cargo 依赖。
- **macOS 阅读器（可选）**：需要 macOS 15+、Xcode（首次打开完成引导，`xcrun --find actool` 可用）以及本机签名身份 `Memory Palace Local Signing` 与 `apps/MemoryPalaceReader/signing-certificate.pem`。缺少签名身份时用 `--no-app` 跳过；无界面安装同样使用 `--no-app`。

安装器只使用当前账户的默认客户端目录（`~/.codex`、`~/.claude`、`~/.local`）。若设置了 `CODEX_HOME` 或 `CLAUDE_CONFIG_DIR` 且不指向默认目录，安装会停止。

## 安装流程

```sh
python3 scripts/install.py                      # 只预览：不改任何文件
python3 scripts/install.py --apply              # 按预览结果安装
python3 scripts/install.py --check              # 检查安装、配置、客户端验证状态
```

常用选项：

- `--client auto|codex|claude|both`：默认自动检测 PATH 与 macOS 桌面 App。
- `--no-app`：跳过 记忆宫殿.app 的构建与链接；`--no-skill`：不链接 continue-session；`--no-route-hook`：不安装 Claude Code 会话读取路由 hook。
- `--check-access`：只读预检运行目录权限与可用性。
- `--defer-claude-receipt`：仅与 `--check` 连用，明确暂缓 Claude Code 实际压缩回执检查。

后续重装、升级保持相同选项。

### 安装器做什么

1. 把白名单内的源码复制到 `~/.memory-palace-runtime/releases/<id>`（`src/memory_palace/` 与顶层兼容壳、`native/transcript/`、`integrations/claude-code/`、`skills/`、`templates/`、`scripts/`、文档等；不含 `docs/archive/`、`tools-archive/`、本地状态）。
2. 在 release 内创建独立 venv，按 `pyproject.toml` 声明的运行时依赖安装（另装安装器自用的 `tomlkit`），并用 `.pth` 让 `python -m memory_palace.*` 解析到 release 的 `src/`。
3. 构建 Rust 组件：
   - `native/transcript/`：`snapshot-backend`，以及 Codex 的 `codex-session-snapshot-compact-hook`；
   - `integrations/claude-code/session-snapshot-compact/native/`：`claude-session-snapshot-compact`；
   - 可选 App：调用 `apps/MemoryPalaceReader/build.sh --build-only`（临时 `BUILD_DIR`，路径指向 `native/transcript`）并校验签名。
4. 生成安装派生文件：Claude Code MCP wrapper（先 `cd "$CLAUDE_PROJECT_DIR"`，再 `exec` release 的 venv Python 运行 `-m memory_palace.recall_mcp_server`）；Claude Code 提醒 hook 的安装副本（把提醒脚本里写死的开发树路径改为 `${HOME}/.claude/memory-palace/...`，不改源码）。
5. 在临时 HOME 中运行隔离冒烟：合成 Codex 会话 → Rust 快照 → MCP 召回/会话列表/Markdown 导出读回 → Codex 压缩 hook 与 Claude Code 压缩 builder。
6. 写入软链与配置（见下），并在 `~/.memory-palace-runtime/backups/` 保存事务日志与配置备份。

### 写入的软链

| 软链 | 目标（release 内） |
|---|---|
| `~/.codex/memory-palace`、`~/.claude/memory-palace` | release 根目录（供客户端命令稳定遍历） |
| `~/.codex/hooks/bin/codex-session-snapshot-compact-hook` | `bin/codex-session-snapshot-compact-hook` |
| `~/.claude/hooks/bin/claude-session-snapshot-compact` | `bin/claude-session-snapshot-compact` |
| `~/.claude/hooks/palace-session-reminder.sh` | `generated/palace-session-reminder.sh` |
| `~/.claude/hooks/route-session-read.sh`（可选） | `integrations/claude-code/hooks/route-session-read.sh` |
| `~/.claude/skills/session-snapshot-compact` | `integrations/claude-code/session-snapshot-compact` |
| `~/.codex/skills/continue-session`、`~/.claude/skills/continue-session`（若两个 skills 目录是同一个物理目录则只建一份） | `skills/continue-session` |
| `~/.local/bin/cc-memory-palace-recall` | `bin/cc-memory-palace-recall` |
| `~/Applications/记忆宫殿.app`（仅 macOS 且未 `--no-app`） | release 内的 `记忆宫殿.app` |

### 合并的客户端配置

- `~/.codex/hooks.json`：`UserPromptSubmit`（`<release python> -X utf8 -B -m memory_palace.codex_recall_hook`，5s）与 `SessionStart`（匹配 `^compact$`，`~/.codex/hooks/bin/codex-session-snapshot-compact-hook`，30s，`additionalContextLimit: 0`）。不会写入 `PreCompact` / `SessionEnd` 抽取 hook，也不会启用已退役的 `token_budget`。
- `~/.codex/config.toml`：合并 `[mcp_servers.memory_palace_recall]`，保留原注释与其它配置；服务环境含 `MEMORY_RECALL_BRANCH=snapshot` 与 `MEMORY_SNAPSHOT_BACKEND=~/.codex/memory-palace/bin/snapshot-backend`。
- `~/.claude/settings.json`：`SessionStart`（提醒 hook）与可选的 `PreToolUse`（匹配 `Bash|Read|Grep|Glob`，路由 hook）。
- `~/.claude.json`：合并 `mcpServers.memory-palace-recall`（命令为 `~/.local/bin/cc-memory-palace-recall`）。

已有普通文件或指向别处的软链不会被覆盖；已有不同的同名宫殿 hook 或不同的 MCP 注册会停止安装并提示核对。示例模板见 `templates/codex/` 与 `templates/claude/`。

## 启用客户端

1. Codex：打开 `/hooks`（或桌面设置 → Hooks），核对并信任 `UserPromptSubmit` 与 `SessionStart`，然后运行：

   ```sh
   python3 scripts/install.py --activate-codex
   ```

   该命令通过 Codex app-server 读取客户端自己的 hooks 状态，确认受信后才在 `installed.json` 记 `activated`。随后完整重启客户端。
2. Claude Code：新开会话，在 `/mcp` 确认 `memory-palace-recall` 已连接；在 `/plugin` 确认 `session-snapshot-compact` 已载入（可用 `claude plugin validate ~/.claude/skills/session-snapshot-compact` 排查）。
3. macOS 阅读器：`~/Applications/记忆宫殿.app`。可选用，无界面组件不依赖它。

## 验证

```sh
python3 scripts/install.py --check
```

`--check` 检查软链、注册一致性、二进制、签名（若安装 App），并重跑隔离冒烟；随后按需报告待操作项（Codex hooks 信任、激活记录、Claude mod 清单校验、本版安装后的压缩回执）。返回码：0 全部通过，2 仍有待人工完成的步骤，1 错误。

客户端内另做一次真实验证：在新会话发送随机标记，执行 `/compact`，再问标记；在另一个新会话用 `memory_recall`（四组同方向关键词）、`memory_list_sessions`、`memory_read_session` 验证召回与导出。

运行期数据位置（均为用户目录下的既有约定）：

- 共享快照库：`~/Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite`
- Codex 快照与回执：`~/.codex/session-snapshots/`
- Claude Code 快照与回执：`~/.claude/session-snapshots/`
- 临时导出与诊断：默认 `/tmp/memory-palace-sessions/`、`/tmp/memory-palace-logs/`（可分别用 `MEMORY_PALACE_EXPORT_DIR`、`MEMORY_PALACE_DIAG_DIR` 覆盖）

## 升级与回退

- 升级：从新检出目录按原选项重新预览并 `--apply`。release 目录按内容寻址，客户端命令指向稳定路径（`~/.codex/memory-palace`、钩子与 wrapper），升级只切换软链与配置，不动旧 release。
- 回退：退出客户端后对每次事务运行一次

  ```sh
  python3 scripts/install.py --rollback
  ```

  安装器按 `~/.memory-palace-runtime/backups/<journal>/changes.json` 逆序恢复注册，只撤销本事务写入的条目，保留客户端期间新增的状态；保留所有 release、备份与用户数据。若客户端修改了本事务写入的条目，回退会停止并要求人工核对备份。
- 首次在已有手工配置的机器上切换时（例如本机旧配置仍指向仓库兼容壳或手工软链），需先备份并移开旧软链/旧 hook 条目，再用同一选项预览；冲突时安装器只提示，不会覆盖。

## 当前限制与 TODO

- **Windows**：未移植，明确拒绝；旧 Windows 专有脚本另行保存。
- **旧公开安装脚本未移植**：`install_codex.py` / `install_claude.py`（旧布局与抽取 hook 绑定，且旧树已标记停用）、`setup_env.py` / `test_connection.py`（抽取模型配置与连通性）、`backfill_codex.py`（历史抽取入队）均不迁入。
- **App 构建**依赖本机签名身份与 `signing-certificate.pem`；无人值守安装或跨机器分发需要另行提供签名发布资产。
- **未在真机执行正式切换**：本阶段只做了临时 HOME 的隔离安装、重复安装、检查与回退验证；本机现有运行目录与配置未改动。
- **发布树生成脚本 `scripts/release.py`** 与 CI 工作流尚未建立；`pmp` 的整理与替换由后续阶段处理。
