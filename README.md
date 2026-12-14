[中文版](README.zh-CN.md) · [Install](INSTALL.md) · [Project map](docs/PROJECT_MAP.md)

# Project Memory · 记忆宫殿

Ask why a decision was made last week. Codex and Claude Code can search visible messages from earlier conversations in the same project, read the surrounding evidence, and continue from a session ID.

## Paste this into Codex or Claude Code

```text
Install Project Memory for this user from https://github.com/JC-SYSU/project-memory for the Codex and Claude Code clients present. Detect the OS first. On Windows and Linux use git clone --filter=blob:none --no-checkout and the sparse checkout list in INSTALL.md. Never fetch apps/ or GUI assets there. Include the reader by default on macOS. Read INSTALL.md at the checked-out revision and follow the agent workflow. Preview the changes, keep the checkout, existing settings and data, and apply once approved. For each manual action tell me where to click, what to enter privately, how to verify, then continue. Never ask me to paste secrets here. Obtain separate consent before paid probes or historical backfill. Run --check, run --activate-codex after trust is confirmed, then check again. Report passed, pending, untested items and rollback steps separately.
```

## What's included

- On-demand Rust snapshots, a per-project SQLite FTS5 message index, Chinese tokenization, stable message addresses, and a default read budget of about 4,000 tokens per message and 8,000 per call. Local recall works without a separate model subscription.
- Session listing, clean exports, a linked `continue-session` skill, and a macOS 15+ reader (淘记记).
- Snapshot-based context renewal for Codex after hook review and a Claude Code main-session compaction mod. Each saves a full local file and provides a bounded view to the agent.
- Optional background extraction and review using a separate Chat Completions provider. Enabling extraction sends conversation windows to that service and may cost money. Backfilling old sessions is a separate decision.

The per-user runtime, virtual environment, snapshots and backups live in `~/.memory-palace-runtime/`. Client folders contain registration settings and links. Each project's `.memory-palace/` stores its queue, captures, records and search indexes. Exclude it from Git. Removing one project's database leaves archived snapshots intact.

See [installation and rollback](INSTALL.md), [release checks and platform status](docs/RELEASE.md) and [license](LICENSE). Third-party assets retain their own terms.
