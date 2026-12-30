# session-snapshot-compact

A Claude Code mod that replaces the conversation summary normally produced at
compaction with a snapshot of the current session. On a manual `/compact` or an
automatic compaction, the hook answers the `session.compact` event itself, so
Claude Code never asks a model to summarize.

## Architecture

The hooks module is a thin bridge. All snapshot work runs in a Rust binary:

```
hooks/register.js                  bridge: reads session id/window, writes the
                                   event to an inbox, runs the builder
native/src/main.rs                 Rust builder: render, budget, truncate,
                                   write snapshot + run record
~/.claude/hooks/bin/               installed binary
  claude-session-snapshot-compact
```

The bridge writes the event JSON in parts of at most 3.5 MB (the `$.fs.write`
per-file limit is 4 MiB), runs the binary with the inbox path, and returns the
builder's `{ messages }` or `{ skip }`. The builder is called with
`$.process.run`, so it runs under the same user and inherits the session's
environment.

The deshelled snapshot — every user and assistant text message, with tool
calls and tool results dropped entirely — is written to
`~/.claude/session-snapshots/<session-id>/snapshot-<UTC>-<trigger>.md`, along
with `last-compaction.json` recording trigger, message count, character count,
budget, path, replacement size, and elapsed time. The next context window gets
the full snapshot when it fits.

## Build and install

```sh
cd native
cargo build --release
install -m 755 target/release/claude-session-snapshot-compact \
  ~/.claude/hooks/bin/claude-session-snapshot-compact
```

The mod directory auto-loads from `~/.claude/skills/` (a skills-directory
plugin). `SESSION_SNAPSHOT_COMPACT_BIN` overrides the binary path for tests or
non-standard installs.

## Budget and truncation

The cap is a fixed 50,000 characters since 2026-12-29 and does not scale with
the context window. `SESSION_SNAPSHOT_COMPACT_MAX_CHARS` can lower it (down to
2,000); it cannot raise it above 50,000.

When the snapshot is over budget, older messages are dropped from the front,
the context starts with `[开头已压缩]`, and the full snapshot file path is
included. The file itself always holds the full user/assistant text. Messages
with no text (tool-only turns) contribute no section.

Since 2026-12-29 the primary source is the session's own transcript
(`~/.claude/projects/*/<session_id>.jsonl`), rebuilt from scratch each time;
messages from the engine's increment that the transcript lacks are polled for
up to one second, then appended under an allowlist (texts the transcript
already knows but hides — non-human origin, meta, sidechain, wrappers such as
`<task-notification>` — never re-enter). Only when the transcript is missing
does the builder chain the newest stored snapshot instead. Its own injected
replacement is never reingested, and an unreadable previous snapshot fails
closed with a skip instead of silently dropping history.

The estimate follows the Claude-series table; the local model's tokenizer may
differ, so 40k is an approximate conservative cap.

It applies to the main conversation only. A subagent's or fork's own compaction
keeps the normal summary, because the snapshot files are keyed by the main
session.

## Tests

- `cargo test` in `native/`: rendering, tool-content dropping, budget, front
  truncation, CJK/emoji truncation, sanitization.
- `claude plugin test`: the bridge returns builder messages, passes a skip
  through, and fails closed when the binary is missing.

## Diagnostics

Each run also appends one JSON line to
`/tmp/memory-palace-logs/cc-compact.jsonl` (`MEMORY_PALACE_DIAG_DIR` overrides
the directory). It carries the same counters as `last-compaction.json`,
including `incrementTotal`, `incrementMatched`, `incrementHiddenDropped`,
`incrementFiltered`, `incrementAppended`, `transcriptWaitPolls` and
`transcriptWaitMs`; skips log an `event: skip` line with the error. The
Python recall side writes its own per-component JSONL files there.
