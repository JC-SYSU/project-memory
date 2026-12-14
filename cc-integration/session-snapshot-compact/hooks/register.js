// Session snapshot compaction mod — Rust bridge.
//
// Claude Code normally asks a model to summarize the conversation when it
// compacts. This mod answers the `session.compact` event itself and never calls
// `next`, so core's summarizer is skipped.
//
// The snapshot builder is a Rust binary: native/src/main.rs, installed as
// ~/.claude/memory-palace/bin/claude-session-snapshot-compact. This module only:
//   1. reads the session id and context window from the mods API,
//   2. writes the event JSON to an inbox in parts under the 4 MiB fs limit,
//   3. runs the builder and returns its `{ messages }` or `{ skip }`.
//
// The hook must return a result instead of throwing. A hook that throws is
// skipped, and the summarizer would then run — the exact behavior this mod
// exists to prevent. Every path below is caught and converted to `{ messages }`
// or `{ skip }`.

const TRIGGERS = ['manual', 'auto'];
// Keep each inbox part below $.fs.write's 4 MiB per-file limit.
const INBOX_LIMIT_BYTES = 3_500_000;
const RUN_TIMEOUT_MS = 25_000;
const BIN_PATH = '.claude/memory-palace/bin/claude-session-snapshot-compact';

export function register(on) {
  on('session.compact', { trigger: TRIGGERS }, compactToSnapshot)
    // A throwing hook is skipped and core would summarize. Answer with a skip
    // instead so the hook can never turn into a summary pass.
    .catch(() => ({ skip: 'session-snapshot-compact: hook failed' }));
}

async function compactToSnapshot($, e, next) {
  // `agentId` is set when a subagent's or fork's own transcript compacts. The
  // snapshot paths and record belong to the main session, so leave those loops
  // on the normal compaction path.
  if (e.agentId) return next(e);

  const messages = Array.isArray(e.messages) ? e.messages : [];
  if (messages.length === 0) {
    return { skip: 'session-snapshot-compact: no transcript messages' };
  }

  try {
    const sessionId = await safe(() => $.session.id(), 'unknown-session');
    const usage = await safe(() => $.session.usage(), null);
    const candidate = await safe(() => $.env.get('USERPROFILE'), '');
    const profile = /^[a-z]:[\\/]/i.test(candidate || '') ? candidate : '';
    const home = profile || await safe(() => $.env.get('HOME'), '');
    if (!home) return { skip: 'session-snapshot-compact: user home unavailable' };
    const override = await safe(
      () => $.env.get('SESSION_SNAPSHOT_COMPACT_MAX_CHARS'), null);
    const parsedOverride = Number(override);

    const input = {
      session_id: sessionId,
      trigger: e.trigger,
      window: usage && usage.context && Number(usage.context.window) || null,
      max_chars_override: Number.isFinite(parsedOverride) ? parsedOverride : null,
      home,
      messages,
    };

    const nonce = Date.now() + '-' + Math.random().toString(36).slice(2, 10);
    const inbox = `${home}/.memory-palace-runtime/data/claude-snapshots/.inbox/${nonce}`;
    await writeInbox($, inbox, JSON.stringify(input));

    const bin = await resolveBin($, home, !!profile);
    const run = await $.process.run([bin, inbox], { timeoutMs: RUN_TIMEOUT_MS });
    if (!run || run.exitCode !== 0) {
      const code = run && run.exitCode;
      const stderr = run && typeof run.stderr === 'string' ? oneLine(run.stderr).slice(0, 200) : '';
      return {
        skip: `session-snapshot-compact: builder exited ${code}${stderr ? ': ' + stderr : ''}`,
      };
    }

    const result = JSON.parse(run.stdout);
    if (result && typeof result.skip === 'string') return { skip: result.skip };
    if (!result || !Array.isArray(result.messages) || result.messages.length === 0) {
      return { skip: 'session-snapshot-compact: builder returned no messages' };
    }
    return { messages: result.messages };
  } catch (err) {
    return { skip: 'session-snapshot-compact: ' + describe(err) };
  }
}

async function resolveBin($, home, windows) {
  const override = await safe(
    () => $.env.get('SESSION_SNAPSHOT_COMPACT_BIN'), '');
  if (typeof override === 'string' && override.length > 0) return override;
  const path = `${home}/${BIN_PATH}` + (windows ? '.exe' : '');
  const exists = await safe(() => $.fs.exists(path), false);
  if (!exists) {
    throw new Error(`snapshot builder missing at ${path}`);
  }
  return path;
}

// Splits the JSON text into parts by UTF-8 byte budget. Slices follow code
// points so a surrogate pair is never cut; parts reassemble byte-identically
// when the builder concatenates them.
async function writeInbox($, dir, text) {
  const encoder = new TextEncoder();
  let index = 0;
  let offset = 0;
  if (text.length === 0) {
    await $.fs.write(`${dir}/part-000.json`, '');
    return;
  }
  while (offset < text.length) {
    let size = Math.min(500_000, text.length - offset);
    let piece = sliceAtCodePoint(text, offset, offset + size);
    let bytes = encoder.encode(piece).length;
    while (bytes > INBOX_LIMIT_BYTES && piece.length > 1) {
      size = Math.max(1, Math.floor(piece.length * INBOX_LIMIT_BYTES / bytes));
      piece = sliceAtCodePoint(text, offset, offset + size);
      bytes = encoder.encode(piece).length;
    }
    await $.fs.write(
      `${dir}/part-${String(index).padStart(3, '0')}.json`, piece);
    offset += piece.length;
    index += 1;
  }
}

function sliceAtCodePoint(text, start, end) {
  if (end < text.length) {
    const next = text.charCodeAt(end);
    if (next >= 0xdc00 && next <= 0xdfff) end -= 1;
  }
  if (end <= start) end = start + 1;
  return text.slice(start, end);
}

function oneLine(text) {
  return text.replace(/\s+/g, ' ').trim();
}

function describe(err) {
  return err && err.message ? String(err.message) : String(err);
}

async function safe(fn, fallback) {
  try {
    return await fn();
  } catch {
    return fallback;
  }
}
