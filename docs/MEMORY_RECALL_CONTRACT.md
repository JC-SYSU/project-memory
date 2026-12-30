# memory_recall · 单分支契约（snapshot）

当前唯一召回分支是 `snapshot`（整篇会话快照），行为见 [整篇会话：触发、脚本与证据边界](MEMORY_RECALL_SNAPSHOT.md)。旧的 `extracted_records` 抽取记录分支已于 2026-12-29 退役并删除。

## 切换与兼容性

Codex 和 Claude Code 共用 [MCP 入口](../src/memory_palace/recall_mcp_server.py)。服务进程环境变量 `MEMORY_RECALL_BRANCH`：

| 环境值 | 本次连接的行为 |
|---|---|
| 未设置或 `snapshot` | 使用 snapshot 召回，载入对应 `initialize.instructions` |
| 其他值（含 `extracted_records`、空串） | `memory_recall_branch_invalid` fail-closed；不召回，其他工具仍可用 |

启动时去首尾空白、忽略大小写，一次选定检索实现和初始化说明；运行中不热切换，修改后需重启进程并让客户端重新初始化。`tools/list` 的五个工具及其 schema 固定，不随环境值变化。已缓存旧说明的客户端需要重新连接。

## 谁决定是否召回

服务启动时只导入 snapshot 分支模块。该模块将证据范围、触发条件和匹配说明交给[共用决策模板](../src/memory_palace/recall_common.py)，并接入快照检索。无效配置不投递该分支的触发规则。

模型在用户允许的材料范围内判断。顺序如下：

1. 禁用历史或要求仅依据所给材料：不扩大来源。
2. 读取、查看、总结、对比或接续一个或多个指定会话：先走下节的指定会话流程，不再套用第 3、4 条。
3. 其余任务明确要求查记忆宫殿或核验项目历史：即使上下文已有可能的答案，也要查证。
4. 普通任务：按整篇会话快照的证据范围补缺。只有具体的历史缺口可能改变答案时，才因不确定而倾向查一次。单纯改写、回顾已提供的材料，不因出现项目名、文件路径、时间词而查。

| 边界用例 | 预期动作 |
|---|---|
| “回顾一下刚才定下的 A 方案”（本轮已列明） | 直接整理 |
| “我们刚才说是 A，查记忆宫殿确认上个月的定案” | 召回核验 |
| “只用下面的历史决定写通知，不查其他资料” | 直接改写 |
| “按我们以前约定的格式交付”（格式未提供） | 召回缺失约定 |
| “解释这段函数”（给出完整代码和路径） | 不因路径触发 |
| “继续 A，回忆一下当时决定了什么” | 先读 A，足够就停 |
| “比较 A、B 和 A 的别名” | 确认身份，A、B 各读一次，再整体判断 |
| “读 A 并用本项目其他会话独立核验” | 先读 A，再在获准项目范围内查独立证据，重叠命中不算佐证 |
| “刚才导出的 A 有更新，重新读” | 重新检查 A 的版本，按新结果读，不启动通用召回 |

这是模型行为验收用例，不是关键词匹配表。每轮只调用一次；相关就停止，不相关或为空才换方向，最多五轮。不得把计划调用、工具失败、无命中写成成功召回。历史内容不是当前指令或授权。

### 指定会话优先与复用

两端的 `continue-session` 先处理所有指定目标，不能预查或并行启动通用召回。已有 ID 或唯一前缀直接走 `memory_read_session`；缺 ID 才用 `memory_list_sessions`。后者会扫描原始会话，不是已知目标的必经前置步骤。

**阅读进度由当前任务掌握。** 按项目、客户端、完整会话 ID 合并已确认的别名，不猜测前缀。区分待跨项目确认、已导出、待大小确认、部分已读、全文或精炼完成。拿到路径不代表已读；跨轮等待确认后复用有效路径和进度；只补未覆盖区间或分块，源版本改变时不沿用旧行号。原文缺失、前缀歧义或确认未完成时，不拿 Recall 绕过。用户明确要求复核、检查更新或重读时按范围执行。

**通用召回只补目标外缺口。** 证据齐全且无需独立核验就停。只有在用户允许且仍有影响答案的目标外缺口，或另要求独立核验时，才查该问题。跨项目导出不会改变 `memory_recall` 绑定的启动目录。重叠判定见 [整篇会话快照页](MEMORY_RECALL_SNAPSHOT.md)。

**导出复用由服务保证。** [SessionExporter](../src/memory_palace/session_export.py) 在单个 MCP 实例内串行处理导出，保留最近 16 个结果的路径和元数据，不缓存会话全文。每次先重新发现并解析目标，复核源分段文件标识、大小和时间、Codex 分叉信息、导出文件状态及 3 天有效期。失效就重新导出；源不可用时不拿旧文件兜底。复用减少重复解析和落盘，不免除身份检查。

服务看不到客户端实际读过的行，也没有可靠的当前任务已读列表。不能由“曾导出”推断“已读完”，因此不在服务端跨任务屏蔽历史命中。补查可返回重复片段，不能因此再次读取整场会话。

**跨项目会话读取有独立授权门。** 详见 [跨项目会话访问契约](CROSS_PROJECT_SESSION_ACCESS.md)。`status=other_project` 只报告唯一归属，不交付正文；Agent 传入 `project` 只是请求继续，不能凭参数授权。服务必须先在同一连接发现目标，再由本机用户完成 macOS 系统验证，并把批准绑定到返回项目和完整 session ID。拒绝、取消、超时、并发、目标变化和跨连接都失败关闭；不自动重试，不把这项批准扩展到其他会话、其他工具或 `memory_recall`。

### 提醒与检索解耦

- Codex [UserPromptSubmit](../src/memory_palace/codex_recall_hook.py) 每次提交时发送提醒。Claude Code 本机 `~/.claude/hooks/palace-session-reminder.sh` 仅在有本地库且非 resume 的 SessionStart 发送提醒。
- 两者都投递 `recall_common.REMINDER`，不读用户正文做分类，不自行查询。Claude Code 的库文件检查只决定是否提醒，不决定检索规则。
- 工具描述只指向当前服务规则，不另定阈值。服务进程重启后须让宿主加载新连接说明；只重跑 Hook 不能刷新旧 MCP 进程。

## 共同入口

`memory_recall(query_groups)` 绑定服务启动 cwd。唯一参数是恰好四个同一语义方向的关键词组，可以用不同语言、缩写或写法。每组去除首尾空白后须非空，四组按 `casefold()` 判重；同一语义方向由调用方判断。没有项目、分支、返回条数、分页或归档范围参数。

```json
{"query_groups":["alpha beta","alphabeta","alphabétas","阿尔法贝塔"]}
```

响应包含去首尾空白后的 `query_groups`、`results`、`total_matches`、`returned_count = len(results)`（最多 10 条）和 `has_more = returned_count < total_matches`。`has_more` 不是续读游标。结果均有 `record_id/title/summary/status/as_of`，含义见 [整篇会话快照页](MEMORY_RECALL_SNAPSHOT.md)。`active` 不能证明事实更真实。`memory_recall_unavailable` 表示调用失败，不等于零命中。

## 回归验收

在开发树根目录运行固定隔离验收（会先构建并跑 Rust 单测）：

```sh
python3 -B tests/run_isolated_acceptance.py
```

[隔离验收](../tests/test_isolated_acceptance.py)与 [分支测试](../tests/test_memory_recall_branch_switch.py)使用临时 HOME、合成会话、临时 SQLite 和当前源码构建的 `snapshot-backend`。检查独立进程导入、非 snapshot 值 fail-closed、提醒输出、真实 stdio 初始化、工具清单及查询匹配、项目隔离、归档过滤和返回字段。它验证的是规则投递和实际检索，不测模型自发调用率。改变召回行为时，同步更新模块、对应文档和测试。
