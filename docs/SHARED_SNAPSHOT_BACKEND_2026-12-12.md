# 共享脱壳快照后端 · 2026-12-12

实现、签名构建、隔离验收已完成。**2026-12-12 已发布并启动新版淘记记，生产 MCP 已验证通过安装包内的 Helper 接入共享快照库。** 检索优化另见 [待办](SLICE_RANKING_EXPERIMENT_QUEUE_2026-12-12.md#全面检索优化待办共享快照后端完成后展开)，这轮未调参。

## 读写边界

- 共用淘记记现有的本机 SQLite 正文库：`~/Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite`。这是**完整深度脱壳的可见消息**，不是原始 JSONL；不受召回 4k/8k 预算限制。沿用已有正文与标题，迁移只增加元数据和源时间戳列。仍是本机明文缓存，不属于系统级备份。
- 淘记记经 Swift/Rust FFI 调用；现有 Python MCP 经同一 Rust crate 构建的 `SnapshotBackend` 调用。淘记记在打开会话时请求刷新，后台以 FSEvents 加 2 秒轮询检测变化。MCP 在召回时请求当前项目；不要求阅读器进程常驻，不改变 MCP 工具名、入口、参数、输出契约、分支开关或 Q0W0-4000-8000。原有会话导出不是本轮切换对象。
- 后端按项目绝对路径、客户端和会话 ID 维护快照。源清单标记文件身份、时间、大小、分段和 Codex fork 登记；另记脱壳规则版本、源状态、检查时间、错误和正文 revision。仅对变化会话重脱壳；未变化可生成新回复 epoch，但复用原正文 revision。
- 写入由 SQLite 串行。新正文及元数据写在同一个事务里；只有提交后才给 `ready` 或 `deferred` 回执。回执带项目、库路径、epoch、rules、各已提交会话的 revision/state 及失败清单。消费者读不早于回执 epoch 的**同一个** SQLite 读视图。记忆宫殿的项目级 FTS 是可重建投影，只索引每条的 4k 视图；搜索、预算内回填和按消息地址读回的正文来自同一快照视图。地址保留原消息时间戳，追加不改变旧消息地址，改写不让旧地址指向新内容。
- 半写、解析失败或刷新中变化：不覆盖旧正文，也不报告最新已就绪。GUI 按目标会话判断是否可读；默认 MCP 召回遇到当前项目的未完成刷新会显式失败，不降级成一次看似成功的旧数据召回。源删除或变更归属：保留该项目最后一个成功版本；新正文只能进入实际所属项目。归档迁移在已知目录内重识别，遗失分段不以不完整快照覆盖旧正文。原文权限不足、项目离线或排除条件不因缓存而被绕过。这里的保留指**每会话最后一个成功版本**，不保存每次重抽的历史版本。

## 隔离验收

培训月历项目真实 Claude Code 会话的临时副本：约 6.37 MB、75 条脱壳消息，正文和角色逐条同旧基线吻合。用现有 stdio MCP 入口和实际签名包内 Rust Helper，验证 20 次完整行追加、20 次单消息新会话出现。每次从写入完毕后开始计时，「双方」包含先调用 MCP、再用 NativeRead 读回。

| 路径 | P50 | P95 |
|---|---:|---:|
| 已有会话追加 → MCP 找到新消息 | 34.55 ms | 36.47 ms |
| 已有会话追加 → MCP 与 NativeRead 都读到 | 45.01 ms | 47.57 ms |
| 新会话文件出现 → MCP 找到首条消息 | 13.76 ms | 14.35 ms |
| 新会话文件出现 → 两端都读到 | 21.58 ms | 22.61 ms |
| 无变更 → MCP 返回 | 15.87 ms | 16.57 ms |

另以真实 `Library/Store` 路径禁用 FSEvents：源文件追加至列表更新约 3.05 s；Helper 已提交至阅读器自动读到约 2.00 s；调用 stop 后不再刷新。通过仓库隔离验收与 Rust 单测（旧 Python oracle 对照已退役，`native/transcript/Tests/check.sh` 只做签名与无 Python 资源校验）。并发测试覆盖首次建 WAL、多个刷新请求复用同一正文 revision、多个召回请求同步派生索引。另验了旧阅读器库就地升级、半写后保留、失败事务回滚、归档、权限恢复、稳定地址、归属变化隔离和既有 MCP 契约。

这些是隔离数据上的**写完可读**测试；未将客户端启动、尚未刷盘、生产目录所有会话的冷启动和机器休眠算进去。不把结果当生产 SLA。

## 发布边界

签名产物位于 `apps/MemoryPalaceReader/build/rust-reader/记忆宫殿.app`。新版 Helper 随 App 发布；未安装前，新启动的 MCP 仍走旧正文来源，不自动以 checkout 的二进制切换生产。隔离验证使用 `MEMORY_SNAPSHOT_BACKEND` 显式指定；一旦选中 Helper，运行异常不会回退到旧正文。新旧项目派生索引分开，避免把新 4k 投影视作旧版全文。旧 App 带有清除失去源文件的快照的逻辑，且旧 schema 写入不能假定与新 schema 兼容；配套发布时保留上线前的数据库备份，不同时运行两代写者，回退时不要让旧 App 直接写新版库。仅存在旧项目索引里、且从未进入 Rust 库又已失去来源的会话不在本轮迁移范围；旧索引文件未删。

## 生产切换

- 保留已验签的旧 App 及通过 `PRAGMA integrity_check` 的旧库备份：`~/.codex/project-memory/backups/shared-snapshot-cutover-2026-12-12.AYXbdI`。备份包含明文快照，目录限制当前用户访问。新版首轮扫描完成后对账，926 个上线前已存在的快照键全部仍在库中，当时正文库有 1,090 个快照，quick_check 为 ok。
- 用现有签名和 bundle id 原子替换 `/Applications/记忆宫殿.app`；旧进程正常退出，新进程由系统启动，实际安装的 Helper 与签名构建产物一致。发布前完整复跑了 `native/transcript/Tests/check.sh`。
- 以培训月历项目经现有 Claude Code wrapper 启动真实 stdio MCP，不注入 Helper 或 recall 分支覆盖。调用 `memory_recall` 返回 10 条稳定地址结果；共享库新增 epoch `21378`、状态 `ready` 的回执，20 个会话进入 Rust 派生索引。首轮扫描完成后再次调用，仍返回 10 条，提交 epoch `21389`、状态 `ready`。
- 不改 MCP 配置、工具名或授权。此前已运行并载入旧 Python 模块的 MCP 进程需重新连接才会载入新版；本机 Codex 原本禁用 `memory_recall` 的设置保留。

## 复跑

以下命令从仓库根执行，使用隔离 HOME 或临时项目。对真实副本的探针会先核对源 stat，只复制、不会改源或生产库。

```sh
module=native/transcript
MACOSX_DEPLOYMENT_TARGET=15.0 cargo test --offline --manifest-path "$module/Cargo.toml"
MACOSX_DEPLOYMENT_TARGET=15.0 cargo build --offline --release --manifest-path "$module/Cargo.toml"
python3 -B tests/run_isolated_acceptance.py
apps/MemoryPalaceReader/build.sh --build-only
"$module/Tests/check.sh"
python3 -B tools/shared_snapshot_backend_probe.py \
  --project <PROJECT_DIR> \
  --backend "$PWD/apps/MemoryPalaceReader/build/rust-reader/记忆宫殿.app/Contents/Helpers/SnapshotBackend" \
  --output /tmp/shared-snapshot-backend-probe-2026-12-12.json
```

矩阵/切片实验用的 `tools/test_snapshot_*` 与 `SharedSnapshotOracle.swift` 已退役或归档到 `tools-archive/`。
