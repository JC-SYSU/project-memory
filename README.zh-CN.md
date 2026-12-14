[English](README.md) · [完整安装指南](INSTALL.zh-CN.md) · [项目地图](docs/PROJECT_MAP.md)

# 记忆宫殿 · Project Memory

让 Codex 和 Claude Code 在同一个项目里找回之前的对话。问一句“上周为什么改了这条规则”，助手可以直接检索脱壳后的原文，找到当时的讨论，再按会话 ID 深入阅读。

## 复制给 Codex 或 Claude Code

```text
请为当前用户安装 https://github.com/JC-SYSU/project-memory 的记忆宫殿，接入本机已安装的 Codex 和 Claude Code。先识别系统。Windows 和 Linux 用 git clone --filter=blob:none --no-checkout，按 INSTALL.zh-CN.md 的非 GUI 稀疏检出清单取源码，绝不下载 apps/ 或 App 资产。macOS 默认包括淘记记。阅读当前提交的 INSTALL.zh-CN.md，按其中的 Agent 流程执行。先预览并说明修改范围，保留原配置、仓库和数据，获准后执行安装。遇到权限、信任、凭据、重启等人工步骤，一次只指导我完成当前一步，说明点哪里、输入什么、如何验证，然后继续检查。不要索取或显示密钥。未经单独同意不要测试付费服务或批量回填历史。运行 --check，完成信任后运行 --activate-codex 并复查。最后逐项报告通过、待操作和未实测项目，以及回退办法。
```

## 各部分怎样工作

- **跨会话召回**。Rust 后端在检索时刷新共享 SQLite 快照。按消息建索引，默认读取预算为每条约 4,000 tokens、每次约 8,000 tokens。原文保留完整，查询本身无需另配模型。
- **继续会话**。`memory_list_sessions`、`memory_read_session` 和 `continue-session` 支持查找与接续。用户可以从桌面端淘记记浏览、检索并打开会话。
- **压缩续接**。Codex 在受信后开启 `token_budget`，再由同步钩子带回脱壳正文。Claude Code 主会话使用压缩 mod。两者都会保存全文，超过内联预算时保留末尾和全文路径。
- **抽取与审查**。启用独立模型配置后，后台 worker 将对话窗口发送至你指定的模型服务，产生项目记录和待审条目。上游调用可能收费。历史批量回填另行选择。

## 安装和数据

程序、虚拟环境、快照和备份位于 `~/.memory-palace-runtime/`。客户端目录只有必要的配置和链接。每个项目保留自己的 `.memory-palace/`，请加入项目的 Git 忽略规则。客户端原始会话仍由客户端管理。清理项目库不会清除私有目录内的快照。

macOS 15+ 可构建淘记记。Windows 与 Linux 使用无界面后端。Windows 已做适配，原生验收情况见[发布检查表](docs/RELEASE.md)。手动安装或升级见[安装指南](INSTALL.zh-CN.md)。

## 许可

[MIT](LICENSE)。第三方资源归各自权利人所有，见[发布检查表](docs/RELEASE.md)。
