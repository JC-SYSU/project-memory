# Claude Code 侧组件

本目录收编记忆宫殿在 Claude Code 侧的源码，以及它们在客户端的归属。安装器写入的运行期路径见 [`INSTALL.md`](../../INSTALL.md)。

| 组件 | 源码 | 客户端入口 / 配置 |
|---|---|---|
| 压缩 mod（`session.compact`，替换主会话摘要） | `session-snapshot-compact/`（`hooks/register.js` 桥接 + `native/` Rust builder） | 从 `~/.claude/skills/` 以 skills-dir 插件加载（本机为软链 → 本目录）；编译产物安装在 `~/.claude/hooks/bin/claude-session-snapshot-compact` |
| 召回提醒 hook（`SessionStart`） | `hooks/palace-session-reminder.sh` | `~/.claude/settings.json` 的 `SessionStart` 调用 `~/.claude/hooks/palace-session-reminder.sh`（软链 → 本目录）。仅当当前项目存在 `.memory-palace/memory-palace.sqlite3` 且不是 resume 时输出一条提醒；提醒文字取自 `src/memory_palace/recall_common.py` |
| 会话读取路由 hook（`PreToolUse`，可选） | `hooks/route-session-read.sh` | `~/.claude/settings.json` 的 `PreToolUse`（匹配 `Bash\|Read\|Grep\|Glob`）调用 `~/.claude/hooks/route-session-read.sh`（软链 → 本目录）。拦截直接读取原始会话文件并指向 `memory_read_session`；运行需要 `jq` |
| MCP 召回服务 | `../../src/memory_palace/recall_mcp_server.py` | `~/.claude.json` 的 `mcpServers.memory-palace-recall` 指向一个用户级 wrapper（本机为 `~/.local/bin/cc-memory-palace-recall`）：先 `cd "$CLAUDE_PROJECT_DIR"` 再 exec `python3 -B <仓库>/src/memory_palace_recall_mcp_server.py`（兼容壳 → `memory_palace.recall_mcp_server`）。服务启动时把 cwd 绑定为项目库，因此需要 wrapper 先切换目录 |

`hooks/` 下的脚本不写死用户名：提醒脚本按 `${HOME}/.codex/project-memory/rust-rewrite/...` 定位 `recall_common.py`（安装器生成的副本改为 `${HOME}/.claude/memory-palace/...`）；读取路由的豁免目录按 `$HOME` 下的 `.codex/project-memory` 与 `project-memory-public` 匹配。

本目录暂不放示例配置：旧公共树的 `templates/claude.example.json` 与 `claude.settings.hooks.example.json` 仍含已退役的 `PreCompact`/`SessionEnd` 抽取 hook 和旧 wrapper 命名，不适用于当前版本；待安装器迁入后按实际写入内容生成模板。当前本机配置的结构摘录：

```json
{
  "hooks": {
    "SessionStart": [{ "hooks": [{ "type": "command", "command": "<HOME>/.claude/hooks/palace-session-reminder.sh", "timeout": 5 }] }],
    "PreToolUse": [{ "matcher": "Bash|Read|Grep|Glob", "hooks": [{ "type": "command", "command": "<HOME>/.claude/hooks/route-session-read.sh" }] }]
  }
}
```

MCP 条目为 `"memory-palace-recall": { "type": "stdio", "command": "<HOME>/.local/bin/cc-memory-palace-recall", "args": [] }`（合并进 `~/.claude.json` 的 `mcpServers`）。
