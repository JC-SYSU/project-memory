# 记忆宫殿项目地图 · 压缩链路更新于 2026-12-14，语言选型建议 2026-12-29

本文是当前系统的权威结构图，覆盖开发树、运行链、数据存放位置、对外契约和发布状态。旧的 `archive/ARCHITECTURE_MAP.md` 描述的是已放弃的 Rust crate 重写，只保留历史参考价值。

## 0. 路径与状态约定

| 名称 | 本机路径 | 说明 |
|---|---|---|
| `$DEV` | `~/.codex/project-memory/rust-rewrite` | 开发树，Git 根；当前运行链的源码在这里 |
| `$PRIVATE` | `~/.codex/project-memory` | 私有运行数据、备份、实验记录所在的父目录 |
| `$PUBLIC` | `~/project-memory-public` | 对外 GitHub 发布树，远端 `JC-SYSU/project-memory` |
| `$SHARED_DB` | `~/Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite` | 淘记记与 MCP 共用的脱壳快照库 |
| `$APP` | `/Applications/记忆宫殿.app` | 签名安装的淘记记；Helper 在 `Contents/Helpers/SnapshotBackend` |
| `$CODEX_HOME` | `~/.codex` | `config.toml`、`hooks.json`、会话源目录 |
| `$CLAUDE_HOME` | `~/.claude` | `settings.json`、`.claude.json`、skills/mods、会话源目录 |

状态标记：

- **生产**：当前本机运行链的一部分。
- **随发布**：下一版 GitHub 发布应带上的组件；当前公共树可能尚未包含。
- **实验**：验证过，但不在默认安装/运行链。
- **遗留**：保留作历史参考，不接入当前运行链。
- **私有**：本机数据、凭据或实验产物，不进入公开仓库。

## 1. 系统总览

```
Codex 会话源 ─┐
Claude Code 会话源 ─┤
        │
        └─► 读路径：共享 Rust 快照后端 ─► $SHARED_DB ─┬─► MCP memory_recall（snapshot 分支）
                                                       └─► 淘记记 GUI 阅读器

Claude Code 压缩 ─► session.compact（mods API）
                    └─► JS 桥接 register.js ─► Rust builder（~/.claude/hooks/bin/）
                        └─► 完整快照 ~/.claude/session-snapshots/<session-id>/
Codex 压缩（本机）──► token_budget + SessionStart(compact)（已启用）
```

当前只剩原文阅读链：把完整脱壳会话存进 `$SHARED_DB`，供 MCP 召回和淘记记阅读；上游是客户端原始会话，原始 JSONL 不是召回或阅读的直接返回体。旧记忆抽取写路径（队列/抽取/窗口提交）已于 2026-12-29 第 3 步退役删除，旧项目库数据保留但不再更新。

> 本机两端均已启用快照压缩。Claude Code 使用 JS 桥接和 Rust builder。Codex 使用受信 Rust hook，公共安装默认关闭。详见[压缩组件与验收](COMPACTION_SNAPSHOT_2026-12-12.md)。

## 2. 三层真相

| 层 | 内容 | 位置 | 是否可重建 |
|---|---|---|---|
| 原始会话源 | Codex/Claude Code 客户端写出的 JSONL | `~/.codex/sessions`、`~/.codex/archived_sessions`、`~/.claude/projects` | 否，客户端所有 |
| 脱壳快照 | 深度脱壳后的可见用户/助手正文、会话元数据 | `$SHARED_DB`（完整正文）；`<project>/.memory-palace/session-snapshot-recall-fts-v2.sqlite3`（本地 FTS 投影，只索引每条前 4k） | 可从源重建；投影可删除重建 |
| 记忆记录 | 抽取出的 Record、Evidence、ReviewItem（已退役，仅遗留数据保留） | `<project>/.memory-palace/memory-palace.sqlite3` | 不再写入；旧库数据保留 |

## 3. 组件清单

### 3.1 会话源与采集

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| Codex UserPromptSubmit hook | `$DEV/src/memory_palace/codex_recall_hook.py`（`~/.codex/hooks.json` 仍指向兼容壳 `src/codex_recall_prompt_hook_runner.py`） | 每轮提醒，指向当前 MCP 召回规则 | 生产 |
| Codex 自动 intake 过滤 | `$DEV/src/memory_palace/codex_auto_intake.py` | 排除 subagent/exec rollout（供索引与召回使用） | 生产 |
| Claude Code Windows 入口 | `$PUBLIC/cc-integration/cc_windows_entry.py` | Windows 下的 MCP/hook 入口 | 随发布（公共树未提交） |
| Claude Code 召回提醒 | `$CLAUDE_HOME/hooks/palace-session-reminder.sh` | 有库、非 resume 的 SessionStart；与 Codex 共用 `recall_common.REMINDER` | 本机生产，发布树另行同步 |
| 会话读取路由 | `$PUBLIC/cc-integration/route_session_read.sh` | 拒绝直接读原始会话，指向 `memory_read_session` | 生产（可选） |
| 分支读取（fork 注册表读侧） | `fork_registry.py`；测试 `tests/test_branch_drop.py` | 读取 `.memory-palace/forks/`，丢弃 Codex 父会话废弃尾段 | 生产（写侧已退役） |
| Codex 采集/抽取入口 | `codex_precompact_hook_runner.py`、`codex_sessionend_hook_runner.py`、`manual_codex_intake.py`、`codex_precompact_adapter.py`、`codex_sessionend_adapter.py` 等 | 原始会话 → Capture/Job → 抽取 | 已退役（2026-12-29 第 3 步删除） |
| Claude Code 写路径 | `$PUBLIC/cc-integration/cc_capture_hook_runner.py`、`cc_transcript_compiler.py` | PreCompact/SessionEnd 编译并入队 | 已退役（公共树另行处理） |
| 手工/历史回填 | `$PUBLIC/scripts/backfill_codex.py`、`cc_backfill_driver.py` | 扫描历史会话，确认后入队 | 已退役（公共树另行处理） |

### 3.2 路径与会话导出

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| 项目状态与路径 | `src/memory_palace/project_paths.py` | 项目键、`.memory-palace/` 路径、Codex 会话元数据 | 生产 |
| 会话列表/导出 | `src/memory_palace/sessions_cli.py`（`python -m memory_palace.sessions_cli`；兼容壳 `src/memory_palace_sessions.py`） | 会话导出、列表 | 生产 |
| 诊断日志 | `src/memory_palace/diag_log.py`（`log_event`） | 各运行组件写 `/tmp/memory-palace-logs/<component>.jsonl`（`MEMORY_PALACE_DIAG_DIR` 可覆盖），只记元数据，异常吞掉不影响主流程 | 生产（2026-12-30 起） |
| 队列与抽取 | `job_queue.py`、`capture_store.py`、`capture_job_registration.py`、`worker_orchestrator.py`、`segmenter.py`、`preparation.py`、`window_commit.py`、`extraction_core.py`、`candidate_validator.py`、`memory_palace_worker_runner.py`、`src/prompts/extraction_system.txt` | 冻结 Capture、Job 队列、Drainer、窗口、抽取与校验 | 已退役（2026-12-29 第 3 步删除） |

### 3.3 项目记忆库

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| 项目 SQLite | `<project>/.memory-palace/memory-palace.sqlite3` | `records`、`evidence`、`review_items`、`session_cursor`、`model_usage`、`audit_events`、`window_commit_markers`、`extraction_jobs` | 遗留数据（代码已退役；旧库保留。App 的项目列表/时间仍只读其中记录时间元数据，记忆页与来源预览已移除） |
| Capture 冻结区 | `<project>/.memory-palace/captures/` | 不可变来源副本 | 遗留数据（代码已退役，旧库保留；当前无读取入口） |
| 记录检索 | 旧抽取记录分支 | 已退役并删除；旧库数据保留 | 遗留数据 |

### 3.4 共享脱壳快照后端

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| Rust 快照核心 | `$DEV/native/transcript/src/snapshot.rs`、`snapshot_backend.rs`、`discover.rs`、`parse.rs` | 发现、脱壳、事务提交、回执 | 生产 |
| 独立 Helper | `.../src/bin/snapshot-backend.rs` → `$APP/Contents/Helpers/SnapshotBackend` | MCP 与外部调用入口；`refresh HOME PROJECT`；只读会话 JSONL 与共享缓存库，不依赖旧抽取库/captures | 生产；唯一保留的旧后端遗产 |
| 共享库 | `$SHARED_DB` | 完整脱壳正文、源清单、revision、epoch、状态、刷新账本 | 生产 |
| MCP 快照召回 | `$DEV/src/memory_palace/session_snapshot_recall.py` | 刷新、派生 FTS、4k 索引、8k 首读、稳定地址 | 生产 |
| 本地投影 | `<project>/.memory-palace/session-snapshot-recall-fts-v2.sqlite3` | 召回时增量同步的派生索引；可重建 | 生产 |
| 半写短等 | `session_snapshot_recall.py` | 2 秒窗口；超时 `snapshot_not_ready; retry` | 生产 |

规则：正文只由 Rust 后端写；`ready` 回执只在完整事务提交后发出；半写/解析失败/刷新中变化不覆盖旧正文；源删除保留最后一个成功版本；同一时刻只有一个快照写者。淘记记的 `PalaceTitles.swift` 仍有一条 GUI 标题写路径，发布与升级时不能让新旧两代 App 同时写库。

### 3.5 MCP 召回服务

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| 生产 MCP 入口 | `$DEV/src/memory_palace/recall_mcp_server.py`（`~/.codex/config.toml` 与 `cc-memory-palace-recall` 仍指向兼容壳 `src/memory_palace_recall_mcp_server.py`） | stdio MCP；Codex/Claude Code 共用 | 生产 |
| 分支开关 | 服务进程环境变量 `MEMORY_RECALL_BRANCH` | 只载入 [snapshot](MEMORY_RECALL_SNAPSHOT.md)（唯一召回分支）；未设置或 `snapshot` 正常，其他值（含 `extracted_records`）fail-closed 不召回 | 生产 |
| `memory_recall` | 同上 | [召回契约](MEMORY_RECALL_CONTRACT.md)（当前仅 `snapshot` 单分支）：四组关键词；返回 Record 形状 | 生产 |
| `memory_list_sessions` / `memory_read_session` | `session_browser.py`、`session_export.py`、`cross_project_access.py`、`macos_user_authorization.py`、`UpstreamApproval.swift` | 会话列表与干净对话导出；[跨项目读取须绑定单一目标并经本机系统授权](CROSS_PROJECT_SESSION_ACCESS.md) | 生产 |
| `memory_search_slices` / `memory_read_slice` | `session_slice_index.py` | 实验性切片检索与读取 | 实验 |

### 3.6 淘记记 GUI

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| 主 App | `$DEV/apps/MemoryPalaceReader/*.swift` | 项目 → 会话 → 可见对话浏览、继续会话（记忆页与来源证据预览已于 2026-12-30 退役） | 生产 |
| 原生会话后端 | `$DEV/native/transcript/` | 发现、脱壳、读取、索引、共享快照 | 生产 |
| 共享 SnapshotBackend | `$DEV/native/transcript/src/bin/snapshot-backend.rs` | 随 App 签名发布 | 生产 |
| 渲染资源 | `Rendering/`、`ClientIcons/` | 离线 Markdown、客户端图标 | 生产 |
| 构建 | `build.sh` | macOS 15+、Swift、Cargo、固定签名身份 `Memory Palace Local Signing`；产物 `build/rust-reader/记忆宫殿.app` | 生产 |
| 安装/发布 | `publish.sh` | 校验签名、原子替换 `$APP`、正常退出旧进程 | 生产 |
| 测试 | `$DEV/native/transcript/Tests/check.sh`、`tests/run_isolated_acceptance.py`；本机生产门控 `~/.codex/project-memory/tests/run_production_gate.py` | 发布包签名/无 Python 校验；隔离验收会先构建并跑 Rust 单测再跑全部离线测试；本机门控另查真实配置、hook、已安装后端与两个客户端的压缩组件 | 生产 |

App 发布包不携带 Python；旧 Python 开发差分测试已于 2026-12-29 第 3 批整套退役。

### 3.7 上下文压缩组件

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| Claude Code 快照压缩 mod | `~/.claude/skills/session-snapshot-compact/`（源码建议发布到 `$PUBLIC/cc-integration/session-snapshot-compact/`）；Rust builder 源码在 `native/`，二进制安装到 `~/.claude/hooks/bin/claude-session-snapshot-compact` | `session.compact` 返回会话快照，跳过摘要模型；JS 只做桥接，渲染/预算/截断/落盘在 Rust | 生产（本机已安装；Rust 版手动/自动压缩、预算覆盖均已验证） |
| Codex 快照压缩 hook | `native/transcript/src/bin/codex-session-snapshot-compact-hook.rs`；安装到 `~/.codex/hooks/bin/`；`~/.codex/hooks.json` + `config.toml` | `token_budget` + `SessionStart(compact)` 回填共享快照；Rust 直接调用后端 | 生产（本机已启用；under-development） |
| Codex 压缩快照实验 | 本机临时实验目录（不在仓库） | 0.165/0.177.1 验证依据 | 实验（本机部署依据；公共发布未默认包含） |

Claude Code mod 只处理主会话；子代理/fork 的压缩保留正常摘要。内部链路是 `hooks/register.js`（桥接：事件 JSON 按 ≤3.5 MB 分片写入 `~/.claude/session-snapshots/.inbox/`，用 `$.process.run` 调二进制）→ `native/src/main.rs`（Rust builder：以会话 transcript jsonl 为主源全量重建并过滤 rewind 废弃分支，`e.messages` 增量先轮询 1 秒等落盘、再走 hidden 白名单追加；50,000 字符固定预算、前向截断、单文件全量落盘、`last-compaction.json` 含 increment/transcriptWait 观测字段，并写 `/tmp/memory-palace-logs/cc-compact.jsonl`）。二进制缺失或桥接失败时返回 `{ skip }`，压缩保持原对话、不生成摘要。源码唯一副本目前在安装目录；发布时按打包清单复制到 `cc-integration/session-snapshot-compact/`，并构建安装二进制。Codex 本机已启用 Rust hook；公共发布默认不包含这条路径。

### 3.8 安装、发布与文档

| 组件 | 位置 | 作用 | 状态 |
|---|---|---|---|
| 公共安装器 | `$PUBLIC/scripts/install.py`、`install_codex.py`、`install_claude.py` | 核心、Codex/CC hooks、MCP、continue-session skill | 生产（不含新组件） |
| 环境向导 | `$PUBLIC/scripts/setup_env.py`、`test_connection.py` | 四元组配置与连通性探针 | 生产 |
| 公共文档 | `$PUBLIC/README*.md`、`INSTALL*.md`、`cc-integration/README.md` | 面向用户的说明 | 生产（需随新版更新） |
| 开发文档 | `$DEV/docs/` | 决策、实验、验收记录 | 本机 |
| 发布树 | `$PUBLIC` | GitHub 推送源 | 生产 |

## 4. 数据、配置与存储位置

| 数据/配置 | 路径 | 说明 |
|---|---|---|
| Codex 会话源 | `~/.codex/sessions`、`~/.codex/archived_sessions`（`.jsonl`/`.zst`） | 只读 |
| Claude Code 会话源 | `~/.claude/projects/<encoded-cwd>/*.jsonl` | 只读 |
| 项目记忆库 | `<project>/.memory-palace/memory-palace.sqlite3` | 遗留（2026-12-29 第 3 步已删代码，旧库数据保留） |
| 项目 Capture | `<project>/.memory-palace/captures/` | 遗留（2026-12-29 第 3 步已删代码，旧库数据保留） |
| 本地快照 FTS | `<project>/.memory-palace/session-snapshot-recall-fts-v2.sqlite3` | 派生；4k 索引 |
| 共享快照库 | `$SHARED_DB` | 完整正文；明文缓存；不是系统备份 |
| Claude Code 压缩快照 | `~/.claude/session-snapshots/<session-id>/` | Rust builder 写；快照单文件全量 + `last-compaction.json`；桥接输入暂存于 `.inbox/`（builder 读完删除，残留超 1 小时由后续运行清理） |
| 会话导出临时文件 | `/tmp/memory-palace-sessions/` | 3 天清理；600 权限 |
| Codex 配置 | `~/.codex/config.toml`、`~/.codex/hooks.json` | MCP、hooks、信任状态 |
| Claude Code 配置 | `~/.claude/settings.json`、`~/.claude.json` | hooks、MCP |
| 模型服务四元组 | `PROJECT_MEMORY_API_KEY`、`PROJECT_MEMORY_BASE_URL`、`PROJECT_MEMORY_MODEL`、`PROJECT_MEMORY_REASONING_EFFORT` | 只在环境变量中，不写仓库 |
| 召回分支 | `MEMORY_RECALL_BRANCH` | `snapshot`（默认且唯一）；其他值 fail-closed |
| 快照后端覆盖 | `MEMORY_SNAPSHOT_BACKEND` | 非 App 安装路径时使用 |
| 压缩预算 | `SESSION_SNAPSHOT_COMPACT_MAX_CHARS` | Claude Code mod 的上下文预算 |
| 备份 | `$PRIVATE/backups/` | 含共享快照库备份、旧 App、cutover 记录；私有 |

## 5. 运行路径

### 5.1 记忆抽取链（已退役）

2026-12-29 第 3 步删除全部抽取/队列/窗口提交代码后，该链不再运行；旧项目库与 Capture 数据保留但不再更新。

```
（已退役）
客户端 hook（Codex：PreCompact/SessionEnd；Claude Code：PreCompact/SessionEnd）
  → 适配器编译可见消息
  → Capture 冻结
  → 项目 Job（queued）
  → Drainer 串行消费
  → 分段/窗口准备
  → 抽取模型（强制工具调用）
  → 候选校验/证据
  → 项目 SQLite（records/evidence；不合格进 review_items）
```

### 5.2 原文阅读链

```
会话源文件
  → Rust SnapshotBackend refresh（发现/脱壳/事务提交）
  → $SHARED_DB（ready/deferred 回执）
  → MCP 召回：4k 索引投影 + 8k 首读 + 稳定地址
  → agent 读取命中消息；超长消息按地址续读
淘记记：同一 $SHARED_DB → 项目/会话列表 → 可见对话/记忆/来源预览
```

### 5.3 压缩链

```
Claude Code：session.compact（manual/auto）
  → builder 按 session_id 从 ~/.claude/projects/*/<sid>.jsonl 全量重建（超时 1 秒轮询等待落盘）
  → e.messages 增量仅补 jsonl 尚缺内容（白名单），完整快照写入 ~/.claude/session-snapshots
  → 返回 { messages }，不调用 next（不生成摘要）
Codex（本机已启用）：token_budget + SessionStart(compact)
  → Rust hook 刷新共享库，按项目、客户端和会话 ID 读取已就绪正文
  → 全文写入 ~/.codex/session-snapshots/<session>/，同级根目录记录 hook-log.jsonl；同一记录追加到 /tmp/memory-palace-logs/codex-compact.jsonl（MEMORY_PALACE_DIAG_DIR 可覆盖）
  → 默认内联 35,000 字符（2026-12-29 上调），超预算保留末尾和全文路径
  → additionalContext 注入下一次请求
```

## 6. 对外契约

- [`memory_recall(query_groups)` 召回契约](MEMORY_RECALL_CONTRACT.md)：`snapshot` 是唯一召回分支；启动时按 `MEMORY_RECALL_BRANCH` 载入实现和 `initialize.instructions`，重连生效；非 `snapshot`（含已退役的 `extracted_records`）视为配置无效，`memory_recall` 报 `memory_recall_branch_invalid`；该设置下 `tools/list` 与 schema 固定不变。
- `snapshot` 按消息检索，组内词面 OR，另有对象词通道；`summary` 是可能截断的消息正文。旧 `extracted_records` 分支已退役删除。
- Codex MCP 名称：`memory_palace_recall`；Claude Code MCP 名称：`memory-palace-recall`。
- 共享快照库的 `ready` 回执只在事务提交后发出；MCP 不返回部分结果，也不拿旧快照冒充最新。
- 淘记记与 MCP 共享 `$SHARED_DB`；同一时刻只能有一个快照写者。旧 App 会清理失去源文件的快照，不能与新后端同时运行。

## 7. 状态矩阵与发布处理

| 组件 | 当前状态 | 公共树 | 下一版处理 |
|---|---|---|---|
| Python 核心（抽取/队列/存储） | 已退役（遗留数据保留） | 已有 | 不新增；仅保留读取/快照/会话模块 |
| Codex hooks + MCP | 生产 | 已有 | 保持；安装器补新模块/依赖 |
| Claude Code CC 集成 | 生产 | 已有 | 保持；Windows 未提交改动先审 |
| 共享快照后端 + Helper | 生产 | 无 | 新增 `apps/` 源码与/或签名 App 发布件 |
| MCP snapshot 分支 | 生产 | 无 | 同步 `session_snapshot_recall.py`、MCP server、测试 |
| 淘记记 GUI | 生产 | 无 | 新增源码 + 签名 App Release 资产 |
| Claude Code 压缩 mod | 生产（本机，Rust 版） | 无 | 新增 `cc-integration/session-snapshot-compact/`（含 `native/` Rust crate）与二进制构建/安装步骤 |
| Codex 快照压缩 hook | 本机已启用；under-development | 无 | 本机验证；公共发布默认不安装，等独立验收 |
| Codex 压缩实验 | 实验 | 无 | 本机部署依据；不单独发布 |
| 旧 Rust crates | 已删除 | 无 | 2026-12-29 第 2 批清理（`crates/`、根 `Cargo.toml`/`Cargo.lock` 与旧发布脚本） |
| 旧 App/旧库 | 遗留 | — | 不发布；升级时备份、禁止双写 |

## 8. 本轮新增/变更（2026-12-12）

- 共享 Rust 快照后端上线；淘记记与 MCP 共用 `$SHARED_DB`。
- `memory_recall` 默认分支切到 `snapshot`；旧 `extracted_records` 保留为内部回退（已于 2026-12-29 随抽取退役删除）；工具契约不变。
- 半写会话短等 2 秒；超时明确报错；正常请求不等待。
- 新增本地快照 FTS 投影、稳定消息地址、4k/8k 预算。
- 新增 Claude Code `session-snapshot-compact` mod；手动/自动压缩均通过真实会话验证。
- Claude Code 压缩 mod 改为 Rust 实现：`hooks/register.js` 只做桥接，快照渲染/预算/截断/落盘在 `native/src/main.rs`；二进制安装到 `~/.claude/hooks/bin/claude-session-snapshot-compact`。`cargo test` 6/6、`claude plugin test` 4/4，真实手动与自动压缩均通过。
- Codex 压缩与跨会话召回可独立切换。更改 MCP 召回分支不会关闭快照压缩。
- 新增/更新的实验文档：`SHARED_SNAPSHOT_BACKEND_2026-12-12.md`、`SNAPSHOT_WAIT_EXPERIMENT_2026-12-12.md`、`DESHELLED_SNAPSHOT_*`、`SLICE_*`、`SESSION_SEARCH_REPLAY_*`。

## 9. 发布前必须补齐的缺口

公共发布已不在当前维护范围（2026-12-30 决定，相关规划已归档到 `archive/release-planning-2026-12-12/`）。以下保留当时记录，其中第 1 项事实已变：

1. `$DEV/apps/MemoryPalaceReader` 现已纳入开发树 Git（75 个 tracked 文件），`git status` 干净。
2. 公共 `src/` 没有 `session_snapshot_recall.py`、`session_slice_index.py` 等新模块；公共 `requirements.txt` 没有 `jieba`，而新召回模块直接 import 它。
3. 公共安装器没有安装 App/Helper、没有安装 Claude Code 压缩 mod、没有处理 `MEMORY_SNAPSHOT_BACKEND` 或非 macOS 平台。
4. App 构建依赖本机签名身份 `Memory Palace Local Signing`；无人值守安装必须走签名 Release 资产，或在文档中明确要求本机已有该身份。
5. `snapshot` 是唯一召回分支且依赖 Rust Helper；Linux/Windows 没有 App，只能另外构建 `snapshot-backend`（尚未验证/发布）。
6. 公共 `INSTALL.md` 只覆盖核心；需要合并下一版安装步骤、验收项和回退说明。
7. Codex 快照压缩本机已启用，公共安装仍默认关闭。发布前需独立验收。

## 10. 语言选型与迁移建议（2026-12-29，建议稿，未裁决）

本节记录“不考虑重构工作量时，各组件用什么语言实现最合适”的结论，供后续迁移排期参考。它描述目标形态，不改变第 3 节各组件“当前状态”列。总原则：每次事件新起进程的入口、常驻服务和数据写路径用 Rust；需要 Apple 框架的界面与系统授权用 Swift；被宿主接口强制或生态成熟的两处保留 JS；一次性运维脚本保留 Python。

| 组件面 | 建议语言 | 理由 |
|---|---|---|
| Hook 入口（Codex UserPromptSubmit/压缩 hook、Claude Code SessionStart 提醒与压缩 mod、读取路由） | Rust 单二进制 | 每次事件新起进程，超时 3–5 秒；无解释器与 venv 依赖；与快照后端共用 JSONL/zstd/SQLite 代码。读取路由现用 shell+jq 可行，Rust 可去掉 jq 依赖 |
| MCP 召回服务（snapshot 召回、会话读取、切片检索） | Rust | stdio 常驻、契约固定；预算、分词、FTS 与快照后端共用实现；召回启发式做成独立模块，实验用脚本跑对比 |
| 共享快照后端与压缩 builder（CC native、Codex hook） | 保持 Rust | 唯一写者、事务提交、Swift FFI、多端复用、跨平台；CC builder 建议并入同一 workspace 共用脱壳与存储代码 |
| 淘记记 GUI | Swift | macOS 原生界面；解析与索引继续走 Rust FFI |
| Markdown 渲染 | 保留 WebView + markdown-it.js | CommonMark 表格、代码块、链接处理成熟，换实现收益低 |
| `PalaceTitles.swift` 标题写库 | 并入 Rust 后端 | 关闭“正文/标题只由 Rust 写”的缺口，保持同一时刻单一写者 |
| macOS 系统授权（`UpstreamApproval`、`macos_user_authorization`） | Swift CLI | 直接调用 LocalAuthentication、AuthorizationServices、Security；Rust 需要 objc 绑定或多包一层 helper |
| Claude Code mod 的 `register.js` | 保持 JS | Claude Code mods API 只接受 JS 模块；保持薄桥接，逻辑在 Rust 二进制 |
| 一次性运维/实验脚本（清理、基准、分析；如 `tools-archive/`） | 保留 Python | 输入格式杂、改得快、不在延迟路径上，只调用库、二进制或只读 SQLite |

历史说明：`crates/memory-*` 旧 Rust 重写已于 2026-12-29 随第 2 批清理删除，契约与当前生产不同，不再保留代码。

## 11. 相关文档

- `archive/CLEANUP_ORDER_2026-12-29.md`：抽取退役后的四批清理记录（已完成）。
- `COMPACTION_SNAPSHOT_2026-12-12.md`：Claude Code mod、Codex 本机部署与隔离实验记录。
- `SHARED_SNAPSHOT_BACKEND_2026-12-12.md`、`SNAPSHOT_WAIT_EXPERIMENT_2026-12-12.md`：共享后端与短等的验收细节。
- `DESHELLED_SNAPSHOT_RETRIEVAL_MATRIX_RESULTS_2026-12-12.md`：召回参数与路由决策。
- `archive/slice-retrieval/`：切片检索实验与踩坑记录（后续优化参考）。
- `archive/ARCHITECTURE_MAP.md`：历史 Rust crate 地图（已过时，只作参考）。
