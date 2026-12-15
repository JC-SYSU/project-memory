[中文版](README.zh-CN.md) · [Install](INSTALL.md) · [Project map](docs/PROJECT_MAP.md)

# Project Memory · 记忆宫殿

Ask why a decision was made last week. Codex and Claude Code can search visible messages from earlier conversations in the same project, read the surrounding evidence, and continue from a session ID.

## Paste this into Codex or Claude Code

Windows users can download the [v2026.12.14.4 core package](https://github.com/JC-SYSU/project-memory/releases/download/v2026.12.14.4/project-memory-core-v2026.12.14.4.zip). If you already added the PowerShell call operator to the four Codex hooks, keep those changes and follow the [upgrade instructions](INSTALL.md).

```text
Install or upgrade Project Memory for this user from https://github.com/JC-SYSU/project-memory/releases/tag/v2026.12.14.4 for the Codex and Claude Code clients present. On Windows and Linux download only project-memory-core-v2026.12.14.4.zip. Check out the release tag and include the reader by default on macOS. Use a fresh directory and follow INSTALL.md. Check for an existing installation, preview the changes, keep all checkouts, settings and data, and apply once approved. Guide me through one manual action at a time and verify the result. Never ask for secrets in chat. Obtain separate consent before enabling extraction, paid probes or historical backfill. Run --check. Only run --activate-codex for an inactive integration once its hooks are trusted. Restart and verify. Report passed, pending, untested items and rollback steps separately.
```

## What's included

- On-demand Rust snapshots, a per-project SQLite FTS5 message index, Chinese tokenization, stable message addresses, and a default read budget of about 4,000 tokens per message and 8,000 per call. Local recall works without a separate model subscription.
- Session listing, clean Markdown exports and a linked `continue-session` skill. Clients can read the same document through `memory_read_session_page` when the export directory is outside their file access scope. A desktop reader (淘记记) is available for macOS 15+.
- Snapshot-based context renewal for Codex after hook review and a Claude Code main-session compaction mod. Each saves a full local file and provides a bounded view to the agent.
- Optional background extraction and review using a separate Chat Completions provider. Enabling extraction sends conversation windows to that service and may cost money. Backfilling old sessions is a separate decision.

The per-user runtime, virtual environment, snapshots and backups live in `~/.memory-palace-runtime/`. Client folders contain registration settings and links. Each project's `.memory-palace/` stores its queue, captures, records and search indexes. Exclude it from Git. Removing one project's database leaves archived snapshots intact.

See [installation and rollback](INSTALL.md), [release checks and platform status](docs/RELEASE.md) and [license](LICENSE). Third-party assets retain their own terms.
