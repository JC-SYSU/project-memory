# 记忆宫殿发布版项目地图

[安装入口](../INSTALL.zh-CN.md) · [压缩](COMPACTION.md) · [发布检查](RELEASE.md)

## 组件与数据流

| 组件 | 源码 | 职责 |
|---|---|---|
| 安装 | scripts/install.py、palace_layout.py、palace_config.py | 检测客户端、筛选源码、构建、合并配置、切换软链、记录回退点 |
| 检查 | scripts/palace_check.py、acceptance.py | 合成会话、stdio 调用、钩子信任、实际回执与手动步骤 |
| Windows 权限 | scripts/palace_access.py、src/memory_palace/windows_access.py | 实际运行目录只读预检、临时读写探针、导出位置选择 |
| 原文 | native/transcript | 发现两端源，处理 Codex 分段、归档、分支和 Claude 会话，发布共享快照 |
| 召回 | src/memory_palace/session_snapshot_recall.py | SQLite FTS5、中文分词、消息地址、相关上下文读取 |
| MCP | src/memory_palace_recall_mcp_server.py | 按启动工作目录绑定项目。两客户端共用七项工具 |
| Codex 写入 | src/codex_precompact_hook_runner.py、codex_sessionend_hook_runner.py | 过滤明确的 exec 和子代理，冻结会话并登记任务，维护 fork 记录 |
| Claude 写入 | cc-integration/cc_capture_hook_runner.py、cc_transcript_compiler.py | 会话转写、任务去重、项目指针、唤醒 worker |
| 抽取 | src/memory_palace_worker_runner.py、memory_palace/worker_orchestrator.py、extraction_core.py、window_commit.py | 跨项目串行消费、按窗口提炼、证据与游标提交、失败重试 |
| 接续 | session_browser.py、session_export.py、skills/continue-session | 查询客户端原始会话，导出干净文本，长会话提供分块建议 |
| 压缩 | native/transcript/src/bin/codex-session-snapshot-compact-hook.rs、cc-integration/session-snapshot-compact | 两端采取各自事件接口，保存完整文件，按预算回填 |
| GUI | apps/MemoryPalaceReader | macOS Swift 界面经 Rust FFI 读写共享快照，支持检索、标题生成和客户端接续 |
| 上游 | scripts/setup_env.py、src/memory_palace/provider.py、upstream_probe.py | 系统凭据库或完整环境变量，预览、按需探测 |

## 安装布局

```text
~/.memory-palace-runtime/
  installed.json                     当前版本、客户端选项、激活状态和回退点
  releases/<id>/                     运行代码、venv、bin、skills、文档
    bin/snapshot-backend             两端共用，Windows 为 .exe
    bin/codex-session-snapshot-compact-hook
    bin/claude-session-snapshot-compact
    记忆宫殿.app                      仅 macOS
  data/reader/snapshot-v1.sqlite     完整脱壳正文和刷新状态
  data/codex-snapshots/              全文及 hook-log.jsonl
  data/claude-snapshots/             全文、last-compaction.json 和临时 .inbox
  data/claude-pointers/              Claude 会话与项目对应关系
  data/exports/                      会话导出，后续导出清理超过三天的旧文件
  data/exports-local/                Windows 原导出目录拒绝访问时的新导出位置
  data/worker-drainer.lock           单 worker 进程锁
  data/keyring-enabled               本机配置选择标记
  backups/<id>/                      变更记录与配置原件，可能含隐私数据
```

选中客户端的 `~/.codex/memory-palace`、`~/.claude/memory-palace` 软链指向同一版本。`skills/continue-session` 单独链接。Claude 的 `skills/session-snapshot-compact` 指向该版本的插件目录。macOS 的 `~/Applications/淘记记.app` 也只是链接。客户端仍维护自己的配置、授权、会话源与缓存。Windows 的 `~` 指当前用户配置文件目录。POSIX 运行根目录采用 700，Windows 使用用户目录继承的 ACL。

每个项目继续持有 `.memory-palace/`。其中有 memory-palace.sqlite3、captures、forks、召回索引及按需生成的切片索引。把它加入项目忽略规则。共享快照按项目绝对路径、客户端、会话 ID 区分，只保留最近成功版本。源消失时可保留快照，整会话导出仍要求原始记录可用。

## 接口与边界

- Windows 的 `--check-access` 预检实际数据目录。自测另用隔离目录验证两端的会话列表、召回、导出和文件读回。受限的原导出目录保持原样，后续只在实际选用的目录清理过期导出。共享库始终使用原路径。

- `memory_recall` 固定为四组关键词。默认 snapshot 分支使用原查询、消息级检索、单条约 4k 和整次约 8k tokens 的阅读预算。检索会先请求刷新。已发现的半写或写入竞争最多短等约两秒，未就绪时提示重试。无法识别归属的新文件等待下一次发现。
- `memory_list_sessions`、`memory_read_session` 供浏览和接续。`memory_search_slices`、`memory_read_slice` 是只读实验工具，需要先用发行版本 venv、以 src 为模块路径运行 `python -m memory_palace.session_slice_index <项目绝对路径>`。
- `memory_health` 扫描用户目录和 `PROJECT_MEMORY_HEALTH_ROOTS`。`memory_upstream_check` 默认只预览。真实探针需要显式确认。
- `MEMORY_SNAPSHOT_BACKEND` 指向软链内的独立程序。`MEMORY_RECALL_BRANCH` 的备选值是 `extracted_records`。切换需重连 MCP，手改注册会触发安装器的冲突保护。
- 工具文件位于 tools/。旧 ordinal 游标迁移与历史抽取需另行评估。自动安装不改历史数据库，不启动历史扫描。
