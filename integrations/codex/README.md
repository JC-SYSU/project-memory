# Codex 侧组件

本目录记录记忆宫殿在 Codex 侧的组件归属。Codex 侧现役组件共两处：每轮的召回提醒 hook，以及压缩时的快照 hook；两者都指向 [MCP 召回服务](../../src/memory_palace/recall_mcp_server.py)。安装器写入的运行期路径见 [`INSTALL.md`](../../INSTALL.md)。

## 源码归属

| 组件 | 源码 | 安装产物 / 入口 |
|---|---|---|
| 压缩快照 hook（`SessionStart`，匹配 `^compact$`） | `native/transcript/src/bin/codex-session-snapshot-compact-hook.rs` | 已安装二进制 `~/.codex/hooks/bin/codex-session-snapshot-compact-hook`；由 `native/transcript/` 构建安装 |
| 召回提醒 hook（`UserPromptSubmit`） | `src/memory_palace/codex_recall_hook.py` | 以 `python3 -B -m memory_palace.codex_recall_hook` 运行（包安装后）；本机 `~/.codex/hooks.json` 目前仍指向顶层兼容壳 `src/codex_recall_prompt_hook_runner.py`，转发到同一模块 |
| MCP 召回服务 | `src/memory_palace/recall_mcp_server.py` | `~/.codex/config.toml` 的 `[mcp_servers.memory_palace_recall]`；以 `python3 -B -m memory_palace.recall_mcp_server` 或兼容壳 `src/memory_palace_recall_mcp_server.py` 启动 |
| 客户端配置 | 由安装器写入 | `~/.codex/hooks.json`（hooks）与 `~/.codex/config.toml`（MCP servers 等）；写入内容见 `INSTALL.md` |

兼容壳（`src/codex_recall_prompt_hook_runner.py`、`src/memory_palace_recall_mcp_server.py`）只负责把旧入口转发到 `src/memory_palace/` 包内模块；安装器切换配置后删除。

## 示例配置（`templates/codex/`）

- [`hooks.example.json`](../../templates/codex/hooks.example.json)：合并进 `~/.codex/hooks.json` 的 `hooks` 对象。只保留两项现役 hook：
  - `UserPromptSubmit` → `<PYTHON> -B -m memory_palace.codex_recall_hook`（每轮注入召回提醒，timeout 5s）。
  - `SessionStart`（`^compact$`）→ `<HOME>/.codex/hooks/bin/codex-session-snapshot-compact-hook`（回填压缩快照，`additionalContextLimit: 0`）。
- [`config.mcp.example.toml`](../../templates/codex/config.mcp.example.toml)：追加到 `~/.codex/config.toml` 的 `[mcp_servers.memory_palace_recall]`，只含 `command`、`args` 与两个超时。

占位符：`<PM_REPO>` 为仓库检出路径，`<PYTHON>` 为装好 `pyproject.toml` 依赖的 Python 解释器，`<HOME>` 为用户主目录。模板里的 `-m memory_palace.*` 形式要求包可导入（例如在 `<PM_REPO>` 执行 `<PYTHON> -m pip install -e .`）；不安装包时改用上面列出的兼容壳脚本路径（脚本所在目录会进入 `sys.path`）。

已退役、**未**放进模板的内容：`PreCompact` / `SessionEnd` 抽取 hook、旧抽取 worker、`PROJECT_MEMORY_*` 模型服务环境变量透传（这些只属于已删除的后台抽取链），以及 `token_budget` 开关。召回分支由服务进程环境变量 `MEMORY_RECALL_BRANCH` 决定，默认且唯一可用值为 `snapshot`；其他值启动后 fail-closed。

Codex 压缩 hook 在本机已启用，公共发布默认不包含这条路径（状态见 `docs/PROJECT_MAP.md` 的组件表）。
