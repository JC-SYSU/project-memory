[English](README.md) · [完整安装指南](INSTALL.zh-CN.md) · [项目地图](docs/PROJECT_MAP.md)

# 记忆宫殿 · Project Memory

让 Codex 和 Claude Code 在同一个项目里找回之前的对话。问一句“上周为什么改了这条规则”，助手可以直接检索脱壳后的原文，找到当时的讨论，再按会话 ID 深入阅读。

## 复制给 Codex 或 Claude Code

Windows 用户请使用 [v2026.12.14.3 核心包](https://github.com/JC-SYSU/project-memory/releases/download/v2026.12.14.3/project-memory-core-v2026.12.14.3.zip)。已手动加过 `&` 的用户可保留原有命令，从[Windows 续装](INSTALL.zh-CN.md#旧版升级)继续。

```text
请为当前用户安装或升级 https://github.com/JC-SYSU/project-memory/releases/tag/v2026.12.14.3 的记忆宫殿，接入本机已有的 Codex 和 Claude Code。Windows 和 Linux 只下载 project-memory-core-v2026.12.14.3.zip，macOS 检出同名版本标签并默认包括淘记记。进入独立新目录，按该版 INSTALL.zh-CN.md 执行。先检查旧安装，预览并说明修改范围，保留已有配置、仓库、快照和项目数据，获准后执行安装。遇到权限、信任、凭据、重启等人工步骤，一次指导我完成一项并验证结果。不要索取或显示密钥。启用外部抽取、测试付费服务和批量回填历史分别征得同意。运行 --check，仅在 Codex 尚未激活且钩子受信后运行 --activate-codex。重启复查并报告通过、待操作和未实测项目，以及回退办法。
```

## 各部分怎样工作

- **跨会话召回**。Rust 后端在检索时刷新共享 SQLite 快照。按消息建索引，默认读取预算为每条约 4,000 tokens、每次约 8,000 tokens。原文保留完整，查询本身无需另配模型。
- **继续会话**。用 `memory_list_sessions` 找到会话，`continue-session` 通过 `memory_read_session` 导出干净的 Markdown，再用 `memory_read_session_page` 连续读完正文。即使客户端无法打开外部导出路径，也能通过 MCP 接续。淘记记支持在桌面浏览、检索并打开会话。
- **压缩续接**。Codex 在受信后开启 `token_budget`，再由同步钩子带回脱壳正文。Claude Code 主会话使用压缩 mod。两者都会保存全文，超过内联预算时保留末尾和全文路径。
- **抽取与审查**。启用独立模型配置后，后台 worker 将对话窗口发送至你指定的模型服务，产生项目记录和待审条目。上游调用可能收费。历史批量回填另行选择。

## 安装和数据

程序、虚拟环境、快照和备份位于 `~/.memory-palace-runtime/`。客户端目录只有必要的配置和链接。每个项目保留自己的 `.memory-palace/`，请加入项目的 Git 忽略规则。客户端原始会话仍由客户端管理。清理项目库不会清除私有目录内的快照。

macOS 15+ 可构建淘记记。Windows 与 Linux 使用无界面后端。Windows 已做适配，原生验收情况见[发布检查表](docs/RELEASE.md)。手动安装或升级见[安装指南](INSTALL.zh-CN.md)。

## 许可

[MIT](LICENSE)。第三方资源归各自权利人所有，见[发布检查表](docs/RELEASE.md)。
