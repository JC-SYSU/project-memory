[中文版](README.zh-CN.md) · [System map](docs/PROJECT_MAP.md)

# Project Memory · 记忆宫殿

Project Memory keeps earlier coding conversations usable. Codex and Claude Code can search visible messages from previous sessions in the same project, read a specific session by ID, and carry context across compaction without asking a model to write a summary.

## What it includes

- **Whole-session recall over MCP** — one stdio MCP server (`memory-palace-recall`) shared by Codex and Claude Code, exposing five tools: `memory_recall` (message-level search over deshelled session snapshots), `memory_list_sessions` and `memory_read_session` (session lookup and clean Markdown export), plus the experimental slice tools `memory_search_slices` and `memory_read_slice`. The only active recall branch is `snapshot`: a Rust backend refreshes full deshelled conversations into a shared local SQLite snapshot database, and recall indexes the start of each message (about 4,000 tokens per message and 8,000 per call by default). Original text stays local; recall itself calls no model.
- **Session snapshots and compaction** — For Codex, a Rust hook on `SessionStart` (`^compact$`) flushes the shared snapshot database, saves the full text under `~/.codex/session-snapshots/`, and injects a bounded view as `additionalContext`. For Claude Code, the `session-snapshot-compact` mod replaces the compaction summary for main sessions: a thin JS bridge runs a Rust builder that writes the full snapshot and returns the bounded replacement messages. Snapshots keep only visible user and assistant text.
- **淘记记 (Memory Palace Reader)** — a native macOS 15+ SwiftUI reader that browses projects, sessions and visible dialogue, and reads the same shared snapshot database as recall.

The previous background extraction path (queue, worker, records and review items) is retired. Only snapshot recall, snapshot compaction and the reader remain active.

## Repository layout

The authoritative system map and component list are in [`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md).

| Path | Contents |
|---|---|
| `src/memory_palace/` | Python package: recall MCP server, snapshot recall, session browser and export, slice index, Codex recall reminder hook, session CLI. Top-level `src/*.py` files are compatibility shells kept until installed configs migrate. |
| `native/transcript/` | Shared Rust snapshot backend (`snapshot-backend` helper) and the Codex compaction hook binary. |
| `apps/MemoryPalaceReader/` | macOS Swift reader app; builds on `native/transcript` as its session backend. |
| `integrations/claude-code/` | Claude Code compaction mod source and shell hooks; see its [`README.md`](integrations/claude-code/README.md). |
| `integrations/codex/` | Codex-side component ownership and notes; see its [`README.md`](integrations/codex/README.md). |
| `skills/continue-session/` | The `continue-session` skill for reading or resuming a specified session. |
| `templates/codex/` | Example Codex hook and MCP configuration files. |
| `templates/claude/` | Example Claude Code hook and MCP configuration files. |
| `scripts/` | Release installer (`install.py`, layout/config/check modules) and isolated install tests. |
| `docs/` | Architecture documents and contracts; start at [`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md). |
| `tests/` | Python tests and the isolated acceptance runner. |
| `tools/` | Operational probes. `docs/archive/` and `tools-archive/` hold development and experiment history and are not part of a release. |

## Local dependencies

- **Python 3.11+** for the MCP server, session tools and hooks (`pyproject.toml` declares `>=3.10`; the local runtime uses 3.11). Dependencies declared in `pyproject.toml`: `mcp>=1.14.1,<2`, `pydantic>=2,<3`, `anyio>=4,<5`, `jieba==0.42.1`, and `zstandard` on Python below 3.14.
- **Rust with Cargo** to build the shared snapshot backend and Codex hook (`native/transcript/`) and the Claude Code compaction builder (`integrations/claude-code/session-snapshot-compact/native/`).
- **macOS 15+ with the Swift/Xcode toolchain** to build 淘记记. The signed app does not bundle Python; its build uses the local signing identity `Memory Palace Local Signing` (see [`apps/MemoryPalaceReader/README.md`](apps/MemoryPalaceReader/README.md)).

## Runtime components

**MCP server**

- Codex reads `[mcp_servers.memory_palace_recall]` from `~/.codex/config.toml` and starts the server with `python3 -B -m memory_palace.recall_mcp_server` once the package is installed (the current local config still uses the compatibility shell `src/memory_palace_recall_mcp_server.py`).
- Claude Code reads `mcpServers.memory-palace-recall` from `~/.claude.json`. A small wrapper script `cd`s to `$CLAUDE_PROJECT_DIR` and then execs the same module, because the server binds its startup directory to the project database.

**Hooks and skills**

| Client | Hook | Source / entry |
|---|---|---|
| Codex | `UserPromptSubmit`: injects the recall reminder every turn | `memory_palace.codex_recall_hook` (local config still points to the compatibility shell `src/codex_recall_prompt_hook_runner.py`) |
| Codex | `SessionStart` with matcher `^compact$`: writes and injects the snapshot | installed binary `~/.codex/hooks/bin/codex-session-snapshot-compact-hook`, built from `native/transcript/src/bin/codex-session-snapshot-compact-hook.rs` |
| Claude Code | `SessionStart`: one recall reminder per new session when the project has a database, silent on resume | `integrations/claude-code/hooks/palace-session-reminder.sh` |
| Claude Code | `PreToolUse` (`Bash\|Read\|Grep\|Glob`), optional: blocks direct reads of raw session files and points to `memory_read_session` | `integrations/claude-code/hooks/route-session-read.sh` |

The `continue-session` skill lives in `skills/continue-session/`. The Claude Code compaction mod lives in `integrations/claude-code/session-snapshot-compact/` and is loaded from the skills directory; its compiled builder is installed at `~/.claude/hooks/bin/claude-session-snapshot-compact`.

Example Codex configuration files are in [`templates/codex/`](templates/codex/) and Claude Code configuration files in [`templates/claude/`](templates/claude/), with placeholder values (`<PM_REPO>`, `<PYTHON>`, `<HOME>`). Installed binaries and runtime data locations are listed in [`INSTALL.md`](INSTALL.md).

## Tests

```sh
python3 -B tests/run_isolated_acceptance.py
```

The isolated acceptance runs against a temporary HOME with synthetic data: it builds the `native/transcript` release binaries, runs the Rust unit tests, then runs every test in `tests/`. A separate local production gate, not kept in this repository, also checks the real client configuration, hooks, installed binaries and both compaction components: `~/.codex/project-memory/tests/run_production_gate.py`.

## Installation

See [`INSTALL.md`](INSTALL.md) (Chinese) for the release installer (`scripts/install.py`), preview/apply/check/rollback flow, client registration and current limits. macOS and Linux are supported; Windows is not yet ported. Do not reuse installation commands from older public releases: component paths and the active feature set have changed.

## Documentation

[`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md) is the authoritative system map; the other documents in `docs/` describe the recall contract, snapshot backend, cross-project session access and compaction components.

## License

MIT; see [`LICENSE`](LICENSE). Third-party assets keep their own terms, for example `apps/MemoryPalaceReader/Rendering/markdown-it-LICENSE`.
