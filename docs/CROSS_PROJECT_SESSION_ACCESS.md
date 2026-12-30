# `memory_read_session` · 跨项目会话访问

这是 `memory_read_session` 的跨项目授权契约。它只覆盖**读取一个已发现的指定会话**，不改变 `memory_recall` 的启动项目，也不授权列出、检索或读取目标项目中的其他内容。

## 运行流程

```text
当前项目读取 session_id
        │
        ├─ 当前项目存在 → 正常导出
        │
        └─ 当前项目不存在，但全局唯一匹配
              ↓
        返回 status=other_project 与 found_in_project
              ↓
        用户选择“在当前位置继续”
              ↓
        同一 MCP 连接带 project=found_in_project 再调用
              ↓
        macOS 系统身份验证
              ↓
        重新确认项目与完整 session_id 仍匹配
              ↓
        只导出这一会话一次
```

聊天里的“可以读取”是交互流程中的用户选择，**不是服务端授权凭据**。真正的跨项目授权来自本机用户在 macOS 系统界面完成的指纹或系统密码验证；Agent 不能用参数、旧会话内容或自己转述的确认代替它。

## 程序保证

- 首次发现只扫描会话身份，不能交付正文；匹配不到、前缀不唯一或会话同时属于多个客户端时失败关闭。
- 授权绑定到返回的 `found_in_project` 与解析后的完整 `session_id`。只提供一个任意绝对路径，不能切换项目。
- 授权状态只存在于一个 MCP stdio 连接的内存中，五分钟后失效，不写入磁盘，不跨连接、不跨任务、不继承旧会话授权。
- 一次发现只产生一次待授权请求。成功、拒绝、取消、超时、目标不匹配或并发冲突都会消耗该请求；系统拒绝后不自动重试。
- 系统验证前后重新发现会话。会话移动、归属改变、目标不再唯一或源文件消失时，不导出旧目标。
- 系统验证只允许读取指定会话的干净可见文本，不授权目标项目的 `memory_recall`、`memory_list_sessions`、其他会话或其他操作。
- `memory_read_session` 仍然只返回导出元数据和临时路径。拿到授权不等于允许绕过大小门，也不等于模型已经读完正文。

## 失败处理

| 结果 | 含义 | 下一步 |
|---|---|---|
| `status=other_project` | 已发现唯一归属，但尚未授权 | 询问用户切换项目，或选择在当前位置继续 |
| `cross_project_confirmation_required` | 没有同一连接的最新发现，或目标不匹配 | 停止，不猜测授权；如用户仍要继续，重新发现 |
| `cross_project_authorization_denied` | 用户取消、拒绝、超时或系统验证不可用 | 如实告知，不能自动重试 |
| `cross_project_authorization_busy` | 已有另一项授权正在处理 | 等待当前结果，不并行重试 |
| `cross_project_target_changed` | 授权前后项目或会话身份改变 | 停止并重新发现，不使用旧导出 |

不能用 `memory_recall` 绕过跨项目确认；召回始终绑定 MCP 启动 cwd。不能直接读取 `~/.claude/projects` 或 `~/.codex/sessions` 原始文件来规避这道门。

## 验收

离线测试使用临时项目、合成会话和模拟系统验证，不弹真实系统窗口：

```sh
PYTHONPATH=src python3 -B -m unittest tests.test_session_read_reuse tests.test_cross_project_access -v
```

真实 macOS 验证框不在离线测试中自动触发。修改后需重连 Codex 与 Claude Code 的 MCP 连接；旧连接不会获得新的跨项目授权门。
