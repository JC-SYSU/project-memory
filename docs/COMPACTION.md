# 压缩与恢复

Windows 上请先核对 Codex 使用的命令解释器。PowerShell 下四条宫殿命令以 `& ` 调用程序。已按该格式手动修复的安装可使用[新版安装器继续升级](../INSTALL.zh-CN.md#旧版升级)。在普通账户下验证快照目录写入及日志追加权限，再用新的无敏感标记验证真实回填。安装器产生的临时回执不计入真实验收。

Codex 先注册 `SessionStart` 的 `^compact$` 同步命令，确认受信后执行 `--activate-codex`，再重启客户端。开关 `token_budget` 属于开发中特性，升级后需复核。程序按项目和当前 Codex 会话读取已就绪的共享快照，输出 `additionalContext`，并保存完整 Markdown。默认最多 35,000 字符，`CODEX_SNAPSHOT_COMPACT_MAX_CHARS` 只能调低（范围 4,000–35,000）。超过预算保留最近消息和完整文件路径。会话被移动到其它项目目录或 Desktop agent 线程导致运行时 `cwd` 与 rollout `session_meta.cwd` 不一致时，hook 先按 `event.cwd` 查，未就绪再按 `session_id` 在磁盘只读解析唯一归属项目路径并用常规刷新重取；无法唯一归属（不存在、已排除 `excluded` 或磁盘多目录歧义 `ambiguous`）时给出明确警告且不注入旧快照，日志 `hook-log.jsonl` 用 `viaAttributionFallback` 和 `snapshotProject` 记录回退命中。普通 PreCompact 负责入队，和回填职责分开。

Claude Code 由 JS 桥接 `session.compact` 事件，将消息分片传给 Rust builder，主会话在手动与自动压缩时返回替换消息。快照为脱壳正文：只保留用户消息和助手文本，工具调用与结果不进入快照，无正文的纯工具消息不占条目。引擎在再次压缩时只传入上次压缩后的增量消息，builder 会读取该会话最新一份快照，将其消息段作为历史前缀与增量合并，旧格式文件的工具子段在合并时剥除；因此连续压缩不会丢失早期历史。注入的替换消息不会被重复收录，旧快照读取失败时返回 skip。默认最多 40,000 个 UTF-16 单位，按窗口调整，可用 `SESSION_SNAPSHOT_COMPACT_MAX_CHARS` 下调。子代理与 fork 使用客户端默认路径。缺少 builder 时插件返回 skip。`last-compaction.json` 的 `totalSections` 与 `previousSnapshot` 可用于核对链接是否生效。快照文件仍含对话正文，保持私有。

请仅使用非敏感测试标记。分别检查手动、连续两次和工作中自动压缩。Codex 检查 `data/codex-snapshots/hook-log.jsonl` 新增 injected 及全文，Claude 检查 `data/claude-snapshots/<id>/last-compaction.json` 的 trigger 和全文。标记应在下一次询问时可见。UI 仍可能显示压缩进度。检查器不会读取快照正文。回执证明组件产生输出，判断生产模型实际收到的内容和摘要请求次数还需独立端到端验证。

Codex 回填失败时，窗口可能仅含警告。暂停依赖历史的操作，核对项目目录、钩子信任、共享库和会话归属。若最新变更为激活，运行 `--rollback` 撤回激活。手工处置时成对停用 token_budget 和该 compact 钩子，保留普通采集钩子，重启并核对配置。不要清空旧快照。

参考 [Codex hooks](https://learn.chatgpt.com/docs/hooks) 和 [Codex 0.177.1 窗口重建实现](https://github.com/openai/codex/blob/rust-v0.177.1/codex-rs/core/src/compact_token_budget.rs)。
