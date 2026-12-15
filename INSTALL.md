# Install and verify Project Memory

[中文版](INSTALL.zh-CN.md) · [Architecture](docs/PROJECT_MAP.md) · [Compaction](docs/COMPACTION.md)

## Agent workflow

Detect the OS, clients and any previous installation. Keep existing checkouts intact. Use a new directory for [v2026.12.14.4](https://github.com/JC-SYSU/project-memory/releases/tag/v2026.12.14.4). On Windows or Linux extract the [headless source package](https://github.com/JC-SYSU/project-memory/releases/download/v2026.12.14.4/project-memory-core-v2026.12.14.4.zip) and check that the hidden Claude plugin manifest is present. GitHub's automatic source archives include the macOS reader. Another way to fetch only the core files is a filtered Git checkout.

```sh
git clone --depth 1 --branch v2026.12.14.4 --filter=blob:none --no-checkout https://github.com/JC-SYSU/project-memory.git
cd project-memory
git sparse-checkout init --cone
git sparse-checkout set src scripts native cc-integration skills prompts templates tests tools docs
git checkout --detach v2026.12.14.4
git describe --tags --exact-match
```

For the complete macOS version use `git clone --depth 1 --branch v2026.12.14.4 https://github.com/JC-SYSU/project-memory.git` and enter the checkout. Run the preview, explain the affected paths, the change to compaction and possible provider charges. Apply with the user's authorization. Walk the user through each pending action one at a time. Before asking them to restart, give them the checkout path and the next check command. Resume with checks after restart. Report automatic checks, manual outcomes and outstanding work separately.

## Requirements

Use the current account and default Codex and Claude user directories. Check `python3 --version`, `cargo --version` and `rustc --version`. Use Python 3.11–3.14 with venv, pip and SQLite FTS5, stable [Rust](https://rustup.rs/) and a C compiler. PyPI and Cargo dependencies are downloaded on first build.

On Windows use PowerShell and replace `python3` below with `py -3`. Use local NTFS in a private profile. Open Visual Studio Installer → Build Tools → Modify → Desktop development with C++. Include MSVC and a Windows SDK, then install the MSVC Rust toolchain. A 1314 error indicates missing link permission. Open Settings, search for Developer Mode and review whether to enable it, then retry. Ask the administrator on managed machines. Run the installer as the ordinary user.

The full reader build needs macOS 15+ and Xcode with support for the .icon format. Launch Xcode once to install its components, then verify `xcrun --find actool`. For a headless installation on macOS, use `--no-app` on both preview and apply.

## Install

```sh
python3 scripts/install.py
python3 scripts/install.py --apply
python3 scripts/install.py --check
```

Clients are detected via PATH and known macOS desktop bundles. Specify `--client codex`, `--client claude` or `--client both` when needed. `--no-skill` skips continue-session and `--no-route-hook` skips the Claude session reading router. Keep the same options on subsequent installs. The installer copies selected sources to `~/.memory-palace-runtime/releases/<id>`, creates a private venv, builds the native components, and runs an isolated smoke test before registering links, hooks and MCP. The source checkout is retained.

Exit 0 from apply means installation completed. A check returns 0 when its automated gates pass, 2 for pending steps and 1 for errors. Check with the user before running paid probes or processing historical sessions.

## Windows upgrade from v2026.12.14.3

Follow the same upgrade steps below. This build starts runtime refresh, worker and health processes without a console. Restart clients and reconnect MCP after upgrading. Check for window flashes and focus changes during prompts, recall, reading, handoff, compaction and exit. Client launchers and interactive terminals remain under their own control.

## Windows upgrade from v2026.12.14.2

Use an ordinary PowerShell window under the account running the clients. In the new package run `py -3 scripts/install.py --check-access`, then preview with `py -3 scripts/install.py --client both --no-app` or your original options. After approval, back up your settings, stop active writers and apply with the same options and `--apply`. Retain your current extraction and activation choices. Run `--check` or, if explicitly deferring the live Claude receipt, `--check --defer-claude-receipt`.

Restart the clients and confirm that the MCP tool list includes `memory_read_session_page` and the linked skill has been updated. Use an innocuous test session with a random marker, a decision and a numbered task. In a fresh session in that project give only the original ID. Verify the skill obtains an export ID and reads consecutive pages from offset zero through the final page. Require `complete=true`, `next_offset=null` and a final offset equal to the document length. Verify the first timestamp and the details against the original. Record file access separately. A successful installer read does not establish the client's filesystem access. No workspace copy or ACL change is needed.

## Windows upgrade from v2026.12.14.1

Open a normal PowerShell window under the account that runs the clients. Extract the new core package to a fresh private directory. Run `py -3 scripts/install.py --check-access` there. This checks the actual runtime without writing. If the original export folder denies access, new exports can use `data/exports-local` within the same private runtime. Original exports and ACLs stay intact. An older installed version still uses its original directory until the upgrade. Never replace the shared database or remove WAL or SHM files manually.

Preview with `py -3 scripts/install.py --client both --no-app` or the original client options. Resolve reported failures first. Keep your activation state, reviewed commands, backups, and extraction preferences. After approval and once writers are stopped, apply with the same options and `--apply`. Use `--check` to verify the installed version. These steps use disposable file probes and synthetic MCP sessions. Restart the clients. Test `memory_list_sessions`, `memory_read_session`, and `continue-session` using a new harmless marker, then retest search and compaction.

If the user explicitly defers live Claude compaction, run `py -3 scripts/install.py --check --defer-claude-receipt`. This flags a missing Claude receipt as untested for this invocation only. Other checks remain active. A normal check still reports missing receipts as pending.

## Continue an existing Windows installation from v2026.12.14

Use the new core package in a separate directory as the same ordinary user. Keep the old runtime, project data and backups. For the default two-client setup preview with `py -3 scripts/install.py --client both --no-app`. If you added the PowerShell call operator `& ` to the four original commands, leave it in place. Run the access check described above. Verify trust in Codex. If command text and activation are unchanged, no new activation is needed.

For four unmodified legacy commands, confirm the client uses PowerShell. Pause compaction if already active. Inspect the last journal against the previous state. Only if that transaction solely activated compaction on the same release, close the client and obtain approval to roll back that single activation before upgrading. Stop on unknown changes. Re-preview after rollback. Review and trust changed commands before activation. Do not use the PowerShell prefix for a cmd.exe client.

After preview and approval, back up client configurations, stop writers and run `py -3 scripts/install.py --client both --no-app --apply` followed by `py -3 scripts/install.py --check`. Use the original options for other setups. A synthetic PowerShell test exercises all four commands. The current account needs read and write access to `data/codex-snapshots` and append access to its log. On failure review the effective permissions of that account only. The installer leaves existing ACLs intact. Restart and test a new marker. Old receipts do not count. A missing client receipt can leave exit status 2. Preserve any existing extraction pause. A saved `PROJECT_MEMORY_MODEL_PAUSED` value alone cannot prevent an old process with active credentials from sending work. Keep manual backups outside the runtime on first installation.

## Activate each client

1. In Codex open `/hooks` or desktop Settings → Hooks. Review and enable the memory-palace entries for PreCompact, SessionEnd, UserPromptSubmit and SessionStart. Run `python3 scripts/install.py --activate-codex` after trust review. It checks the app server's own hook status before enabling the experimental token budget feature. Completely restart the client. Confirm `memory_palace_recall` in `codex mcp list` and allow the recall tool in the client. If trust verification fails, check the selected runtime and organizational policy. Leave trust records under client control.
2. Open a fresh Claude Code session. Check `/mcp` or `claude mcp get memory-palace-recall` for connectivity. Review `session-snapshot-compact` under `/plugin`. Run `claude plugin validate cc-integration/session-snapshot-compact` to troubleshoot. Use a version supporting directory plugins and session.compact. Managed policy may limit mods. Windows hooks use PowerShell, and the reminder, MCP and router run through Python.
3. On macOS open Finder → Go → Go to Folder → `~/Applications`. Launch 淘记记. The build uses a local signature. Check the project list and open a session. Grant only needed folder access. The app is optional and the headless backend works independently.

## Extraction and data

Local snapshot search works before model setup. Extraction sends windows of conversation text to an external provider and can incur charges. Existing process settings may enable it immediately. An active worker can process previously queued items. Reader title generation also sends conversation text when requested.

Have the user run `python3 scripts/setup_env.py` privately in their own terminal. Enter YES, an HTTPS API root such as `https://api.example.org/v1`, a model supporting Chat Completions with forced tool calls, reasoning effort, then the hidden API key. The wizard stores the settings together in Keychain, Credential Manager or Secret Service. Alternatively supply `PROJECT_MEMORY_BASE_URL`, `PROJECT_MEMORY_API_KEY`, `PROJECT_MEMORY_MODEL` and `PROJECT_MEMORY_REASONING_EFFORT` to every client process, then use `python3 scripts/setup_env.py --use-environment`. Keep credentials out of chats and command arguments. Restart clients and preview `memory_upstream_check`. Obtain separate approval for `confirm=true`.

## Verify and maintain

In a normal test project send a unique marker. Check `memory_health`, `memory_list_sessions` and a clean `memory_read_session` export, then test the continue-session skill. Use `memory_recall` with four related keyword groups from a new session in the same project. Check the returned text and message address. For compaction, send a new marker, run `/compact`, ask for the marker, and check for a fresh receipt. Test automatic compaction separately on a long task. Rerun `--check`. This command verifies synthetic MCP calls and component behavior. Verify the actual client's response and provider connection independently.

Use the installed venv for optional historical intake. Preview with `scripts/backfill_codex.py` or `cc-integration/cc_backfill_driver.py --dry-run`. Show the estimated scope and cost risks. Only after consent use `--apply` instead of dry run.

For upgrades, let the old worker finish, close the old reader and stop clients writing to configuration. Run preview and apply with the same options from the new directory. If a legacy directory, skill, hook or MCP conflicts, check for edits and shared symlinks. List affected paths and registration names and get approval. Save private copies of affected configuration files and link targets. Rename only confirmed conflicting directories and remove only verified legacy entries with JSON/TOML-aware tools. Keep unrelated settings and project stores. Retire old token_budget and its hook together. Keep legacy caches until missing-source archives have been accounted for. The new shared database rebuilds from available session sources. Rerun preview before applying. After rolling back any new transactions, restore manual migration changes separately from your private backup.

To roll back, exit clients and the reader. Run `python3 scripts/install.py --rollback` once per transaction, including a separate activation if used. Inspect `~/.memory-palace-runtime/backups` when later edits conflict. The installer preserves releases, data, backups and system credentials. Keep backups private. For build failures check compiler, virtual environment, dependency access and the failed release directory. For missing links use `installed.json` and the project map to check expected paths.
