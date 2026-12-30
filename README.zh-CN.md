[English](README.md) · [系统地图](docs/PROJECT_MAP.md)

# 记忆宫殿 · Project Memory

记忆宫殿让之前的编程对话还能继续用。Codex 和 Claude Code 可以检索同一项目里过往会话的可见消息、按会话 ID 读出某场会话，并在上下文压缩时带着已有内容继续工作，无需再让模型生成摘要。

## 包含什么

- **基于 MCP 的整片召回** — 一个 stdio MCP 服务（`memory-palace-recall`）同时供 Codex 与 Claude Code 使用，提供五个工具：`memory_recall`（在脱壳会话快照中按消息检索）、`memory_list_sessions` 与 `memory_read_session`（查找会话、导出干净的 Markdown），以及实验性的切片工具 `memory_search_slices` 和 `memory_read_slice`。召回只有 `snapshot` 一个分支：Rust 后端把完整脱壳对话刷新进本机共享的 SQLite 快照库，召回为每条消息的开头建索引（默认单条约 4,000 tokens、单次合计约 8,000 tokens）。原文只留在本机，召回本身不调用模型。
- **会话快照与压缩** — Codex 侧由 Rust hook 监听 `SessionStart`（`^compact$`），刷新共享快照库、把全文保存到 `~/.codex/session-snapshots/`，并把预算内的内容作为 `additionalContext` 注入。Claude Code 主会话由 `session-snapshot-compact` mod 接管压缩：薄 JS 桥接调用 Rust builder，写入完整快照并返回预算内的替换消息，取代默认摘要。快照只保留可见的用户与助手正文。
- **淘记记（记忆宫殿阅读器）** — macOS 15+ 的原生 SwiftUI 阅读器，按项目、会话、可见对话浏览，并与召回共用同一份共享快照库。

早先的后台抽取链（队列、worker、记录与复审条目）已退役；当前只有整片召回、快照压缩和阅读器在运行。

## 仓库结构

权威系统地图与组件清单见 [`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md)。

| 路径 | 内容 |
|---|---|
| `src/memory_palace/` | Python 包：召回 MCP 服务、快照召回、会话浏览与导出、切片索引、Codex 召回提醒 hook、会话 CLI。顶层 `src/*.py` 是兼容壳，待安装器迁走已装配置后删除。 |
| `native/transcript/` | 共享 Rust 快照后端（`snapshot-backend` helper）与 Codex 压缩 hook 的源码。 |
| `apps/MemoryPalaceReader/` | macOS Swift 阅读器 App；会话后端复用 `native/transcript`。 |
| `integrations/claude-code/` | Claude Code 压缩 mod 源码与 shell hooks，见其 [`README.md`](integrations/claude-code/README.md)。 |
| `integrations/codex/` | Codex 侧组件归属与说明，见其 [`README.md`](integrations/codex/README.md)。 |
| `skills/continue-session/` | `continue-session` skill，用于读取或接续指定会话。 |
| `templates/codex/` | Codex 的 hook 与 MCP 示例配置。 |
| `templates/claude/` | Claude Code 的 hook 与 MCP 示例配置。 |
| `scripts/` | 发布安装器（`install.py` 及 layout/config/check 模块）与隔离安装测试。 |
| `docs/` | 架构文档与契约；从 [`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md) 看起。 |
| `tests/` | Python 测试与隔离验收入口。 |
| `tools/` | 运维探针。`docs/archive/` 与 `tools-archive/` 是开发与实验历史，不属于发布内容。 |

## 本机依赖

- **Python 3.11+**，用于 MCP 服务、会话工具和 hooks（`pyproject.toml` 声明 `>=3.10`，本机运行环境为 3.11）。`pyproject.toml` 中的依赖：`mcp>=1.14.1,<2`、`pydantic>=2,<3`、`anyio>=4,<5`、`jieba==0.42.1`，以及 Python 低于 3.14 时的 `zstandard`。
- **Rust 与 Cargo**，用于构建共享快照后端与 Codex hook（`native/transcript/`），以及 Claude Code 压缩 builder（`integrations/claude-code/session-snapshot-compact/native/`）。
- **macOS 15+ 与 Swift/Xcode 工具链**，用于构建淘记记。签名 App 不携带 Python；构建使用本机签名身份 `Memory Palace Local Signing`（见 [`apps/MemoryPalaceReader/README.md`](apps/MemoryPalaceReader/README.md)）。

## 运行组件

**MCP 服务**

- Codex 读取 `~/.codex/config.toml` 中的 `[mcp_servers.memory_palace_recall]`，包安装后以 `python3 -B -m memory_palace.recall_mcp_server` 启动（本机当前配置仍指向兼容壳 `src/memory_palace_recall_mcp_server.py`）。
- Claude Code 读取 `~/.claude.json` 中的 `mcpServers.memory-palace-recall`。一个小的 wrapper 脚本先 `cd` 到 `$CLAUDE_PROJECT_DIR` 再 exec 同一个模块，因为服务会把启动目录绑定为项目库。

**Hooks 与 skill**

| 客户端 | Hook | 源码 / 入口 |
|---|---|---|
| Codex | `UserPromptSubmit`：每轮注入召回提醒 | `memory_palace.codex_recall_hook`（本机配置仍指向兼容壳 `src/codex_recall_prompt_hook_runner.py`） |
| Codex | `SessionStart`（匹配 `^compact$`）：写入并注入快照 | 已安装二进制 `~/.codex/hooks/bin/codex-session-snapshot-compact-hook`，源码在 `native/transcript/src/bin/codex-session-snapshot-compact-hook.rs` |
| Claude Code | `SessionStart`：仅当当前项目有库且非 resume 时每个新会话提醒一次 | `integrations/claude-code/hooks/palace-session-reminder.sh` |
| Claude Code | `PreToolUse`（`Bash\|Read\|Grep\|Glob`），可选：拦截直接读取原始会话文件并引导到 `memory_read_session` | `integrations/claude-code/hooks/route-session-read.sh` |

`continue-session` skill 在 `skills/continue-session/`。Claude Code 压缩 mod 在 `integrations/claude-code/session-snapshot-compact/`，从 skills 目录加载；其编译产物安装在 `~/.claude/hooks/bin/claude-session-snapshot-compact`。

Codex 示例配置在 [`templates/codex/`](templates/codex/)，Claude Code 示例配置在 [`templates/claude/`](templates/claude/)，使用占位符（`<PM_REPO>`、`<PYTHON>`、`<HOME>`）。已安装二进制与运行期数据位置见 [`INSTALL.md`](INSTALL.md)。

## 测试

```sh
python3 -B tests/run_isolated_acceptance.py
```

隔离验收使用临时 HOME 与合成数据：先构建 `native/transcript` 的 release 二进制、跑 Rust 单测，再跑 `tests/` 下全部测试。另有一份不在本仓库内的本机生产门控，额外检查真实客户端配置、hooks、已安装二进制与两端的压缩组件：`~/.codex/project-memory/tests/run_production_gate.py`。

## 安装

见 [`INSTALL.md`](INSTALL.md)：发布安装器（`scripts/install.py`）的预览/应用/检查/回退流程、客户端注册与当前限制。支持 macOS 与 Linux；Windows 暂未移植。请勿沿用旧公开版本的安装命令：组件路径与现役功能已经变化。

## 文档

[`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md) 是权威系统地图；`docs/` 下其余文档描述召回契约、快照后端、跨项目会话访问与压缩组件。

## 许可

MIT，见 [`LICENSE`](LICENSE)。第三方资源归各自权利人所有，例如 `apps/MemoryPalaceReader/Rendering/markdown-it-LICENSE`。
