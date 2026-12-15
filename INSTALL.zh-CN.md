# 安装与验收 · 记忆宫殿

[English](INSTALL.md) · [项目地图](docs/PROJECT_MAP.md) · [压缩指南](docs/COMPACTION.md)

## 1. Agent 执行流程

1. 识别系统、Python、Rust、可用客户端及是否有旧版。使用独立下载目录。如果已有工作树，先检查改动并确认准备使用的提交。不要覆盖或删除用户的检出目录。
2. 阅读本指南，运行预览。报告将创建的独立目录、软链、配置文件以及是否构建淘记记。说明压缩机制变化、数据落点及可能的模型费用。获得用户安装授权后继续。遇到无法自动操作的步骤，先完成其余独立工作，再按下文逐项引导。
3. 应用并检查。退出码 2 表示仍有人工作业，逐项处理，重复 `--check`。若主客户端必须重启，先把当前目录、已完成步骤、下一条命令发给用户，重启后从检查继续。
4. 上游真实探针、批量历史回填要分别征得同意。最终按客户端列出安装、连接、检索、压缩、抽取、GUI 各项证据与未测边界。不要仅凭安装器成功退出宣告全部激活。

### 获取源码

本次发布为 [v2026.12.14.4](https://github.com/JC-SYSU/project-memory/releases/tag/v2026.12.14.4)。已有用户先阅读下方「旧版升级」。从独立空目录开始，不在旧安装里执行 `git pull`。

- Windows 和 Linux 可以直接下载 [无 GUI 核心源码包](https://github.com/JC-SYSU/project-memory/releases/download/v2026.12.14.4/project-memory-core-v2026.12.14.4.zip)，解压后进入含 `scripts/install.py` 的目录。确认保留了 `cc-integration/session-snapshot-compact/.claude-plugin/plugin.json`。不要选 GitHub 自动生成的完整 Source code 包。
- macOS 完整版执行 `git clone --depth 1 --branch v2026.12.14.4 https://github.com/JC-SYSU/project-memory.git`，进入新目录。如只取核心包，预览和应用时都加 `--no-app`。

也可以用以下 Git 命令仅获取核心源码。Windows 使用 PowerShell。如果服务端不支持文件过滤，改用上面的核心包。

```sh
git clone --depth 1 --branch v2026.12.14.4 --filter=blob:none --no-checkout https://github.com/JC-SYSU/project-memory.git
cd project-memory
git sparse-checkout init --cone
git sparse-checkout set src scripts native cc-integration skills prompts templates tests tools docs
git checkout --detach v2026.12.14.4
git describe --tags --exact-match
```

### 依赖与人工准备

- Python 3.11–3.14，含 venv、pip、SQLite FTS5。先执行 `python3 --version`，Windows 用 `py -3 --version`。若缺失，从 [Python 官网](https://www.python.org/downloads/) 安装，Windows 勾选 launcher 并重新打开终端。
- 安装 [Rust 稳定工具链](https://rustup.rs/)，打开新终端确认 `cargo --version` 与 `rustc --version`。首次构建需要联网获取 PyPI 和 crates.io 依赖。锁文件随源码提供。
- Windows 请使用本机用户私有的本地 NTFS 目录。打开 Visual Studio Installer，选择 Build Tools → 修改 → 使用 C++ 的桌面开发 → 勾选 MSVC 和 Windows SDK → 安装。使用 MSVC 版 Rust。若报 1314，在设置中搜索“开发人员模式”，自行决定是否允许创建符号链接，开启后重试。受管电脑请联系管理员。不要以管理员身份运行整套安装器。
- macOS 安装命令行工具。完整 GUI 需要 macOS 15+ 以及带 `actool` 并支持 `.icon` 的 Xcode。第一次打开 Xcode 完成组件安装，再执行 `xcrun --find actool`。若暂缺，可先经用户同意用 `--no-app`，之后完整安装补齐。Linux 需要 C 编译器和可用的 Python venv 包。
- 客户端使用默认用户目录。自动检测 PATH 及已知 macOS Desktop 后端。未识别时用 `--client codex`、`--client claude` 或 `--client both`。Desktop 的 Codex 后端仍需支持 `hooks/list` 和 `token_budget`。Claude Code 需支持 skills 目录插件和 `session.compact`。有自定义 `CODEX_HOME` 或 `CLAUDE_CONFIG_DIR` 时先确认目标用户配置，不要直接替换路径。

## 2. 安装

以下均在检出目录执行。Windows 把 `python3` 换成 `py -3`。预览不写配置，可选参数在应用时也要带上。

```sh
python3 scripts/install.py
python3 scripts/install.py --apply
python3 scripts/install.py --check
```

安装器在 `~/.memory-palace-runtime/releases/<版本>/` 内创建 venv，构建 Rust 后端和选中客户端的组件。它会先用临时会话执行本地自测，通过后才合并 JSON/TOML 并切换软链。每批变更留存独立备份。`--no-skill` 跳过接续技能，`--no-route-hook` 跳过 Claude Code 原始会话读取路由。无需另装 zsh 或 jq。

`--apply` 返回 0 表示安装完成，可能仍有提示。`--check` 返回 0 表示自动检查通过，1 表示故障，2 表示待操作。它检查配置、软链、快照后端、真实 stdio MCP 合成数据召回、压缩程序、可用的客户端信任状态及快照回执。真实客户端回答质量与模型服务连通性单独验收。

### 旧版升级

#### Windows 从 v2026.12.14.3 继续

本版减少后台刷新、队列唤醒和健康检查引发的控制台窗口。使用下方同一升级流程，保留原有信任、权限和抽取选择。升级后完整退出再启动客户端，重新连接 MCP。请分别观察普通消息、召回、读取与接续、压缩和退出是否仍有黑窗或焦点变化。若仍有闪窗，记录客户端版本、操作与出现时机，避免上传会话或密钥。

#### Windows 从 v2026.12.14.2 继续

在日常账户的普通 PowerShell 中进入新核心包目录。保留原运行目录、旧快照、导出、备份和客户端权限。已安装双客户端时先运行下面两条命令。若此前只装了一个客户端或使用其他选项，沿用原选项。

```powershell
py -3 scripts/install.py --check-access
py -3 scripts/install.py --client both --no-app
```

预检和预览通过后，向用户说明切换与回退范围，保存现有配置。等正在写入的任务结束，获准后应用。原有四条命令已受信且压缩已激活时无需再次激活。

```powershell
py -3 scripts/install.py --client both --no-app --apply
py -3 scripts/install.py --check
```

如用户选择暂缓 Claude 实际压缩，用 `--check --defer-claude-receipt`。保留外部抽取暂停设置。完全退出并重启客户端，确认可用工具包含 `memory_read_session_page`，接续技能已指向新版本。若只看到七项旧工具，请重连 MCP 并检查客户端的工具启用设置。若回退到上一版本，接续将再次依赖文件读取。

**真实接续验收**。安装器在临时环境验证了文件读回和 MCP 分页，两项都不能证明当前客户端能直接打开导出文件。经用户同意使用模型额度后，分开记录以下结果。

1. 在无敏感数据的测试项目开会话 A，写下新随机标记、已做的决定和一项带随机页码的待办。只让助手回复 OK，记下会话 ID。
2. 在同项目新会话 B 只给出 A 的 ID，调用 `$continue-session`，要求按 MCP 分页读完并复述标记、决定、待办和首条消息 UTC 时间。检查调用记录中确有 `memory_read_session` 和 `memory_read_session_page`，同一导出从偏移 0 连续读到 `complete=true`，末页 `next_offset=null` 且 `end_offset` 等于全文的 `total_chars`。仅有导出路径、召回命中或答对标记都不足以确认读完。
3. 客户端直读文件是独立可选项。若验证，仅对无敏感测试文件比较同一路径在普通进程和会话内的读取结果，记下客户端版本、实际沙箱模式、退出码和脱敏错误类型。不要将正文复制进工作区、提权或修改 ACL。区分技能加载、导出、分页与文件直读失败。

超过 100,000 估算 tokens 时先询问用户是否完整读入或按块精炼。导出编号仅在签发它的 MCP 进程内有效。过期或重连后需重新导出并从头读取，不能混用新旧页。详见[项目地图](docs/PROJECT_MAP.md)。

#### Windows 从 v2026.12.14.1 继续

在日常使用客户端的同一账户下打开普通 PowerShell。将新核心包解压到独立目录，进入含 `scripts/install.py` 的文件夹。已启用的四条 `&` 命令、钩子信任和压缩开关保持原状。使用原有安装选项。双客户端用户先运行两条只读命令。

```powershell
py -3 scripts/install.py --check-access
py -3 scripts/install.py --client both --no-app
```

预检针对实际用户的运行目录。原 `data/exports` 拒绝访问且备用位置可用时，出现 **[兼容]** 可继续。新版在应用时为新导出准备 `data/exports-local`，原目录的旧文件及权限保留。仍可从客户端保留的原始会话再次导出。若原始会话已丢失，不能据此找回原导出。软链、重解析点、共享库拒绝访问、备用位置也受限等情况会停止。升级前的 `--check` 检查旧运行版本，旧版没有备用目录功能。请用新包的 `--check-access` 判断能否升级。

核对预览、备份配置并等写入完成。若需退出客户端，先保存新目录路径。用户确认后依次执行，每一步核对 `$LASTEXITCODE`。

```powershell
py -3 scripts/install.py --client both --no-app --apply
py -3 scripts/install.py --check
```

完整退出、重启客户端，按上方「真实接续验收」测试分页，再按第 5 节复验召回和压缩。若要使用模型额度，先确认用户同意。保留已有外部抽取暂停设置。

用户明确选择暂缓 Claude 真实压缩时，可以运行 `py -3 scripts/install.py --check --defer-claude-receipt`。本次仅将缺失的 Claude 回执列为「暂缓，未实测」，不改配置。其余故障、缺失的 Codex 回执、未受信命令、Claude 本地检查等仍照常报告。默认 `--check` 保留完整验收要求。

**权限排查**。只读预检不读取会话正文，不写数据库。应用和检查还会在实际目录创建并清理临时测试文件。安装器为缺失的目录做准备，不改已有 ACL。管理员进程的结果不能代表普通权限。检查器汇总报错后，先区分「文件正被占用」和「拒绝访问」。前者可在相关进程退出后重试。后者请先核对所属账户与有效访问，确需更改时备份 ACL、说明最小授权范围并单独确认。

- `data/reader` 需要列出、遍历和创建文件。主库需要读写，无需授予删除权限或创建子目录权限。SQLite 可能重新创建和清理 `-wal` 和 `-shm`，原有辅助文件需允许维护。不要手工删除主库、WAL 或 SHM。遇到拒绝访问时不会另建库替换旧档。
- `data/codex-snapshots` 需要创建会话目录、写入新文件和追加日志。Claude 集成还会检查快照目录、收件目录和会话指针位置。预检不递归更改历史会话目录。
- 若需回退，核对本次升级日志后按第 6 节撤销本批操作。旧版可能再次遇到原导出权限问题。新旧导出文件均保留。

#### Windows 从 v2026.12.14 继续

已经有独立运行目录时，保留原目录、迁移归档、已安装版本和项目数据。用同一 Windows 账户的普通 PowerShell 解压新核心包。进入新包目录，先确认 `py -3 --version`、`cargo --version`，再对照 `~/.memory-palace-runtime/installed.json` 核对选项。双客户端默认配置可按下面操作。

```powershell
py -3 scripts/install.py --client both --no-app
```

- **四条命令已有 `&`**。若曾在官方命令前手动加过 `& ` 并重新信任，保持原样。预览应列出新版本链接目标，无需重写这四条规则。先用新包的 `py -3 scripts/install.py --check-access` 核对运行目录。若已激活，确认它能从 Codex 读到受信状态。遇到自定义钩子冲突、不同用户目录或信任失败，先暂停切换并排查。无需执行旧版回退或再做初始迁移。
- **四条仍是没有 `&` 的旧命令**。确认 Codex 实际使用 PowerShell。若旧版已开启 `token_budget`，先暂停压缩。核对 `installed.json` 中的 journal 与对应 `backups/<journal>/changes.json`。只有确认上一批单独启用了压缩、前一状态未激活且版本相同，才在退出客户端并经用户同意后执行一次 `py -3 scripts/install.py --rollback` 撤销该激活。否则保留现场，先核对变更记录。重新预览，安装器只迁移旧版完整匹配的四条命令。迁移后按第 3 节重新信任并激活。
- **只改过部分命令、或使用其他 shell**。先保存配置并核对启动环境。只对 Windows PowerShell 及 PowerShell 兼容命令使用此流程。不要盲目在 cmd.exe 命令前加 `&`，不要改其他程序的钩子。

确认预览后，留存当前配置备份，等旧 worker 完成，关闭正在写配置的客户端。若正在使用的助手也要退出，先将新目录路径和以下命令交给用户在普通 PowerShell 执行。每条执行完查看 `$LASTEXITCODE`。应用失败时先查看 `installed.json`，不要盲目重复执行。

```powershell
py -3 scripts/install.py --client both --no-app --apply
py -3 scripts/install.py --check
```

Windows 自测会在临时用户目录通过 PowerShell 执行四条宫殿命令，验证召回提醒、压缩前和结束时各一次入队、压缩回填及回执。真实钩子的信任由 Codex 判断。已激活且命令未变时，无需重复激活。重启后用新标记复测。升级前的回执不计入本次验收。未登录的客户端、手动未测项目单列，`--check` 可因缺少新回执返回 2。

若此前把模型名暂存为 `PROJECT_MEMORY_MODEL_PAUSED`，保持原状。只查变量是否存在。该变量只供识别，无法阻止仍持有活动模型名的旧进程或已启用的系统凭据配置。若检测到 `PROJECT_MEMORY_MODEL`、`data/keyring-enabled` 或仍在处理的任务，先核对暂停状态，不要自动恢复模型或启动真实测试。

**快照权限**。安装、检查和激活会对 `~/.memory-palace-runtime/data/codex-snapshots` 做临时读写测试，并检查已有 `hook-log.jsonl` 的读取和追加权限。原文件内容与已有 ACL 保持不变。如果曾用管理员身份运行，先在普通权限下复查。同一账户能读历史文件，也可能无法写新回执。失败时先备份当前权限，检查该目录和日志的属性 → 安全 → 高级 → 有效访问。确需调整时先征得用户同意，只为当前账户补齐该目录下创建子目录、写入文件、追加日志和清理自测文件所需的权限。不要重置整个运行目录的 ACL 或向所有用户授权。复测通过再继续。

#### 从更早版本迁移

**已有独立安装**。若 `~/.memory-palace-runtime/installed.json` 和客户端软链一致，保留原选项，重新预览、应用。先关闭正在写入配置的其他客户端，避免并发更新。保留老版本以便回退。新增客户端或 GUI 可以重新应用。

**旧版安装在客户端目录里**。安装器遇到同名目录、不同的 MCP 或钩子会停止。此时先完成以下迁移，切勿强行覆盖。

1. 只读核对两个客户端的 `memory-palace`、`skills/continue-session` 和 Claude 的 `skills/session-snapshot-compact` 是否为普通目录或软链，检查真实目标、共享目录和未提交改动。列出涉及的配置文件及注册名，隐藏凭据。用户有旧抽取环境变量时，先提醒重启后的后台任务可能发送排队内容并产生费用。
2. 把迁移清单、备份位置和恢复办法交用户确认。等旧 worker 完成，退出旧阅读器，暂停受影响的客户端。当前助手也要退出时，先给出接续用的新源码路径和下一条命令。把涉及的配置文件、旧入口、链接目标清单存入本机用户私有备份。首次安装的手工备份放在 `~/.memory-palace-runtime/` 之外，安装器会拒绝接管已有内容的普通目录。只将已确认冲突的目录改名留档，保留源码改动和链接指向的原件。
3. 用 JSON 和 TOML 解析器只撤下已确认的旧项。Codex 检查 `~/.codex/hooks.json`、`~/.codex/config.toml` 中的宫殿钩子及 `mcp_servers.memory_palace_recall`。若旧版已接管压缩，配套停用其 `token_budget` 和回填钩子。Claude Code 检查 `~/.claude/settings.json` 中的捕获、提醒和读取路由，以及 `~/.claude.json` 中的 `mcpServers.memory-palace-recall`。保留同组其他规则、用户设置和授权。归属不明时暂停核对。
4. 用新目录里的安装器重新预览，再应用、检查、激活。保留项目的 `.memory-palace/`、旧快照、缓存和客户端原始会话。新快照可从现存源重建，旧缓存中已失去源的内容需另行迁移。
5. 如果切换失败，先检查新安装是否已提交。用第 6 节的 `--rollback` 撤销本次已提交的批次，再按备份清单还原人工移开的旧目录及配置条目，核对是否有后续改动。安装器无法代为恢复安装前的手工操作。确认只剩一个版本后再重启。

## 3. 客户端激活

### Codex

1. 在终端输入 `codex`，再输入 `/hooks`。也可打开桌面设置的 Hooks。找到自己目录下 `.codex/memory-palace` 的四条命令。核对预览路径和用途，再逐条信任并启用 PreCompact、SessionEnd、UserPromptSubmit、SessionStart。最后一个只匹配 compact。
2. 让 agent 运行 `python3 scripts/install.py --activate-codex`。程序通过 Codex 自己的 `hooks/list` 核实状态，再启用实验开关。未通过时保留原配置，检查是否用了不同客户端版本、工作目录或受管策略。不要代写信任哈希。
3. 完整退出并重开 Desktop 或 CLI。在新项目会话确认 `codex mcp list` 包含 `memory_palace_recall`。检查客户端允许使用 `memory_recall`。按第 5 节验证续接。

### Claude Code

1. 退出并新开 Claude Code，输入 `/mcp`，选择 `memory-palace-recall` 检查连接。也可运行 `claude mcp get memory-palace-recall`。
2. 在 `/plugin` 查看 `session-snapshot-compact`，按提示审阅并启用。若缺失，用 `claude plugin validate cc-integration/session-snapshot-compact` 确认清单，检查版本、组织策略和软链。主会话触发，子代理沿用原机制。
3. Windows 的 MCP、提醒和路由用 Python。命令钩子指定 PowerShell 并使用字面量路径。旧 Git Bash 版本的命令请按上方升级说明处理。此路径需原生 Windows 验收。

### 淘记记

在 Finder 按 ⌘⇧G，输入 `~/Applications`，打开“淘记记”。这是由本机源码构建并本地签名的应用。检查目标项目、打开会话、尝试搜索。若某个文件夹无法读取，只授予需要的文件夹访问权限。有权限策略提示时暂停并核对来源。Windows 和 Linux 跳过全部 GUI 步骤。

## 4. 抽取服务

本地召回和压缩组件可以先验收。启用模型抽取后，worker 在钩子唤醒时会处理待办队列，包括已排队的对话窗口，服务商可见这些内容。使用已有环境变量的用户在安装前也要确认这一点。淘记记主动生成概括时会发送会话内容。两者可能产生费用。

1. 用户自己打开终端进入源码目录，执行 `python3 scripts/setup_env.py`。确认数据流向后输入 YES，依次填写 HTTPS 根地址（例如 `https://api.example.org/v1`）、模型、推理档位、隐藏输入的密钥。选择支持 Chat Completions、强制工具调用和 reasoning_effort 的服务。根地址不含 `/chat/completions`。
2. 在系统提示时审核钥匙串或凭据库权限。向导保存到 macOS 钥匙串、Windows 凭据管理器或 Linux Secret Service，仅写本地启用标记。系统凭据库不可用时，可为客户端进程提供四个环境变量 `PROJECT_MEMORY_BASE_URL`、`PROJECT_MEMORY_API_KEY`、`PROJECT_MEMORY_MODEL`、`PROJECT_MEMORY_REASONING_EFFORT`，再执行 `python3 scripts/setup_env.py --use-environment`。此操作保留已有系统凭据。不要在聊天、命令参数和 Git 文件里填写密钥。
3. 重启客户端，先调用 `memory_upstream_check` 查看预览，核对模型和服务地址。只有用户同意才用 `confirm=true` 发起真实探针。未配置时新任务保留在队列中，配置后由后续钩子唤醒。

## 5. 在实际项目验收

- 在正常的本地测试项目（不要用系统临时目录）发一条独特的无敏感标记。让助手执行 `memory_health`，再执行 `memory_list_sessions`。在同一项目新会话用 `memory_recall` 搜索该标记，传四组同义关键词。检查返回正文和会话地址。
- 另建会话发新标记，执行 `/compact`，再问标记是什么。检查同会话的新回执。出现“正在压缩”也可能正常。自动压缩需在长任务中另验。详见[压缩指南](docs/COMPACTION.md)。
- 用 `continue-session` 按上方「真实接续验收」核对干净导出和完整分页。原始记录已丢失时，导出可能不可用。项目中 `.memory-palace/` 请加入本地忽略规则。
- 重新运行 `python3 scripts/install.py --check`。逐项说明用户已完成、尚需处理和未实际测试的部分。若需历史抽取，先用安装目录 venv 的 Python 运行 `scripts/backfill_codex.py` 或 `cc-integration/cc_backfill_driver.py --dry-run`。报告规模及费用风险，经确认才加 `--apply`，Claude 侧去掉 `--dry-run`。

## 6. 回退和排障

退出相关客户端和淘记记后运行 `python3 scripts/install.py --rollback`。每次只撤销一批。最近一次若是激活，则先撤销开关，再次执行才撤销前一次安装。配置被其他程序改写时，安装器只撤销仍匹配的宫殿条目，冲突时停止。备份在 `~/.memory-palace-runtime/backups/`，包含私有客户端配置，不要上传。版本、历史文件、项目数据库和系统凭据不会自动删除。

若构建失败，检查 Python 的 `venv`、`pip`、Rust 及编译器是否齐全，确认 PyPI 和 crates.io 可访问。失败版本隔离为 `failed-*`。锁残留时核对其他安装进程与上次日志后再处理。若软链损坏，按 `installed.json` 的 release 和项目地图逐条恢复。若压缩回填失败，停止依赖上文，按[指南](docs/COMPACTION.md)处置。
