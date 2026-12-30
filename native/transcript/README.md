# 阅读器 Rust 后端

**当前默认构建：**在阅读器目录运行 `./build.sh`，签名产物位于 `build/rust-reader/`。会话发现、脱壳解析、共享快照与派生索引都在 Rust 中实现；签名 App 不链接解释器，不携带 Python 模块或标准库。

兼容读取按项目核对 cwd，识别命名空间、完整或唯一短 ID，以及 ID 歧义。会话只从 Codex 活跃/归档目录和 Claude Code 项目目录发现，不依赖宫殿旧库或抽取任务。损坏 Codex 分段不泄漏该段暂存消息；Claude 的单个半写尾行被忽略，损坏中间行保留之前的可见发言及错误。

共享快照后端 `SnapshotBackend`（`src/bin/snapshot-backend.rs` → `refresh HOME PROJECT`）是独立 helper：只读 Codex/Claude Code 会话 JSONL（含 `.jsonl.zst`）并维护 `~/Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite`；不读写项目 `.memory-palace/memory-palace.sqlite3` 或 captures。淘记记和召回 MCP 共用这份库。

## 项目切换：会话列表索引

每个项目有一个 Rust 内存索引，按会话 ID 替换，按时间降序、同时间 ID 降序维护次序，并同步修正客户端来源计数。Swift 持有供界面读取的会话行；Rust 返回稳定行号，不往返传输标题。正常顺序追加只交付新增尾部；切换离开时保留当前有序数组，项目未更新时切回可直接复用；有更新则以 Rust 已维护好的次序重建展示数组。选择状态、取消读取、置顶与日期分组仍在 Swift。此索引不保存或复用原文分段位置。构建后可运行 `Tests/project-switch.sh` 复核列表切换。

## 验证

- `cargo test --release --manifest-path native/transcript/Cargo.toml`：解析、快照、归属解析等 Rust 单测。
- `tests/run_isolated_acceptance.py`：固定隔离验收（会先构建并跑上述 Rust 单测，再跑全部 Python 测试）。
- `native/transcript/Tests/check.sh`：发布包签名与无 Python 依赖/资源校验。

旧 Python oracle 差分对照已于 2026-12-29 整套退役；历史基准与旧候选实现记录见 `docs/archive/`，不在此维护。
