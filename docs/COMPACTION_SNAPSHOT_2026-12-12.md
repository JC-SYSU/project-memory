# 上下文压缩快照组件 · 2026-12-12

截至 2026-12-14，本机 Claude Code 使用压缩 mod，Codex 使用 Rust 快照 hook。两端各自维护快照文件。Codex 的部署、验收与回退见 §2.4，隔离实验见 §2.3。

| 面 | 当前真实状态 |
|---|---|
| Claude Code | 已安装 `session-snapshot-compact` mod（Rust builder + JS 薄桥接）；压缩走快照，不生成摘要 |
| Codex Desktop（日常使用） | 已启用 `token_budget` 和 `SessionStart(compact)`，用户确认已使用，运行证据见 §2.1 |
| Codex 隔离实验 | 0.165 / 0.177.1 后端验证通过；本机部署依据；公共发布未默认包含 |

## 1. Claude Code：session-snapshot-compact mod

### 1.1 状态与位置

- 状态：**Rust 版已安装、已在本机真实会话验证（手动与自动压缩、预算覆盖均通过）**。
- 安装位置：`~/.claude/skills/session-snapshot-compact/`。
- 源码建议发布位置：`cc-integration/session-snapshot-compact/`（下一版公共树目前还没有）。
- 组成（2026-12-12 起为 Rust 实现）：

```
session-snapshot-compact/
├── .claude-plugin/plugin.json
├── hooks/hooks.json          # "modules": ["./register.js"]
├── hooks/register.js         # 薄桥接：序列化事件 → 调用 Rust 二进制 → 回传结果
├── native/                   # Rust builder（独立 crate）
│   ├── Cargo.toml
│   └── src/main.rs           # 渲染、预算、前向截断、落盘、运行记录
├── tests/snapshot-compact.test.ts
├── README.md
└── LICENSE

~/.claude/hooks/bin/claude-session-snapshot-compact   # 安装后的二进制
```

- 分工：`register.js` 只读 session id / context window / 环境变量，把事件 JSON 分片写入 `~/.claude/session-snapshots/.inbox/<nonce>/`（每片 ≤3.5 MB，低于 `$.fs.write` 的 4 MiB 限制），用 `$.process.run([bin, inbox], { timeoutMs: 25000 })` 调用二进制，再把 stdout 的 `{ messages }` / `{ skip }` 原样返回。Rust 侧读所有分片、拼接、解析，完成全部快照逻辑。

### 1.2 契约

- 注册 `on('session.compact', { trigger: ['manual','auto'] }, ...)`。
- **不调用 `next`**，直接返回来自 Rust builder 的 `{ messages: [...] }`。按 Claude Code 的 mods 类型契约，这等于由 hook 代替 core 作答，摘要模型不运行；`SessionCompacted.usage` 在 hook 代替 core 时为空。
- 返回一条 `role: 'user'` 的消息，正文是快照。`SessionMessage` 允许 `role`、`text`、`toolUses`；`toolUses: []`。
- 只处理主会话；`e.agentId` 存在时（子代理/fork 自己的 transcript）调用 `next(e)`，保留正常摘要。
- hook 失败时返回 `{ skip: ... }`，并且注册了 `.catch`，保证失败不会落回 core 的摘要路径。

### 1.3 快照内容与预算

- **2026-12-29 起为脱壳快照**：只保留用户消息和助手正文（`text`），工具调用与工具结果全部丢弃；无正文的纯工具消息不占条目。内联替换文本和完整快照文件同样脱壳。此前（12-12 至 12-29）Rust 版把 `tool_use` 输入 JSON 和 `tool_result` 原文渲染进快照，工具密集型会话的 40k 预算只够装最近几十条工具往来，原始任务和决策全部被前向截断省略；12-29 按用户原始裁决修复（与 Codex 侧"可见用户/助手消息"来源对齐），`cargo test` 7/7、`claude plugin test` 4/4、合成 inbox 端到端 probe 通过。
- **2026-12-29 二次修复（链式快照）**：实测 CC 2.1.358 第二次压缩时 `e.messages` 只含上次压缩之后的增量——此前历史与注入的 replacement 都不在其中（无新消息时甚至为空，触发 `no transcript messages` skip）。12-12 以来"输入是完整 transcript"的假设错误，导致第二次压缩丢全部历史。现 builder 每次压缩读取该会话目录最新一份快照，解析其消息段作为历史前缀，与本次增量合并成新全量快照；旧格式段在合并时剥除 `### tool_use`/`### tool_result` 子段；输入中本 mod 注入的 replacement 消息跳过防嵌套；旧快照读取失败时 fail closed 返回 skip（宁可不压缩，不静默丢历史）。`last-compaction.json` 新增 `totalSections`、`previousSnapshot`。边界：rewind/分支后旧快照可能含被回退的消息，未处理。验证：`cargo test` 10/10、`claude plugin test` 4/4、四轮链式 probe（首压→增量二压→三压→旧格式合并）通过。断链会话的一次性补救：为 d40fd4b6 会话生成 `snapshot-...-repair.md` 合并基准（1295 条旧快照脱壳得 19 个文本段 + 增量 3 段），原文件未动。
- **2026-12-29/30 起以会话 transcript 为准**：builder 按 session_id 找到 `~/.claude/projects/*/<sid>.jsonl`，每次从 jsonl 全量重建脱壳历史（按 `last-prompt.leafUuid` 回溯活动链，丢弃 rewind 废弃分支）；`e.messages` 增量仅补 jsonl 尚缺的消息，先最多轮询 1 秒等落盘，仍未出现才走白名单追加（jsonl 中出现过但被来源规则隐藏的记录——非 human origin、isMeta、isSidechain、命令包装、`<task-notification>` 等——以 hidden 集合整体排除）。仅当 transcript 缺失/不可读时才回退到上一份快照链。
- **2026-12-30 task-notification 事故与修复**：4 条 subagent 报告（约 74.5k 字符）经 `e.messages` 增量进入快照，占满 50k 尾部预算，内联只剩最后 2 条、前 182 条被前向截断。修复即上述 hidden 白名单 + `<task-notification>` 前缀 + `message_section` 元数据白名单（role 只取 user/assistant，origin.kind 非 human/isMeta/isSidechain 丢弃）+ 旧快照注入段整段丢弃。
- `last-compaction.json` 观测字段（2026-12-30 起）：`incrementTotal/incrementMatched/incrementHiddenDropped/incrementFiltered/incrementAppended/transcriptWaitPolls/transcriptWaitMs`；同一记录追加到 `/tmp/memory-palace-logs/cc-compact.jsonl`（`MEMORY_PALACE_DIAG_DIR` 可覆盖），skip 也记一行。Python 召回侧各组件同目录独立 JSONL（`diag_log.log_event`）。
- 完整快照写到 `~/.claude/session-snapshots/<session-id>/snapshot-<UTC时间>-<trigger>.md`；每次压缩一个文件，另写 `last-compaction.json` 记录 trigger、消息数、字符数、路径、耗时。Rust 直接写文件，单文件全量（指用户/助手正文全量），不再按 3.5 MiB 拆分（拆分原是为 `$.fs.write` 的 4 MiB 限制；builder 不受该限制）。
- 上下文里装得下就放全文；装不下时从前面截断：只保留最近消息，最前面加 `[开头已压缩]` 头（含省略条数、保留条数、完整快照路径）；完整快照文件仍是全量。
- 预算固定 **50,000 字符**（2026-12-29 用户裁决，不再随 context window 缩放；换算依据 Claude 系列中文为主下限 8 万字符/100k tokens 的保守值）。`SESSION_SNAPSHOT_COMPACT_MAX_CHARS` 只能调低（下限 2,000），不能超过 50,000。此前 12-12 至 12-29 为 40,000 且按窗口约 12% 缩放。
- 失败时 builder 输出 `{ skip }`，exit 0；桥接层解析失败、二进制缺失或退出码非 0 也返回 `{ skip }`，绝不落回 core 摘要。inbox 由 builder 读完删除；未删除的旧 inbox 由后续运行清理（超过 1 小时）。

### 1.4 验证结果

测试分两层，快照内容逻辑在 Rust 侧：

- `cargo test`（2026-12-30 已 27 项：含上列各项、jsonl 优先重建、hidden 白名单、元数据白名单、延迟落盘轮询等待、task-notification 增量不占预算、旧快照注入段丢弃等）；生产门控含部署级端到端（`test_claude_code_side.py`）。
- `claude plugin test`（4/4）：手动/自动 trigger 走同一桥接并返回 builder 消息、argv 传对 inbox 目录、builder skip 透传、二进制缺失时 fail closed。

真实会话（macOS，Claude Code 2.1.346，模型走本机配置的网关；前 6 行是旧 JS 版历史记录，后 3 行是 Rust 版）：

| 场景 | 结果 |
|---|---|
| 手动 `/compact`（新会话，不指定 `--plugin-dir`） | `last-compaction.json` 生成；`trigger=manual`；快照 2,361 字符；hook 2 ms；`/compact` 调用的 `duration_api_ms=0`、输入/输出 token 0 |
| 压缩后 resume 并问标记 | 模型答出 `SNAP_E2E_1`；续接请求约 20k 输入 token |
| 连续两次压缩 | 两次都注入；第二次快照 `reingested=false`；两个标记都答对 |
| 自动压缩（`CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000 CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=1`） | `trigger=auto`；快照写入；resume 后答出 `SNAP_AUTO_1`；输入约 19k token |
| 安装后不指定 `--plugin-dir` | 手动/自动均生成快照，说明 `~/.claude/skills/` 加载生效 |
| 新版 40k 上限（真实会话） | `last-compaction.json` 的 `budget=40000`；3 条消息；快照 381 字符；replacement 726；`/compact` 的 `duration_api_ms=0` |
| Rust 版手动 `/compact`（2.1.346，真实会话） | 快照 422 字符，replacement 767；`last-compaction.json` 由 Rust 写；`/compact` 的 `duration_api_ms=0`、输入/输出 token 0；resume 后模型答出 `SNAP_RUST_E2E_1` |
| Rust 版自动压缩（`CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000` + `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=1`） | `trigger=auto`；resume 后答出 `SNAP_RUST_AUTO_1`；`num_turns=2` 说明压缩发生在首轮 |
| 预算覆盖（`SESSION_SNAPSHOT_COMPACT_MAX_CHARS=3000`） | `last-compaction.json` 的 `budget=3000`，replacement 1,812 字符；`/compact` 仍无模型调用 |

手工 probe（直接喂 inbox 给二进制，不经过 Claude Code）：小会话全文 808 字符；6 万字符会话输出 39,391 字符并以 `[开头已压缩]` 开头；180 万字符输入切成 2 个 inbox 分片后拼接解析正常。

说明：`duration_api_ms=0` 是 `/compact` 那次调用的观测值，但 `-p` 模式下普通压缩的小会话也可能显示 0，不能单独作为“没有摘要调用”的证据。更强的证据是：hook 不调用 `next` 的契约、压缩后的会话里是快照、resume 后模型从快照答出标记。

### 1.5 安装、停用与边界

安装：

```sh
cp -R <repo>/cc-integration/session-snapshot-compact ~/.claude/skills/
cd ~/.claude/skills/session-snapshot-compact/native
cargo build --release
install -m 755 target/release/claude-session-snapshot-compact \
  ~/.claude/hooks/bin/claude-session-snapshot-compact
claude plugin validate ~/.claude/skills/session-snapshot-compact
```

二进制默认路径是 `~/.claude/hooks/bin/claude-session-snapshot-compact`；`SESSION_SNAPSHOT_COMPACT_BIN` 可覆盖（测试或非标准安装）。

停用：把目录移出 `~/.claude/skills/`；删除是永久移除源码副本。

边界：

- Team/Enterprise 环境加载内置 `sec-default` 守卫时，用户自己安装的 mod 的 `session.compact` hook 不运行；需要组织把它作为组织 mod 安装。
- mod 通过 `$.process.run` 调用 Rust 二进制。组织的策略 mod 可以把 `process.run` 列为禁止调用（`admin.md` 的 `BLOCKED_CALLS` 示例），此时桥接层会 fail closed 返回 `{ skip }`，压缩保持原对话、不生成摘要。
- 只恢复内容，不恢复精确的工具调用现场；turn 中因 “prompt too long” 触发的极端自动压缩没有单独复现。
- 快照文件是本机明文，权限 600/700；mod 不联网，不额外发模型请求。
- 记忆宫殿的 `memory_read_session` 对压缩后的会话（普通摘要或本 mod）都导出 0 条可见消息；这是读取器对压缩会话的既有行为，不是本 mod 独有。原文仍在客户端会话源和压缩快照文件里。

## 2. Codex 本机快照压缩

### 2.1 状态

- 2026-12-14 用户确认已使用。核对时本机开关已开启，安装的 Rust hook 与开发树 release 产物一致。北京时间 09:23 和 09:31 有两条 `injected` 记录，分别读取 386、352 条消息，内联 23,331、23,281 字符。两个完整快照文件均存在。
- Rust 程序先落盘和记录日志，再向标准输出写回上下文。日志能证明已构造回填内容。确认首个请求收到正文、压缩阶段零摘要请求，需要另查受控实验的请求证据。
- 公共发布仍不默认包含这条路径；它依赖 under-development 的 `token_budget` 和受信 hook，不能当成跨用户默认能力。
- 原始隔离实验在临时 HOME、临时项目副本和真实模型服务上完成；部署前的实验没有改真实配置。本机部署的改动、备份和回滚见 §2.5。

### 2.2 机制

- Codex 的 `token_budget` 特性（0.165 和 0.177.1 都是 under development）会跳过摘要模型、重开上下文窗口。
- 压缩时发 `SessionStart(source=compact)`；同步 hook 用 `hookSpecificOutput.additionalContext` 把当前会话的脱壳快照注入压缩后的下一次请求。
- 隔离探针的快照由共享 Rust `SnapshotBackend` 刷新，从 `$SHARED_DB` 读取当前会话的可见消息；hook 只在 `ready`、会话匹配、包含测试标记、未回流时注入，否则 fail closed。
- 实验用记录型反向代理转发真实模型请求，不记录 Authorization；真实响应来自用户配置的模型服务。

### 2.3 验证结果

被测版本：Homebrew `codex-cli 0.165.0-alpha.1`；ChatGPT.app 自带 `codex-cli 0.177.1`（桌面共用 runtime）。

| 场景 | 版本 | 结果 |
|---|---|---|
| 手动 `thread/compact/start` | 0.177.1 | 压缩 19.9 ms；hook 17.8 ms；压缩期间 0 次模型请求；续接请求含 `DESHELLED_PROBE` 快照；标记只在快照块内；模型答出标记 |
| 手动压缩 | 0.165 | 压缩 11.4 ms；hook 13.0 ms；结果同上 |
| 连续两次压缩 | 0.177.1 | 两次都注入；第二次快照 `reingested=false`；两个标记都答对 |
| 自动/新窗口压缩（模型调用 `functions.new_context`） | 0.177.1 | `contextCompaction` 1 ms；hook 17.8 ms；续接请求含快照；模型答出标记 |
| 自动/新窗口压缩 | 0.165 | hook 15.0 ms；续接请求含快照；模型答出标记 |

关键边界：

- **app-server 不执行未受信 hook**。顶层 `--dangerously-bypass-hook-trust` 对 `codex exec` 有效，对 `codex app-server` 没有生效；必须写入持久化 `[hooks.state]` 信任条目。信任哈希是规范化 hook 身份 → TOML → JSON 排序 → sha256；公式随版本实现耦合，生产环境优先用 TUI/Desktop 的 hook 信任界面，不要手算。
- `token_budget` 是 under-development 特性，默认关闭；启用会打印不稳定警告。
- 自动路径样本由模型调用 `new_context` 触发。该实验未覆盖所有窗口耗尽场景。
- **真正的 Codex Desktop UI 会话没有驱动**；测试的是桌面版共用的 0.177.1 app-server runtime。本机运行证据另见 §2.1。
- 半写/刷新失败、真实 Desktop UI、生产并发压力都不是本轮覆盖范围；实验记录在本机临时目录（不在仓库），未进入生产配置。

### 2.4 可选安装、验收与回退

1. 在开发树根目录构建并运行单测。备份现有二进制与用户配置，安装到 §2.5 的路径并确认可执行。Rust 版直接链接共享库维护代码，单独安装 MCP Helper 或设置 `MEMORY_SNAPSHOT_BACKEND` 无法替代此程序。

   ```sh
   manifest=native/transcript/Cargo.toml
   name=codex-session-snapshot-compact-hook
   cargo test --manifest-path "$manifest" --bin "$name" &&
     cargo build --release --manifest-path "$manifest" --bin "$name"
   ```
2. 将 §2.5 的同步命令合并进 `SessionStart`，保留其他规则。核对实际绝对路径并在客户端审核信任。再开启 `[features] token_budget = true`，完全退出并重启 Desktop。
3. 先在测试会话写入唯一标记，再手动压缩并追问标记。另测自动压缩与连续压缩。按时间和会话 ID 核对 `~/.codex/session-snapshots/hook-log.jsonl` 的新增记录，检查 `status=injected`、`rows`、`chars`、`budget` 及 `path` 文件。连续压缩还要检查上一次注入块是否被重复收录。
4. 客户端仍可能显示“正在压缩”。无新记录时查开关、事件匹配、命令权限和信任。出现 `warning` 时查失败原因并核对当前会话快照是否就绪。此时可能只有警告进入新窗口，先核对任务状态再继续。隔离验收按 §2.3 检查请求，不以提示文案或响应速度判定。
5. 单独回退压缩时，关闭 `token_budget`，停用对应的 `^compact$` 命令，保留采集与召回配置，重启客户端。已生成的全文仍可查阅。

### 2.5 本机部署记录（2026-12-12）

- 备份：`~/.codex/project-memory/backups/codex-compaction-20261212T081134Z/`（首次启用，`config.toml`、`hooks.json`，权限 600）；`~/.codex/project-memory/backups/codex-compaction-rust-20261212T083602Z/`（切 Rust 前，含 Python hook 配置）。
- 本机 `~/.codex/config.toml` 的 `[features]` 启用 `token_budget = true`。信任记录由目标客户端按实际 hook 配置生成，不复制其他机器的哈希。
- `~/.codex/hooks.json`：`SessionStart` matcher `^compact$`，命令 `~/.codex/hooks/bin/codex-session-snapshot-compact-hook`，timeout 30，`additionalContextLimit: 0`（禁止 spilling，让预算以内的快照直接进入上下文）。
- **35,000 字符是当前内联预算（2026-12-29 用户裁决由 24,000 上调），是 hook 的自设上限，不是 Codex 的硬限制。** 按 GPT 系列中文为主下限 12 万字符/100k tokens 换算，35k 字符约合 29k tokens，仍在模型窗口内。`CODEX_SNAPSHOT_COMPACT_MAX_CHARS` 只能调低（4,000–35,000 钳制），不能超过 35,000。Codex `additionalContextLimit` 设为 0 时 `maybe_spill_text_with_limit` 原样返回文本，不 spill、不截断。
- **2026-12-29 项目归属回退（方案 2A，已部署）**：Codex Desktop 的 `agent_created_thread`/`agent_forked_thread` 等线程传给 hook 的 `event.cwd` 可能与 rollout `session_meta.cwd` 不同（12-24 曾 3 次报 `state=missing`，实测是归属路径错配而非未就绪）。现 hook 先按 `event.cwd` 走原快路径；未 ready 时调用共享 crate 新增的**纯只读** `snapshot_backend::resolve_session_project`（按磁盘 `discover` 分组解析精确 session id，排除 `excluded`，区分 `ok`/`not_found`/`excluded`/`ambiguous`），拿到归属项目路径后用原 `request_refresh`/`wait_for_ready` 刷新并读取；无法唯一归属则 fail closed 输出警告。不改 `refresh` 签名/语义，不写新表。运行日志 `hook-log.jsonl` 增加 `snapshotProject`、`viaAttributionFallback` 字段；快照内 `Project:` 显示归属项目路径。验证：crate lib 测试 5/5、hook 测试 5/5（含新增归属解析与状态映射测试）；真实会话副本隔离 HOME 端到端（脚本实测）：旧 hook 在 `event.cwd` 复现 `state=missing`，新二进制在预热错配与冷启动空库错配下产出的全量快照均与真项目路径标准答案**逐字节一致**，健康会话与 35k 基线一致。只读归属解析要求归属 `cwd` 在磁盘上仍是存在目录（`is_dir()`）。
- hook 二进制：`native/transcript/src/bin/codex-session-snapshot-compact-hook.rs`，安装到 `~/.codex/hooks/bin/codex-session-snapshot-compact-hook`。它直接调用同一 crate 的 `snapshot_backend::refresh`，不经过 Python 或 `SnapshotBackend` 子进程；Python 版参考实现已删除。它从共享库按 `path/session_id/client=codex` 读取；只接受 `ready` 的当前会话；完整快照写到 `~/.codex/session-snapshots/<session>/<timestamp>-compact.md`，上下文固定上限 35,000 字符（`CODEX_SNAPSHOT_COMPACT_MAX_CHARS` 只能调低）。**超过预算时从前面截断，只保留最近消息，并在最前面加 `[开头已压缩]` 头**（含省略条数、保留条数、完整快照路径）；完整快照文件仍是全量。失败输出明确警告，不注入旧快照；hook 自身不直接读原始 JSONL，由共享库 `refresh` 解析源文件入库。
- 等待机制与 MCP 同款：初次 `refresh` 后若回执是 `deferred` 且失败只来自 `partial_tail` / `source_changed`，进入 2 秒等待窗口；每 50 ms 轮询源文件的 dev/ino/mtime_ns/ctime_ns/size，只有源变化后才重新 `refresh`，不反复重扫；超时输出 `snapshot_not_ready` 类警告，不注入旧快照。解析损坏、提交失败等硬错误直接警告。等到 `ready` 后还要确认当前 session 在回执里是 `ready`；否则警告。
- 冒烟：Rust 二进制安装后，902 条消息会话输出 22,202 字符，首行 `[开头已压缩]`，省略较早 824 条、保留最近 78 条；用户实际项目 72 条消息会话全文 14,876 字符内联（无截断头）；两次均无 stderr。3 项 Rust 单测通过：全文、超预算截断、源文件元数据变化检测。未打印会话内容。
- 部署后按 §2.4 验收。日志和全文仅供本机诊断，发布时排除整个 `session-snapshots/`。
- 回退：用备份恢复 `config.toml`/`hooks.json`；或移除 SessionStart hook、把 `token_budget` 设为 `false`、删除 state 条目；重启 Desktop。已生成的会话快照文件可保留或按需清理。`codex-compaction-rust-20261212T083602Z` 备份恢复的是旧 Python hook 配置，Python 版脚本已删除。
- 升级 NativeTranscript 后按 §2.4 重建并单独更新 hook，重新核对信任及回填结果。

注意：`token_budget` 是 under-development 特性，会全局影响所有 Codex 会话；hook 对没有可用共享快照的项目会输出警告而不是摘要。公共发布默认不安装这条路径。

本机已部署（2026-12-12），但公共发布默认不安装；要在公共版本提供它，需要独立验收、安装器开关和文档。
