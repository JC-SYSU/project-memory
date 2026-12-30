//! Claude Code `session.compact` snapshot builder.
//!
//! The hooks module in `hooks/register.js` is a thin bridge: it writes the
//! event (session id, trigger, window, messages) into an inbox directory and
//! runs this binary. Everything a compaction needs happens here: rendering the
//! transcript, the fixed 50k-character budget, front truncation, writing the
//! complete snapshot, and the run record.
//!
//! The binary always exits 0 and prints one JSON object: `{ "messages": [...] }`
//! on success, `{ "skip": "..." }` on failure. A skip keeps the conversation as
//! it is; it never falls back to a model summary.

use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

// Fixed inline budget for the compaction replacement: 50,000 characters. This
// is both the default and the hard cap, and it deliberately does not scale with
// the context window, so every compaction gets the same predictable inline
// size. At the Chinese-dominant lower bound from the conversion table
// (80k chars / 100k tokens), 50k chars is about 62.5k Claude tokens, so even
// the densest text stays well inside the window; English/code stays lower
// still. Raised from 40k to keep more recent messages inline instead of
// leaving them behind the snapshot path.
const DEFAULT_MAX_CONTEXT_CHARS: usize = 50_000;
const MAX_CONTEXT_CHARS: usize = 50_000;
const MIN_OVERRIDE_CHARS: usize = 2_000;
const HEADER_RESERVE: usize = 900;

// Short wait for the transcript jsonl to catch up with the engine's increment.
// The transcript is the only source carrying origin metadata, so newest messages
// that are not on disk yet are polled for briefly; only what still cannot be
// found falls back to the (allowlisted) e.messages append.
const TRANSCRIPT_WAIT_BUDGET_MS: u64 = 1_000;
const TRANSCRIPT_WAIT_INTERVAL_MS: u64 = 50;

#[derive(Default, Clone, Copy)]
struct IncrementStats {
    total: usize,
    matched: usize,
    hidden_dropped: usize,
    filtered: usize,
    appended: usize,
}

struct Input {
    session_id: String,
    trigger: String,
    // Still parsed from the inbox for compatibility, but no longer affects the
    // budget: the inline cap is fixed at 50,000 characters.
    #[allow(dead_code)]
    window: Option<f64>,
    max_chars_override: Option<f64>,
    home: PathBuf,
    messages: Vec<Value>,
}

fn main() {
    let started = Instant::now();
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 2 {
        emit(json!({"skip": "session-snapshot-compact: expected an inbox directory argument"}));
        return;
    }
    let inbox = PathBuf::from(&args[1]);
    cleanup_stale_inboxes(&inbox);
    let input = match read_input(&inbox) {
        Ok(input) => input,
        Err(error) => {
            let _ = fs::remove_dir_all(&inbox);
            emit(json!({"skip": format!("session-snapshot-compact: {error}")}));
            return;
        }
    };
    let _ = fs::remove_dir_all(&inbox);

    match compact(&input, started) {
        Ok(messages) => emit(json!({"messages": messages})),
        Err(error) => {
            diag_log_line(
                "cc-compact",
                &json!({
                    "ts": now_stamp(),
                    "event": "skip",
                    "session": input.session_id,
                    "trigger": input.trigger,
                    "error": error,
                }),
            );
            emit(json!({"skip": format!("session-snapshot-compact: {error}")}))
        }
    }
}

// Append one JSON line to the shared diagnostic log (`/tmp/memory-palace-logs/<component>.jsonl`
// or `$MEMORY_PALACE_DIAG_DIR`). Best effort: logging must never break compaction.
fn diag_log_line(component: &str, value: &Value) {
    // Unit tests drive the builder directly; keep them out of the real log.
    if cfg!(test) && std::env::var_os("MEMORY_PALACE_DIAG_DIR").is_none() {
        return;
    }
    let dir = std::env::var_os("MEMORY_PALACE_DIAG_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/tmp/memory-palace-logs"));
    let _ = fs::create_dir_all(&dir);
    let _ = set_mode(&dir, 0o700);
    let path = dir.join(format!("{component}.jsonl"));
    if let Ok(mut file) = fs::OpenOptions::new().create(true).append(true).open(&path) {
        use std::io::Write;
        let _ = writeln!(file, "{value}");
        let _ = set_mode(&path, 0o600);
    }
}

fn emit(value: Value) {
    println!("{value}");
}

// A run that fails before the builder starts leaves its inbox behind (the
// write side has no delete call). Every later run removes inboxes older than
// an hour, so transcript copies do not accumulate.
fn cleanup_stale_inboxes(inbox: &Path) {
    let Some(parent) = inbox.parent() else { return };
    let Ok(entries) = fs::read_dir(parent) else { return };
    let now = SystemTime::now();
    for entry in entries.flatten() {
        let path = entry.path();
        if path == inbox {
            continue;
        }
        let Ok(modified) = entry.metadata().and_then(|metadata| metadata.modified()) else {
            continue;
        };
        let age = now.duration_since(modified).map(|age| age.as_secs()).unwrap_or(0);
        if age > 3_600 {
            let _ = fs::remove_dir_all(&path);
        }
    }
}

fn read_input(inbox: &Path) -> Result<Input, String> {
    let mut parts: Vec<PathBuf> = fs::read_dir(inbox)
        .map_err(|error| format!("cannot read inbox: {error}"))?
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .filter(|path| {
            path.file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.starts_with("part-") && name.ends_with(".json"))
        })
        .collect();
    parts.sort();
    if parts.is_empty() {
        return Err("inbox has no input parts".into());
    }
    let mut text = String::new();
    for part in parts {
        let piece = fs::read_to_string(&part).map_err(|error| format!("cannot read inbox part: {error}"))?;
        text.push_str(&piece);
    }
    let value: Value = serde_json::from_str(&text).map_err(|error| format!("invalid input JSON: {error}"))?;

    let session_id = value
        .get("session_id")
        .and_then(Value::as_str)
        .unwrap_or("unknown-session")
        .to_string();
    let trigger = value
        .get("trigger")
        .and_then(Value::as_str)
        .unwrap_or("unknown")
        .to_string();
    let window = value.get("window").and_then(Value::as_f64);
    let max_chars_override = value.get("max_chars_override").and_then(Value::as_f64);
    let home = value
        .get("home")
        .and_then(Value::as_str)
        .filter(|home| !home.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("/"));
    let messages = value
        .get("messages")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if messages.is_empty() {
        return Err("no transcript messages".into());
    }
    Ok(Input {
        session_id,
        trigger,
        window,
        max_chars_override,
        home,
        messages,
    })
}

fn compact(input: &Input, started: Instant) -> Result<Value, String> {
    let budget = context_budget(input);
    let dir = snapshot_dir(input);

    // Primary source: the session's own transcript (`~/.claude/projects/*/<session_id>.jsonl`),
    // located by session id. Rebuilding from the transcript each time makes the snapshot
    // self-healing: the transcript is the client's source of truth, never a derived chain.
    // The engine's `e.messages` only carries the increment since the previous compaction,
    // so its unseen messages are appended after the transcript-derived history.
    // Fallback: when the transcript is missing, unreadable or yields no visible message,
    // chain the newest stored snapshot as before.
    let mut increment = IncrementStats::default();
    let mut wait_polls: u32 = 0;
    let mut wait_ms: u64 = 0;
    let (sections, source, previous_path, transcript) = match rebuild_from_transcript(input) {
        Ok(Some((mut sections, path, mut hidden))) => {
            let (polls, waited) = wait_for_transcript_catchup(input, &path, &mut sections, &mut hidden);
            wait_polls = polls;
            wait_ms = waited;
            increment = append_input_messages(input, &mut sections, &hidden);
            (sections, "jsonl", None, Some(path))
        }
        _ => {
            let (previous_path, previous) = load_previous_sections(&dir)?;
            let sections = merge_sections(input, previous);
            increment.total = input.messages.len();
            (sections, "snapshot", previous_path, None)
        }
    };

    let full_text = snapshot_text(input, &sections);
    let path = store_snapshot(input, &full_text)?;
    let text = build_replacement(input, &sections, &full_text, &path, budget);
    write_run_record(
        input,
        &sections,
        &full_text,
        &text,
        &path,
        budget,
        started,
        previous_path,
        source,
        transcript.as_deref(),
        increment,
        wait_polls,
        wait_ms,
    )?;
    Ok(json!([{ "role": "user", "text": text, "toolUses": [] }]))
}

// Poll the transcript briefly while the engine increment still has messages the jsonl
// does not contain (write lag). Once they land, the rebuild replaces sections/hidden
// with the transcript-derived ones so no untrusted increment text is needed.
fn wait_for_transcript_catchup(
    input: &Input,
    path: &Path,
    sections: &mut Vec<Section>,
    hidden: &mut HashSet<(String, String)>,
) -> (u32, u64) {
    if pending_increment_count(input, sections, hidden) == 0 {
        return (0, 0);
    }
    let wait_start = Instant::now();
    let mut polls: u32 = 0;
    while wait_start.elapsed().as_millis() < TRANSCRIPT_WAIT_BUDGET_MS as u128 {
        std::thread::sleep(std::time::Duration::from_millis(TRANSCRIPT_WAIT_INTERVAL_MS));
        polls += 1;
        if let Ok((messages, fresh_hidden)) = parse_transcript_messages_with_hidden(path) {
            if !messages.is_empty() {
                *sections = messages
                    .into_iter()
                    .enumerate()
                    .map(|(index, (role, text, time))| Section { index, role, text, time })
                    .collect();
                *hidden = fresh_hidden;
            }
        }
        if pending_increment_count(input, sections, hidden) == 0 {
            break;
        }
    }
    (polls, wait_start.elapsed().as_millis() as u64)
}

// Count increment messages that would still be appended (not hidden, not matched).
fn pending_increment_count(input: &Input, sections: &[Section], hidden: &HashSet<(String, String)>) -> usize {
    use std::collections::HashMap;
    let mut remaining: HashMap<(String, String), usize> = HashMap::new();
    for section in sections.iter() {
        *remaining
            .entry((section.role.clone(), section.text.trim().to_string()))
            .or_default() += 1;
    }
    let mut pending = 0usize;
    for message in &input.messages {
        let Some(section) = message_section(message, 0) else { continue };
        let key = (section.role.clone(), section.text.trim().to_string());
        if hidden.contains(&key) {
            continue;
        }
        if let Some(count) = remaining.get_mut(&key) {
            if *count > 0 {
                *count -= 1;
                continue;
            }
        }
        pending += 1;
    }
    pending
}

// Find the Claude Code transcript for this session. The project directory name is a
// lossy encoding of the cwd (both `/` and `.` become `-`), so instead of reversing it
// we look for `<session_id>.jsonl` in every project directory. The session id is a
// UUID, so a match is unique in practice; if one ever appears twice, the newest wins.
fn find_session_transcript(home: &Path, session_id: &str) -> Option<PathBuf> {
    if session_id.is_empty() || session_id.contains('/') || session_id.contains('\\') {
        return None;
    }
    let projects = home.join(".claude").join("projects");
    let entries = fs::read_dir(&projects).ok()?;
    let mut best: Option<(SystemTime, PathBuf)> = None;
    for entry in entries.flatten() {
        let Ok(file_type) = entry.file_type() else { continue };
        if !file_type.is_dir() {
            continue;
        }
        let candidate = entry.path().join(format!("{session_id}.jsonl"));
        let Ok(meta) = fs::metadata(&candidate) else { continue };
        if !meta.is_file() {
            continue;
        }
        let mtime = meta.modified().unwrap_or(UNIX_EPOCH);
        if best.as_ref().map_or(true, |(current, _)| mtime > *current) {
            best = Some((mtime, candidate));
        }
    }
    best.map(|(_, path)| path)
}

// Rebuild the full deshelled history from the raw transcript. Returns `Ok(None)` when
// there is no transcript or it holds no visible message (caller falls back to the
// snapshot chain); a read/parse problem is also handled by the caller's fallback.
fn rebuild_from_transcript(input: &Input) -> Result<Option<(Vec<Section>, PathBuf, HashSet<(String, String)>)>, String> {
    let Some(path) = find_session_transcript(&input.home, &input.session_id) else {
        return Ok(None);
    };
    let (messages, hidden) =
        parse_transcript_messages_with_hidden(&path).map_err(|error| format!("transcript parse failed: {error}"))?;
    if messages.is_empty() {
        return Ok(None);
    }
    let sections = messages
        .into_iter()
        .enumerate()
        .map(|(index, (role, text, time))| Section { index, role, text, time })
        .collect();
    Ok(Some((sections, path, hidden)))
}

// Append messages from `e.messages` that the transcript does not already contain.
// `e.messages` carries only what the engine added since the previous compaction;
// usually that is already on disk in the transcript, so matching sections are skipped.
// The transcript is the allowlist source: any text that appears in a transcript
// record but was deliberately filtered out (non-human origin, meta, sidechain,
// wrappers) is dropped as well, so hidden records cannot re-enter through the
// engine's increment — no matter which injection type they are.
fn append_input_messages(
    input: &Input,
    sections: &mut Vec<Section>,
    hidden: &HashSet<(String, String)>,
) -> IncrementStats {
    use std::collections::HashMap;
    let mut stats = IncrementStats { total: input.messages.len(), ..Default::default() };
    let mut remaining: HashMap<(String, String), usize> = HashMap::new();
    for section in sections.iter() {
        *remaining
            .entry((section.role.clone(), section.text.trim().to_string()))
            .or_default() += 1;
    }
    let mut next = sections.iter().map(|section| section.index).max().map_or(0, |max| max + 1);
    for message in &input.messages {
        let Some(section) = message_section(message, next) else {
            stats.filtered += 1;
            continue;
        };
        let key = (section.role.clone(), section.text.trim().to_string());
        if hidden.contains(&key) {
            stats.hidden_dropped += 1;
            continue;
        }
        if let Some(count) = remaining.get_mut(&key) {
            if *count > 0 {
                *count -= 1;
                stats.matched += 1;
                continue;
            }
        }
        next += 1;
        sections.push(section);
        stats.appended += 1;
    }
    stats
}

fn is_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::String(text) => !text.is_empty(),
        Value::Number(number) => number.as_f64() != Some(0.0),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
    }
}

// --- Active branch (rewind) filtering ---------------------------------------
//
// Claude Code appends a new branch when the user rewinds or edits an earlier
// turn; the abandoned branch stays in the jsonl. The current branch is found
// from the latest `last-prompt.leafUuid` by walking `parentUuid` back to the
// root. A compaction boundary starts a new chain (`parentUuid` null) whose
// `logicalParentUuid` names the previous leaf; when that link is missing we
// bridge to the newest uuid-bearing record before the boundary. If the chain
// cannot be trusted at all we return `None` and keep every message (the old
// behaviour).

struct TranscriptNode {
    parent: Option<String>,
    logical_parent: Option<String>,
    order: usize,
    is_boundary: bool,
}

struct TranscriptIndex {
    nodes: HashMap<String, TranscriptNode>,
    leaf: Option<String>,
}

fn build_transcript_index(path: &Path) -> Result<TranscriptIndex, String> {
    use std::io::BufRead;
    let file = fs::File::open(path).map_err(|error| format!("cannot open transcript: {error}"))?;
    let mut reader = std::io::BufReader::new(file);
    let mut line = String::new();
    let mut nodes: HashMap<String, TranscriptNode> = HashMap::new();
    let mut leaf_candidates: Vec<String> = Vec::new();
    let mut order = 0usize;
    let mut bad_tail = false;
    loop {
        line.clear();
        let read = reader
            .read_line(&mut line)
            .map_err(|error| format!("cannot read transcript: {error}"))?;
        if read == 0 {
            break;
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        order += 1;
        if bad_tail {
            return Err("malformed_line".into());
        }
        if !trimmed.contains("\"uuid\":") && !trimmed.contains("\"leafUuid\":") {
            continue;
        }
        let record: Value = match serde_json::from_str(trimmed) {
            Ok(value) => value,
            Err(_) => {
                bad_tail = true;
                continue;
            }
        };
        let kind = record.get("type").and_then(Value::as_str).unwrap_or("");
        if kind == "last-prompt" {
            if let Some(candidate) = record.get("leafUuid").and_then(Value::as_str) {
                leaf_candidates.push(candidate.to_string());
            }
            continue;
        }
        let Some(uuid) = record.get("uuid").and_then(Value::as_str).filter(|u| !u.is_empty()) else {
            continue;
        };
        let parent = record
            .get("parentUuid")
            .and_then(Value::as_str)
            .filter(|p| !p.is_empty())
            .map(str::to_string);
        let logical_parent = record
            .get("logicalParentUuid")
            .and_then(Value::as_str)
            .filter(|p| !p.is_empty())
            .map(str::to_string);
        let is_boundary = kind == "system"
            && record.get("subtype").and_then(Value::as_str) == Some("compact_boundary");
        nodes.insert(
            uuid.to_string(),
            TranscriptNode { parent, logical_parent, order, is_boundary },
        );
    }
    let leaf = leaf_candidates
        .into_iter()
        .rev()
        .find(|candidate| nodes.contains_key(candidate));
    Ok(TranscriptIndex { nodes, leaf })
}

fn active_chain_ids(index: &TranscriptIndex) -> Option<HashSet<String>> {
    let leaf = index.leaf.as_ref()?;
    if !index.nodes.contains_key(leaf) {
        return None;
    }
    let mut children: HashMap<Option<&str>, Vec<&str>> = HashMap::new();
    for (uuid, node) in &index.nodes {
        children.entry(node.parent.as_deref()).or_default().push(uuid.as_str());
    }
    // A last-prompt may precede the turn's final records; take the last appended descendant.
    let mut best = leaf.as_str();
    let mut stack = vec![leaf.as_str()];
    let mut seen: HashSet<&str> = HashSet::from([leaf.as_str()]);
    while let Some(current) = stack.pop() {
        if let Some(kids) = children.get(&Some(current)) {
            for kid in kids {
                if !seen.insert(kid) {
                    continue;
                }
                stack.push(kid);
                let kid_order = index.nodes.get(*kid).map(|node| node.order).unwrap_or(0);
                let best_order = index.nodes.get(best).map(|node| node.order).unwrap_or(0);
                if kid_order > best_order {
                    best = kid;
                }
            }
        }
    }
    let mut active: HashSet<String> = HashSet::new();
    let mut current = Some(best.to_string());
    while let Some(id) = current.take() {
        if active.contains(&id) {
            break;
        }
        let Some(node) = index.nodes.get(&id) else {
            return None;
        };
        active.insert(id.clone());
        let parent = node.parent.clone().or_else(|| node.logical_parent.clone());
        match parent {
            Some(parent) if index.nodes.contains_key(&parent) => current = Some(parent),
            Some(_) if node.is_boundary => {
                let boundary_order = node.order;
                let target = index
                    .nodes
                    .iter()
                    .filter(|(uuid, node)| node.order < boundary_order && !active.contains(*uuid))
                    .max_by_key(|(_, node)| node.order)
                    .map(|(uuid, _)| uuid.clone());
                match target {
                    Some(target) => current = Some(target),
                    None => return None,
                }
            }
            Some(_) => return None,
            None => break,
        }
    }
    if active.is_empty() {
        return None;
    }
    Some(active)
}

// Parallel tool calls form sibling branches off the active chain. Keep every
// record whose nearest human/queued turn is on the active chain, so only
// abandoned human turns are dropped.
fn expand_active_by_human_root(
    index: &TranscriptIndex,
    active: &mut HashSet<String>,
    human_roots: &HashSet<String>,
) {
    let mut root_cache: HashMap<String, Option<String>> = HashMap::new();
    let uuids: Vec<String> = index.nodes.keys().cloned().collect();
    for uuid in uuids {
        if active.contains(&uuid) {
            continue;
        }
        let mut path: Vec<String> = Vec::new();
        let mut current = Some(uuid.clone());
        let mut root: Option<String> = None;
        while let Some(id) = current.take() {
            if let Some(cached) = root_cache.get(&id) {
                root = cached.clone();
                break;
            }
            let Some(node) = index.nodes.get(&id) else { break };
            path.push(id.clone());
            if human_roots.contains(&id) {
                root = Some(id);
                break;
            }
            current = node.parent.clone();
        }
        for item in path {
            root_cache.insert(item, root.clone());
        }
        if let Some(root_id) = root {
            if active.contains(&root_id) {
                active.insert(uuid);
            }
        }
    }
}

// Parse the Claude Code transcript into deshelled (role, text) messages, mirroring the
// reader app's rules: skip sidechain and meta records, keep human user text and
// assistant text blocks (tool calls / results / thinking dropped), include queued
// prompts, drop command wrappers and our own compaction injections. Messages on an
// abandoned rewind branch are dropped when the active chain can be determined. A
// malformed final line is treated as an unwritten tail and ignored; a malformed
// earlier line fails.
fn parse_transcript_messages(path: &Path) -> Result<Vec<(String, String, Option<String>)>, String> {
    parse_transcript_messages_with_hidden(path).map(|(messages, _hidden)| messages)
}

// Visible messages plus the cleaned texts of transcript records that were deliberately
// filtered out (non-human origin, meta, wrappers, our own injections). The hidden set
// is the allowlist key for `append_input_messages`: text that the transcript already
// knows about but chose not to show must never re-enter through `e.messages`.
fn parse_transcript_messages_with_hidden(
    path: &Path,
) -> Result<(Vec<(String, String, Option<String>)>, HashSet<(String, String)>), String> {
    use std::io::BufRead;
    let index = build_transcript_index(path)?;
    let mut active = active_chain_ids(&index);
    let file = fs::File::open(path).map_err(|error| format!("cannot open transcript: {error}"))?;
    let mut reader = std::io::BufReader::new(file);
    let mut line = String::new();
    let mut collected: Vec<(Option<String>, String, String, Option<String>)> = Vec::new();
    let mut human_roots: HashSet<String> = HashSet::new();
    let mut queued: HashMap<String, usize> = HashMap::new();
    let mut hidden: HashSet<(String, String)> = HashSet::new();
    let mut bad_tail = false;
    loop {
        line.clear();
        let read = reader
            .read_line(&mut line)
            .map_err(|error| format!("cannot read transcript: {error}"))?;
        if read == 0 {
            break;
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if bad_tail {
            return Err("malformed_line".into());
        }
        // Cheap prefilter: only lines that can carry a user or assistant message get
        // parsed. Every user record is parsed so filtered ones can feed the hidden set.
        let candidate = trimmed.contains("\"type\":\"assistant\"")
            || trimmed.contains("\"type\":\"user\"")
            || (trimmed.contains("\"type\":\"attachment\"") && trimmed.contains("\"queued_command\""));
        if !candidate {
            continue;
        }
        let record: Value = match serde_json::from_str(trimmed) {
            Ok(value) => value,
            Err(_) => {
                bad_tail = true;
                continue;
            }
        };
        if record.get("isSidechain").is_some_and(is_truthy) {
            continue;
        }
        let uuid = record.get("uuid").and_then(Value::as_str).filter(|u| !u.is_empty()).map(str::to_string);
        let time = record
            .get("timestamp")
            .and_then(Value::as_str)
            .filter(|stamp| !stamp.is_empty())
            .map(str::to_string);
        match record.get("type").and_then(Value::as_str).unwrap_or("") {
            "assistant" => {
                let Some(blocks) = record
                    .get("message")
                    .and_then(|message| message.get("content"))
                    .and_then(Value::as_array)
                else {
                    continue;
                };
                for block in blocks {
                    if block.get("type").and_then(Value::as_str) != Some("text") {
                        continue;
                    }
                    if let Some(text) = block.get("text").and_then(Value::as_str) {
                        if let Some(cleaned) = clean_text(text, false) {
                            collected.push((uuid.clone(), "assistant".to_string(), cleaned, time.clone()));
                        }
                    }
                }
            }
            "user" => {
                let Some(content) = record.get("message").and_then(|message| message.get("content")) else {
                    continue;
                };
                let text = match content {
                    Value::String(text) => Some(text.clone()),
                    Value::Array(blocks) => {
                        let parts: Vec<&str> = blocks
                            .iter()
                            .filter(|block| block.get("type").and_then(Value::as_str) == Some("text"))
                            .filter_map(|block| block.get("text").and_then(Value::as_str))
                            .filter(|text| !text.trim().is_empty())
                            .collect();
                        if parts.is_empty() {
                            None
                        } else {
                            Some(parts.join("\n"))
                        }
                    }
                    _ => None,
                };
                let Some(text) = text else { continue };
                let Some(cleaned) = clean_text(&text, true) else { continue };
                if !is_human_user(&record) {
                    hidden.insert(("user".to_string(), cleaned.trim().to_string()));
                    continue;
                }
                if let Some(id) = &uuid {
                    human_roots.insert(id.clone());
                }
                let key = text.trim().to_string();
                if let Some(count) = queued.get_mut(&key) {
                    *count -= 1;
                    if *count == 0 {
                        queued.remove(&key);
                    }
                    continue;
                }
                collected.push((uuid, "user".to_string(), cleaned, time));
            }
            "attachment" => {
                let Some(attachment) = record.get("attachment") else { continue };
                if attachment.get("type").and_then(Value::as_str) != Some("queued_command") {
                    continue;
                }
                if attachment.get("commandMode").and_then(Value::as_str) != Some("prompt") {
                    continue;
                }
                let Some(prompt) = attachment.get("prompt").and_then(Value::as_str) else { continue };
                if let Some(cleaned) = clean_text(prompt, true) {
                    if let Some(id) = &uuid {
                        human_roots.insert(id.clone());
                    }
                    let key = prompt.trim().to_string();
                    *queued.entry(key).or_default() += 1;
                    collected.push((uuid, "user".to_string(), cleaned, time));
                }
            }
            _ => {}
        }
    }
    if let Some(active_set) = active.as_mut() {
        expand_active_by_human_root(&index, active_set, &human_roots);
    }
    let messages = collected
        .into_iter()
        .filter(|(uuid, _, _, _)| match (&active, uuid) {
            (Some(active_set), Some(id)) => active_set.contains(id),
            _ => true,
        })
        .map(|(_, role, text, time)| (role, text, time))
        .collect();
    Ok((messages, hidden))
}

// A `user` record is a real human prompt when CC marks it `origin.kind == "human"`.
// Headless / SDK sessions omit `origin` entirely and mark the prompt only through
// `promptSource` ("typed" interactive, "sdk" headless); tool results, hook injections
// and task notifications carry no such prompt source.
fn is_human_user(record: &Value) -> bool {
    if record.get("isMeta").is_some_and(is_truthy) {
        return false;
    }
    let origin_kind = record
        .get("origin")
        .and_then(|origin| origin.get("kind"))
        .and_then(Value::as_str);
    match origin_kind {
        Some("human") => true,
        Some(_) => false,
        None => matches!(
            record.get("promptSource").and_then(Value::as_str),
            Some("typed") | Some("sdk")
        ),
    }
}

// Command wrappers Claude Code puts around slash-command bookkeeping and the markers
// our own compaction injections start with. Reader app parity: a message whose trimmed
// text starts with one of these is dropped whole.
const CONTROL_PREFIXES: [&str; 6] = [
    "<command-name>",
    "<command-message>",
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<bash-input>",
    "<task-notification>",
];
const SNAPSHOT_PREFIXES: [&str; 3] = [
    "[SESSION SNAPSHOT",
    "[开头已压缩]",
    "[CURRENT SESSION SNAPSHOT",
];

// The reader app's text cleaning, ported: strip a few known XML blocks (system reminders,
// image wrappers, ...), abbreviate inline base64 payloads, then drop empty/control text.
fn clean_text(raw: &str, user: bool) -> Option<String> {
    if user {
        let head = raw.trim_start();
        if head.starts_with("<codex_internal_context")
            || head.starts_with("The following is the Codex agent history")
        {
            return None;
        }
    }
    let mut text = strip_xml_blocks(raw);
    text = replace_data_uris(&text);
    if text.len() >= 1000 {
        text = replace_long_base64(&text);
    }
    let visible = text.trim();
    if visible.is_empty() {
        return None;
    }
    if CONTROL_PREFIXES.iter().any(|prefix| visible.starts_with(prefix)) {
        return None;
    }
    if SNAPSHOT_PREFIXES.iter().any(|prefix| visible.starts_with(prefix)) {
        return None;
    }
    Some(text)
}

const XML_BLOCK_TAGS: [&str; 6] = [
    "image",
    "appshot",
    "in-app-browser-context",
    "environment_context",
    "turn_aborted",
    "system-reminder",
];

fn tag_boundary(ch: Option<char>) -> bool {
    match ch {
        None => true,
        Some(c) => !(c.is_alphanumeric() || c == '_'),
    }
}

fn strip_xml_blocks(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while !rest.is_empty() {
        if rest.starts_with('<') {
            if let Some((consumed, skip)) = match_xml_tag(rest) {
                if skip {
                    rest = &rest[consumed..];
                    continue;
                }
            }
        }
        let ch = rest.chars().next().unwrap();
        out.push(ch);
        rest = &rest[ch.len_utf8()..];
    }
    out
}

// Returns (bytes consumed, whether the matched tag/block should be removed).
fn match_xml_tag(rest: &str) -> Option<(usize, bool)> {
    let body = &rest[1..];
    let closing_image = body.strip_prefix("/image");
    if let Some(after) = closing_image {
        if tag_boundary(after.chars().next()) {
            let end = rest.find('>')?;
            return Some((end + 1, true));
        }
    }
    for tag in XML_BLOCK_TAGS {
        let Some(after) = body.strip_prefix(tag) else { continue };
        if !tag_boundary(after.chars().next()) {
            continue;
        }
        let open_end = rest.find('>')?;
        let self_closing = rest[..open_end].trim_end().ends_with('/');
        if self_closing {
            return Some((open_end + 1, true));
        }
        let closing = format!("</{tag}>");
        if let Some(close_at) = rest[open_end + 1..].find(&closing) {
            return Some((open_end + 1 + close_at + closing.len(), true));
        }
        // image also has a bare opening-tag alternative in the reader's pattern.
        if tag == "image" {
            return Some((open_end + 1, true));
        }
        return None;
    }
    None
}

fn replace_data_uris(input: &str) -> String {
    let lower = input.to_ascii_lowercase();
    if !lower.contains("data:") {
        return input.to_string();
    }
    let mut out = String::with_capacity(input.len());
    let mut index = 0;
    while index < input.len() {
        if lower[index..].starts_with("data:") {
            if let Some((consumed, replacement)) = parse_data_uri(input, index) {
                out.push_str(&replacement);
                index += consumed;
                continue;
            }
        }
        let ch = input[index..].chars().next().unwrap();
        out.push(ch);
        index += ch.len_utf8();
    }
    out
}

fn parse_data_uri(original: &str, start: usize) -> Option<(usize, String)> {
    let bytes = original.as_bytes();
    let mut cursor = start + "data:".len();
    let mime_start = cursor;
    let mut seen_slash = false;
    while cursor < bytes.len() {
        let byte = bytes[cursor];
        if byte == b';' {
            break;
        }
        if byte == b'/' {
            if seen_slash {
                return None;
            }
            seen_slash = true;
        } else if !(byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'+' | b'-')) {
            return None;
        }
        cursor += 1;
    }
    if !seen_slash || cursor == mime_start {
        return None;
    }
    let mime = &original[mime_start..cursor];
    if !original[cursor..].to_ascii_lowercase().starts_with(";base64,") {
        return None;
    }
    cursor += ";base64,".len();
    let payload_start = cursor;
    while cursor < bytes.len() {
        let byte = bytes[cursor];
        if byte.is_ascii_alphanumeric() || matches!(byte, b'+' | b'/' | b'=') {
            cursor += 1;
        } else {
            break;
        }
    }
    if cursor - payload_start < 16 {
        return None;
    }
    Some((cursor - start, format!("[{mime} base64 已省略]")))
}

fn replace_long_base64(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = String::with_capacity(input.len());
    let mut index = 0;
    while index < input.len() {
        let byte = bytes[index];
        if byte.is_ascii_alphanumeric() || byte == b'+' || byte == b'/' {
            let run_start = index;
            while index < input.len() {
                let b = bytes[index];
                if b.is_ascii_alphanumeric() || b == b'+' || b == b'/' {
                    index += 1;
                } else {
                    break;
                }
            }
            let mut end = index;
            let mut padding = 0;
            while end < input.len() && bytes[end] == b'=' && padding < 2 {
                end += 1;
                padding += 1;
            }
            if index - run_start >= 1000 {
                out.push_str("[base64 已省略]");
                index = end;
                continue;
            }
            out.push_str(&input[run_start..end]);
            index = end;
            continue;
        }
        let ch = input[index..].chars().next().unwrap();
        out.push(ch);
        index += ch.len_utf8();
    }
    out
}

fn snapshot_dir(input: &Input) -> PathBuf {
    input
        .home
        .join(".claude/session-snapshots")
        .join(sanitize(&input.session_id))
}

// One kept message: deshelled user/assistant text with a stable index and,
// when the transcript recorded one, its ISO timestamp.
struct Section {
    index: usize,
    role: String,
    text: String,
    time: Option<String>,
}

impl Section {
    fn render(&self) -> String {
        match &self.time {
            Some(time) if !time.is_empty() => {
                format!("## [{}] {} · {}\n{}", self.index, self.role, time, self.text)
            }
            _ => format!("## [{}] {}\n{}", self.index, self.role, self.text),
        }
    }
}

// Load the newest stored snapshot for this session. A read failure fails
// closed: skipping the compaction beats silently dropping the history.
fn load_previous_sections(dir: &Path) -> Result<(Option<PathBuf>, Vec<Section>), String> {
    let mut snapshots: Vec<PathBuf> = match fs::read_dir(dir) {
        Ok(entries) => entries
            .filter_map(|entry| entry.ok())
            .map(|entry| entry.path())
            .filter(|path| {
                path.file_name()
                    .and_then(|name| name.to_str())
                    .is_some_and(|name| name.starts_with("snapshot-") && name.ends_with(".md"))
            })
            .collect(),
        Err(_) => return Ok((None, Vec::new())), // no directory: first compaction
    };
    snapshots.sort();
    let Some(latest) = snapshots.pop() else {
        return Ok((None, Vec::new()));
    };
    let text = fs::read_to_string(&latest)
        .map_err(|error| format!("cannot read previous snapshot {}: {error}", latest.display()))?;
    Ok((Some(latest), parse_snapshot_sections(&text)))
}

// Parse a stored snapshot back into sections. Accepts the current deshelled
// format and the 2026-12-12..29 format that embedded tool calls/results;
// `### tool_use` / `### tool_result` sub-sections are stripped so history from
// an old-format snapshot is deshelled on the way in.
// Also filters out command包装 lines that may appear in CC快照 metadata.
fn parse_snapshot_sections(text: &str) -> Vec<Section> {
    let mut sections = Vec::new();
    let mut current: Option<Section> = None;
    let mut skipping_tools = false;
    let command_wrappers = ["<command-name>", "<command-message>", "<local-command-caveat>", "<local-command-stdout>", "<bash-input>"];
    for line in text.lines() {
        if line.starts_with("## [") {
            if let Some(section) = current.take() {
                sections.push(section);
            }
            skipping_tools = false;
            current = line
                .strip_prefix("## [")
                .and_then(|rest| rest.split_once(']'))
                .and_then(|(number, role)| {
                    let role = role.trim();
                    let (role, time) = match role.split_once(" · ") {
                        Some((role, time)) if !time.trim().is_empty() => {
                            (role.trim(), Some(time.trim().to_string()))
                        }
                        _ => (role, None),
                    };
                    number.trim().parse::<usize>().ok().map(|index| Section {
                        index,
                        role: role.to_string(),
                        text: String::new(),
                        time,
                    })
                });
            continue;
        }
        if line.starts_with("### tool_use") || line.starts_with("### tool_result") {
            skipping_tools = true;
            continue;
        }
        // Skip command包装 lines that appear in CC快照 metadata
        if command_wrappers.iter().any(|w| line.trim_start().starts_with(w)) {
            continue;
        }
        // Any other line — including a markdown `###` heading inside message
        // text — is body content; only a new `## [` section ends tool skipping.
        if skipping_tools {
            continue;
        }
        if let Some(section) = current.as_mut() {
            if !section.text.is_empty() {
                section.text.push('\n');
            }
            section.text.push_str(line);
        }
    }
    if let Some(section) = current.take() {
        sections.push(section);
    }
    sections
        .into_iter()
        .filter(|section| {
            let text = section.text.trim();
            // A whole section that begins with a control wrapper or our own
            // compaction marker is an injection artifact (old snapshots may
            // still carry one); drop the section, not just its first line.
            !text.is_empty()
                && !CONTROL_PREFIXES.iter().any(|prefix| text.starts_with(prefix))
                && !SNAPSHOT_PREFIXES.iter().any(|prefix| text.starts_with(prefix))
        })
        .collect()
}

// Previous snapshot sections keep their indices; new messages continue after
// the highest one. The previous snapshot is always the full history, so taking
// only the newest file cannot duplicate sections.
fn merge_sections(input: &Input, previous: Vec<Section>) -> Vec<Section> {
    let mut sections = previous;
    let mut next = sections.iter().map(|section| section.index).max().map_or(0, |max| max + 1);
    for message in &input.messages {
        if let Some(section) = message_section(message, next) {
            next += 1;
            sections.push(section);
        }
    }
    sections
}

// The budget is fixed: without an override it is always
// DEFAULT_MAX_CONTEXT_CHARS (50,000), regardless of the context window. The
// env override can only lower it, clamped to [MIN_OVERRIDE_CHARS, 50,000].
fn context_budget(input: &Input) -> usize {
    if let Some(raw) = input.max_chars_override {
        if raw.is_finite() && raw > MIN_OVERRIDE_CHARS as f64 {
            let capped = raw.floor().min(MAX_CONTEXT_CHARS as f64).max(MIN_OVERRIDE_CHARS as f64);
            return capped as usize;
        }
    }
    DEFAULT_MAX_CONTEXT_CHARS
}

fn snapshot_text(input: &Input, sections: &[Section]) -> String {
    let stamp = now_stamp();
    let mut logical: Vec<String> = snapshot_header(input, sections, &stamp);
    logical.push(String::new());
    for section in sections {
        logical.push(section.render());
        logical.push(String::new());
    }
    logical.join("\n")
}

fn snapshot_header(input: &Input, sections: &[Section], stamp: &str) -> Vec<String> {
    let total_chars: usize = sections.iter().map(|section| utf16_len(&section.text)).sum();
    vec![
        "# Session snapshot (compaction replacement)".to_string(),
        String::new(),
        format!("- Session: {}", input.session_id),
        format!("- Trigger: {}", input.trigger),
        format!("- Created: {stamp}"),
        format!("- Messages: {}", sections.len()),
        format!("- New messages in this compaction: {}", input.messages.len()),
        format!("- Text characters: {total_chars}"),
        String::new(),
        "This file contains every user and assistant text message in the session.".to_string(),
        "Tool calls and tool results are omitted (deshelled snapshot).".to_string(),
        "It replaces the compaction summary; no summary was generated.".to_string(),
    ]
}

fn message_section(message: &Value, index: usize) -> Option<Section> {
    // Deshelled snapshot: keep only user/assistant text. Tool calls and tool
    // results are dropped entirely; a message with no text contributes nothing.
    let role = message.get("role").and_then(Value::as_str).unwrap_or("unknown");
    if role != "user" && role != "assistant" {
        return None;
    }
    // When the engine attaches record metadata, apply the same source allowlist
    // as the transcript parser: only human turns survive. Non-human origins
    // (task notifications, hooks, other injections), meta and sidechain
    // entries are dropped here too.
    if message.get("isMeta").is_some_and(is_truthy) || message.get("isSidechain").is_some_and(is_truthy) {
        return None;
    }
    if let Some(kind) = message
        .get("origin")
        .and_then(|origin| origin.get("kind"))
        .and_then(Value::as_str)
    {
        if kind != "human" {
            return None;
        }
    }

    // Try to get text from either "text" field (CC direct) or "content" array
    let text = if let Some(text_field) = message.get("text").and_then(Value::as_str) {
        text_field.to_string()
    } else if let Some(content_array) = message.get("content").and_then(Value::as_array) {
        let texts: Vec<String> = content_array
            .iter()
            .filter_map(|block| {
                if block.get("type").and_then(Value::as_str).is_none_or(|kind| kind == "text") {
                    block.get("text").and_then(Value::as_str).map(str::to_string)
                } else {
                    None
                }
            })
            .collect();
        if texts.is_empty() {
            return None;
        }
        texts.join("\n")
    } else {
        return None;
    };

    // Reader-app cleaning plus our own compaction marker drop. Command wrappers
    // are dropped by prefix, matching the reader's control-message rule.
    let cleaned = clean_text(&text, role == "user")?;
    Some(Section {
        index,
        role: role.to_string(),
        text: cleaned,
        time: message
            .get("timestamp")
            .and_then(Value::as_str)
            .filter(|stamp| !stamp.is_empty())
            .map(str::to_string),
    })
}

fn build_replacement(input: &Input, merged: &[Section], full_text: &str, path: &Path, budget: usize) -> String {
    // Full inline branch: every message is already below, so no snapshot path is
    // printed and the header says so explicitly; the model has nothing to fetch.
    let header = vec![
        "[SESSION SNAPSHOT — compaction replacement]".to_string(),
        "No summary was generated. This message replaces the conversation for the next context window."
            .to_string(),
        format!("Session: {}", input.session_id),
        format!("Trigger: {}", input.trigger),
        format!("Messages: {}", merged.len()),
        "All messages are included inline below; no snapshot file needs to be read.".to_string(),
    ];
    let head = header.join("\n");
    if utf16_len(full_text) + utf16_len(&head) + 2 <= budget {
        return format!("{head}\n\n{full_text}");
    }

    // Over budget: drop older messages from the front, keep the newest tail,
    // and mark the truncated start. The full file still holds every message.
    let sections: Vec<String> = merged.iter().map(Section::render).collect();
    let tail_budget = budget.saturating_sub(HEADER_RESERVE);
    let mut blocks: Vec<String> = Vec::new();
    let mut used = 0usize;
    let mut truncated_last = false;
    for section in sections.iter().rev() {
        let cost = utf16_len(section) + if blocks.is_empty() { 0 } else { 1 };
        if used + cost > tail_budget {
            if blocks.is_empty() && tail_budget > 0 {
                blocks.push(tail_chars(section, tail_budget));
                truncated_last = true;
            }
            break;
        }
        blocks.push(section.clone());
        used += cost;
    }
    blocks.reverse();

    let mut omitted = sections.len().saturating_sub(blocks.len());
    let mut text = render_tail(input, path, &blocks, omitted, truncated_last);
    while utf16_len(&text) > budget && blocks.len() > 1 {
        blocks.remove(0);
        omitted = sections.len().saturating_sub(blocks.len());
        text = render_tail(input, path, &blocks, omitted, truncated_last);
    }
    if utf16_len(&text) > budget && !blocks.is_empty() {
        let header_only = render_tail(input, path, &[], omitted, truncated_last);
        let keep = budget.saturating_sub(utf16_len(&header_only));
        blocks[0] = tail_chars(&blocks[0], keep);
        truncated_last = true;
        text = render_tail(input, path, &blocks, omitted, truncated_last);
    }
    text
}

fn render_tail(
    input: &Input,
    path: &Path,
    blocks: &[String],
    omitted: usize,
    truncated_last: bool,
) -> String {
    let mut lines = vec![
        "[开头已压缩]".to_string(),
        format!(
            "快照超过内联预算，已省略较早的 {omitted} 条消息；以下保留最近 {} 条。",
            blocks.len()
        ),
        "This replaces the compaction summary; no summary was generated.".to_string(),
    ];
    if truncated_last {
        lines.push("最后一条消息也按尾部截断。".to_string());
    }
    lines.push(format!("Session: {}", input.session_id));
    lines.push(format!("Trigger: {}", input.trigger));
    lines.push(format!("Messages: {}", omitted + blocks.len()));
    lines.push(format!("Full snapshot: {}", path.display()));
    format!("{}\n\n{}", lines.join("\n"), blocks.join("\n\n"))
}

fn store_snapshot(input: &Input, full_text: &str) -> Result<PathBuf, String> {
    let stamp = now_stamp();
    let dir = snapshot_dir(input);
    fs::create_dir_all(&dir).map_err(|error| format!("snapshot dir failed: {error}"))?;
    let _ = set_mode(&dir, 0o700);
    let path = dir.join(format!(
        "snapshot-{stamp}-{}.md",
        sanitize(&input.trigger)
    ));
    fs::write(&path, format!("{full_text}\n")).map_err(|error| format!("snapshot write failed: {error}"))?;
    let _ = set_mode(&path, 0o600);
    Ok(path)
}

fn write_run_record(
    input: &Input,
    sections: &[Section],
    full_text: &str,
    replacement: &str,
    path: &Path,
    budget: usize,
    started: Instant,
    previous_path: Option<PathBuf>,
    source: &str,
    transcript: Option<&Path>,
    increment: IncrementStats,
    wait_polls: u32,
    wait_ms: u64,
) -> Result<(), String> {
    let dir = snapshot_dir(input);
    fs::create_dir_all(&dir).map_err(|error| format!("snapshot dir failed: {error}"))?;
    let record = json!({
        "trigger": input.trigger,
        "messages": input.messages.len(),
        "totalSections": sections.len(),
        "source": source,
        "transcript": transcript.map(|path| path.display().to_string()),
        "previousSnapshot": previous_path.map(|path| path.display().to_string()),
        "snapshotChars": utf16_len(full_text),
        "snapshotLines": full_text.split('\n').count(),
        "budget": budget,
        "paths": [path.display().to_string()],
        "replacementChars": utf16_len(replacement),
        "elapsedMs": started.elapsed().as_millis() as u64,
        "incrementTotal": increment.total,
        "incrementMatched": increment.matched,
        "incrementHiddenDropped": increment.hidden_dropped,
        "incrementFiltered": increment.filtered,
        "incrementAppended": increment.appended,
        "transcriptWaitPolls": wait_polls,
        "transcriptWaitMs": wait_ms,
    });
    let text = serde_json::to_string_pretty(&record).unwrap_or_else(|_| "{}".into());
    let record_path = dir.join("last-compaction.json");
    fs::write(&record_path, format!("{text}\n"))
        .map_err(|error| format!("run record write failed: {error}"))?;
    let _ = set_mode(&record_path, 0o600);
    diag_log_line("cc-compact", &record);
    Ok(())
}

fn now_stamp() -> String {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    let seconds = now.as_secs() as i64;
    let millis = now.subsec_millis();
    let days = seconds.div_euclid(86_400);
    let second_of_day = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    let hour = second_of_day / 3_600;
    let minute = (second_of_day % 3_600) / 60;
    let second = second_of_day % 60;
    format!(
        "{year:04}-{month:02}-{day:02}T{hour:02}-{minute:02}-{second:02}-{millis:03}Z"
    )
}

// Howard Hinnant's days-to-civil conversion, valid for the proleptic
// Gregorian calendar. Avoids a date-library dependency for one timestamp.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let day_of_era = z - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_shift = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_shift + 2) / 5 + 1;
    let month = month_shift + if month_shift < 10 { 3 } else { -9 };
    (
        year + if month <= 2 { 1 } else { 0 },
        month as u32,
        day as u32,
    )
}

fn utf16_len(text: &str) -> usize {
    text.encode_utf16().count()
}

fn tail_chars(text: &str, count: usize) -> String {
    let chars: Vec<char> = text.chars().collect();
    let start = chars.len().saturating_sub(count);
    chars[start..].iter().collect()
}

fn sanitize(value: &str) -> String {
    let cleaned: String = value
        .chars()
        .map(|character| {
            if character.is_ascii_alphanumeric() || matches!(character, '.' | '_' | '-') {
                character
            } else {
                '_'
            }
        })
        .take(120)
        .collect();
    if cleaned.is_empty() {
        "unknown".into()
    } else {
        cleaned
    }
}

#[cfg(unix)]
fn set_mode(path: &Path, mode: u32) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(mode))
}

#[cfg(not(unix))]
fn set_mode(_path: &Path, _mode: u32) -> std::io::Result<()> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn input(messages: Vec<Value>, window: Option<f64>, max_chars: Option<f64>) -> Input {
        Input {
            session_id: "session-1".into(),
            trigger: "manual".into(),
            window,
            max_chars_override: max_chars,
            home: std::env::temp_dir().join(format!("cc-mod-test-{}", std::process::id())),
            messages,
        }
    }

    fn small_messages() -> Vec<Value> {
        vec![
            json!({"role": "user", "text": "Build the snapshot mod. Marker SNAP_TEST_1.", "toolUses": []}),
            json!({"role": "assistant", "text": "Reading the project files.", "toolUses": [
                {"tool_use_id": "tool-1", "tool": "Read", "input": {"file_path": "README.md"}, "text": "README contents"}
            ]}),
            json!({"role": "user", "text": "Continue with the implementation.", "toolUses": []}),
        ]
    }

    fn merged(input: &Input) -> Vec<Section> {
        merge_sections(input, Vec::new())
    }

    #[test]
    fn full_snapshot_fits() {
        let input = input(small_messages(), None, None);
        let text = build_replacement(
            &input,
            &merged(&input),
            "# FULL SNAPSHOT\n\nSNAP_TEST_1",
            Path::new("/tmp/snapshot.md"),
            100_000,
        );
        assert!(text.starts_with("[SESSION SNAPSHOT"));
        assert!(text.contains("No summary was generated"));
        assert!(text.contains("# FULL SNAPSHOT"));
        assert!(text.contains("SNAP_TEST_1"));
        assert!(!text.contains("[开头已压缩]"));
        // Fully inline: no snapshot path, and the header says nothing needs reading.
        assert!(!text.contains("Full snapshot"));
        assert!(!text.contains("/tmp/snapshot.md"));
        assert!(text.contains("included inline"));
    }

    #[test]
    fn sections_render_and_parse_timestamps() {
        let section = Section {
            index: 3,
            role: "user".into(),
            text: "带时间的消息".into(),
            time: Some("2026-12-29T07:11:05.311Z".into()),
        };
        let rendered = section.render();
        assert_eq!(rendered, "## [3] user · 2026-12-29T07:11:05.311Z\n带时间的消息");
        let parsed = parse_snapshot_sections(&format!("# header\n\n{rendered}\n\n## [4] assistant\n无时间\n"));
        assert_eq!(parsed.len(), 2);
        assert_eq!(parsed[0].index, 3);
        assert_eq!(parsed[0].role, "user");
        assert_eq!(parsed[0].time.as_deref(), Some("2026-12-29T07:11:05.311Z"));
        assert_eq!(parsed[0].text.trim(), "带时间的消息");
        assert_eq!(parsed[1].time, None);
        assert_eq!(parsed[1].text.trim(), "无时间");
    }

    #[test]
    fn transcript_timestamps_and_headless_prompts_keep_order() {
        let home = temp_home("headless");
        let sid = "88888888-9999-aaaa-bbbb-cccccccccccc";
        let path = write_jsonl(
            &home,
            sid,
            &[
                r#"{"uuid":"u1","type":"user","turnOrigin":"sdk","promptSource":"sdk","timestamp":"2026-12-29T07:11:00.100Z","message":{"content":"记住代号"}}"#,
                r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","timestamp":"2026-12-29T07:11:01.200Z","message":{"content":[{"type":"text","text":"收到"}]}}"#,
                r#"{"uuid":"u2","parentUuid":"a1","type":"user","turnOrigin":"sdk","promptSource":"sdk","timestamp":"2026-12-29T07:11:02.300Z","message":{"content":"代号是什么"}}"#,
                r#"{"uuid":"a2","parentUuid":"u2","type":"assistant","timestamp":"2026-12-29T07:11:03.400Z","message":{"content":[{"type":"text","text":"ALPHA-7"}]}}"#,
                r#"{"type":"last-prompt","leafUuid":"a2","lastPrompt":"x"}"#,
            ],
        );
        let parsed = parse_transcript_messages(&path).unwrap();
        let roles: Vec<&str> = parsed.iter().map(|(r, _, _)| r.as_str()).collect();
        assert_eq!(roles, vec!["user", "assistant", "user", "assistant"]);
        assert_eq!(texts(&parsed), vec!["记住代号", "收到", "代号是什么", "ALPHA-7"]);
        assert_eq!(parsed[0].2.as_deref(), Some("2026-12-29T07:11:00.100Z"));
        assert_eq!(parsed[3].2.as_deref(), Some("2026-12-29T07:11:03.400Z"));
    }

    #[test]
    fn over_budget_front_truncates() {
        let mut messages = small_messages();
        messages.push(json!({"role": "user", "text": "最近的内容".repeat(1_000), "toolUses": []}));
        let input = input(messages, None, None);
        let merged = merged(&input);
        let full = snapshot_text(&input, &merged);
        let text = build_replacement(&input, &merged, &full, Path::new("/tmp/snapshot.md"), 4_000);
        assert!(text.starts_with("[开头已压缩]"));
        assert!(text.contains("最近的内容"));
        assert!(text.contains("Full snapshot"));
        assert!(!text.contains("## Original task"));
        assert!(utf16_len(&text) <= 4_000);
    }

    #[test]
    fn budget_is_fixed_and_ignores_window() {
        // Override can lower the budget, but never raise it above 50k.
        assert_eq!(context_budget(&input(vec![], None, Some(80_000.0))), 50_000);
        assert_eq!(context_budget(&input(vec![], None, Some(50_000.0))), 50_000);
        assert_eq!(context_budget(&input(vec![], None, Some(3_000.0))), 3_000);
        assert_eq!(context_budget(&input(vec![], None, Some(1_000.0))), 50_000);
        // No override: always 50k, whatever the context window is.
        assert_eq!(context_budget(&input(vec![], Some(1_000_000.0), None)), 50_000);
        assert_eq!(context_budget(&input(vec![], Some(50_000.0), None)), 50_000);
        assert_eq!(context_budget(&input(vec![], Some(100_000.0), None)), 50_000);
        assert_eq!(context_budget(&input(vec![], Some(200_000.0), None)), 50_000);
        assert_eq!(context_budget(&input(vec![], None, None)), 50_000);
    }

    #[test]
    fn budget_stays_fixed_for_large_windows() {
        for window in [1_000_000.0, 50_000.0, 0.0, -1.0, f64::NAN] {
            assert_eq!(context_budget(&input(vec![], Some(window), None)), 50_000);
        }
    }

    #[test]
    fn tool_calls_and_results_are_dropped() {
        let section = message_section(&small_messages()[1], 1).expect("text section");
        let text = section.render();
        assert!(text.contains("## [1] assistant"));
        assert!(text.contains("Reading the project files."));
        assert!(!text.contains("tool_use"));
        assert!(!text.contains("README contents"));
        assert!(!text.contains("file_path"));
    }

    #[test]
    fn tool_only_messages_are_skipped() {
        let mut messages = small_messages();
        messages.push(json!({"role": "assistant", "text": "", "toolUses": [
            {"tool_use_id": "tool-9", "tool": "Bash", "input": {"command": "ls"}, "text": "file-a"}
        ]}));
        messages.push(json!({"role": "user", "toolResults": [
            {"tool_use_id": "tool-9", "text": "file-a"}
        ]}));
        let input = input(messages, None, None);
        let full = snapshot_text(&input, &merged(&input));
        assert!(full.contains("## [2] user"));
        assert!(!full.contains("## [3]"));
        assert!(!full.contains("## [4]"));
        assert!(!full.contains("tool_use"));
        assert!(!full.contains("tool_result"));
        assert!(!full.contains("file-a"));
    }

    #[test]
    fn chinese_and_emoji_do_not_panic_when_truncated() {
        let mut messages = small_messages();
        messages.push(json!({"role": "user", "text": "中文🙂内容".repeat(2_000), "toolUses": []}));
        let input = input(messages, None, Some(2_500.0));
        let merged = merged(&input);
        let full = snapshot_text(&input, &merged);
        let text = build_replacement(&input, &merged, &full, Path::new("/tmp/snapshot-😀.md"), 2_500);
        assert!(!text.is_empty());
        assert!(utf16_len(&text) <= 2_500 || text.starts_with("[开头已压缩]"));
    }

    #[test]
    fn second_compaction_merges_previous_snapshot() {
        let previous = vec![
            Section { index: 0, role: "user".into(), text: "原始任务 PROBE_TASK_1".into(), time: None },
            Section { index: 1, role: "assistant".into(), text: "第一轮回复".into(), time: None },
        ];
        let messages = vec![
            json!({"role": "user", "text": "新的指令", "toolUses": []}),
            json!({"role": "assistant", "text": "新的回复", "toolUses": [
                {"tool_use_id": "t", "tool": "Bash", "input": {"command": "ls"}, "text": "noise"}
            ]}),
        ];
        let input = input(messages, None, None);
        let merged = merge_sections(&input, previous);
        assert_eq!(merged.len(), 4);
        assert_eq!(merged[2].index, 2);
        assert_eq!(merged[3].index, 3);
        let full = snapshot_text(&input, &merged);
        assert!(full.contains("PROBE_TASK_1"));
        assert!(full.contains("新的指令"));
        assert!(!full.contains("noise"));
        let text = build_replacement(&input, &merged, &full, Path::new("/tmp/snapshot.md"), 100_000);
        assert!(text.contains("PROBE_TASK_1"));
        assert!(text.contains("Messages: 4"));
    }

    #[test]
    fn legacy_snapshot_tool_sections_are_stripped() {
        let legacy = "# Session snapshot (compaction replacement)\n\n- Messages: 4\n\n\
## [0] user\n原始任务文本\n### 用户自己的小节标题\n\n\
## [1] assistant\n我先读取文件。\n### tool_use Read (tool-1)\n```json\n{\"file_path\": \"README.md\"}\n```\n### tool_result (tool-1)\nREADME 全部内容\n### 工具输出里的标题\n\n\
## [2] user\n\n### tool_result (tool-2)\n只有工具结果\n\n\
## [3] user\n后续指令\n";
        let sections = parse_snapshot_sections(legacy);
        assert_eq!(sections.len(), 3);
        assert_eq!(sections[0].index, 0);
        assert_eq!(sections[2].index, 3);
        assert!(sections[0].text.contains("### 用户自己的小节标题"));
        assert!(sections[1].text.contains("我先读取文件。"));
        for section in &sections {
            assert!(!section.text.contains("README"));
            assert!(!section.text.contains("只有工具结果"));
            assert!(!section.text.contains("工具输出里的标题"));
        }
    }

    #[test]
    fn injected_replacement_is_not_reingested() {
        let messages = vec![
            json!({"role": "user", "text": "[SESSION SNAPSHOT — compaction replacement]\n\n旧快照内容", "toolUses": []}),
            json!({"role": "user", "text": "[开头已压缩]\n快照超过内联预算", "toolUses": []}),
            json!({"role": "user", "text": "真正的新消息", "toolUses": []}),
        ];
        let input = input(messages, None, None);
        let merged = merge_sections(&input, Vec::new());
        assert_eq!(merged.len(), 1);
        assert_eq!(merged[0].text, "真正的新消息");
    }

    #[test]
    fn engine_task_notifications_are_dropped() {
        let report = format!(
            "<task-notification>\n<task-id>abc</task-id>\n<status>completed</status>\n<result>{}</result>\n</task-notification>",
            "报告".repeat(1_500)
        );
        let messages = vec![
            json!({"role": "user", "text": "真实问题 FIRST_Q", "toolUses": []}),
            json!({"role": "user", "text": report, "toolUses": []}),
            json!({"role": "user", "text": "真实问题 SECOND_Q", "toolUses": []}),
        ];
        let input = input(messages, None, None);
        let merged = merged(&input);
        assert_eq!(merged.len(), 2);
        assert_eq!(merged[0].text, "真实问题 FIRST_Q");
        assert_eq!(merged[1].text, "真实问题 SECOND_Q");
        let full = snapshot_text(&input, &merged);
        let text = build_replacement(&input, &merged, &full, Path::new("/tmp/snapshot.md"), 2_500);
        assert!(!text.starts_with("[开头已压缩]"));
        assert!(text.contains("FIRST_Q") && text.contains("SECOND_Q"));
    }

    #[test]
    fn append_input_messages_drops_task_notifications() {
        let home = temp_home("append-notif");
        let sid = "abababab-0000-1111-2222-333333333333";
        write_jsonl(
            &home,
            sid,
            &[
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"历史问题 HIST_Q"}}"#,
                r#"{"type":"assistant","message":{"content":[{"type":"text","text":"历史回答 HIST_A"}]}}"#,
            ],
        );
        let report = format!(
            "<task-notification>\n<task-id>agent-1</task-id>\n<status>completed</status>\n<result>{}</result>\n</task-notification>",
            "报告".repeat(7_000)
        );
        assert!(report.chars().count() >= 13_000);
        let input = Input {
            session_id: sid.into(),
            trigger: "manual".into(),
            window: None,
            max_chars_override: None,
            home: home.clone(),
            messages: vec![
                json!({"role": "user", "text": report, "toolUses": []}),
                json!({"role": "user", "text": "本轮增量 NEW_Q", "toolUses": []}),
                json!({"role": "user", "text": report, "toolUses": []}),
            ],
        };
        // Increment path: notifications add no section, unseen real message does.
        let (mut sections, _path, hidden) = rebuild_from_transcript(&input).unwrap().unwrap();
        append_input_messages(&input, &mut sections, &hidden);
        assert_eq!(sections.len(), 3);
        let section_texts: Vec<&str> = sections.iter().map(|s| s.text.as_str()).collect();
        assert_eq!(section_texts, vec!["历史问题 HIST_Q", "历史回答 HIST_A", "本轮增量 NEW_Q"]);
        assert!(sections.iter().all(|s| !s.text.contains("<task-notification>")));
        // Snapshot-chain path drops the same notifications through merge_sections.
        let chain = merge_sections(&input, Vec::new());
        assert_eq!(chain.len(), 1);
        assert_eq!(chain[0].text, "本轮增量 NEW_Q");
        let full = snapshot_text(&input, &chain);
        let text = build_replacement(&input, &chain, &full, Path::new("/tmp/snapshot.md"), 2_500);
        assert!(!text.starts_with("[开头已压缩]"));
        assert!(text.contains("本轮增量 NEW_Q"));
        assert!(!text.contains("<task-notification>"));
    }

    #[test]
    fn delayed_transcript_write_is_waited_for() {
        let home = temp_home("waitcatch");
        let sid = "efefefef-0000-1111-2222-333333333333";
        let path = write_jsonl(
            &home,
            sid,
            &[
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"旧问题 OLD_Q"}}"#,
                r#"{"type":"assistant","message":{"content":[{"type":"text","text":"旧回答 OLD_A"}]}}"#,
            ],
        );
        let writer_path = path.clone();
        std::thread::spawn(move || {
            std::thread::sleep(std::time::Duration::from_millis(120));
            let line = r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"延迟落盘的新问题 LATE_Q"}}"#;
            let mut file = fs::OpenOptions::new().append(true).open(&writer_path).unwrap();
            use std::io::Write;
            writeln!(file, "{line}").unwrap();
        });
        let input = Input {
            session_id: sid.into(),
            trigger: "manual".into(),
            window: None,
            max_chars_override: None,
            home: home.clone(),
            messages: vec![
                json!({"role": "user", "text": "旧问题 OLD_Q", "toolUses": []}),
                json!({"role": "assistant", "text": "旧回答 OLD_A", "toolUses": []}),
                json!({"role": "user", "text": "延迟落盘的新问题 LATE_Q", "toolUses": []}),
            ],
        };
        let _ = compact(&input, Instant::now()).unwrap();
        let record: Value = serde_json::from_str(
            &fs::read_to_string(home.join(".claude/session-snapshots").join(sid).join("last-compaction.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(record["source"], "jsonl");
        assert_eq!(record["totalSections"], 3);
        assert_eq!(record["incrementAppended"], 0);
        assert_eq!(record["incrementMatched"], 3);
        assert!(record["transcriptWaitPolls"].as_u64().unwrap() >= 1);
        let snapshot = fs::read_to_string(record["paths"][0].as_str().unwrap()).unwrap();
        assert!(snapshot.contains("延迟落盘的新问题 LATE_Q"));
    }

    #[test]
    fn increment_allowlist_uses_transcript_hidden_records() {
        // A transcript record the parser filters out for its origin (not by any
        // text prefix) must not re-enter through e.messages either: the transcript
        // is the allowlist, not a fixed deny-list of prefixes.
        let home = temp_home("allowlist");
        let sid = "cdcdcdcd-0000-1111-2222-333333333333";
        write_jsonl(
            &home,
            sid,
            &[
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"历史问题 HIST_Q"}}"#,
                r#"{"type":"assistant","message":{"content":[{"type":"text","text":"历史回答 HIST_A"}]}}"#,
                r#"{"type":"user","origin":{"kind":"system"},"message":{"content":"系统侧注入的补充说明 HIDDEN_NOTE"}}"#,
            ],
        );
        let input = Input {
            session_id: sid.into(),
            trigger: "manual".into(),
            window: None,
            max_chars_override: None,
            home: home.clone(),
            messages: vec![
                json!({"role": "user", "text": "历史问题 HIST_Q", "toolUses": []}),
                json!({"role": "user", "text": "系统侧注入的补充说明 HIDDEN_NOTE", "toolUses": []}),
                json!({"role": "user", "text": "本轮增量 NEW_Q", "toolUses": []}),
            ],
        };
        let (mut sections, _path, hidden) = rebuild_from_transcript(&input).unwrap().unwrap();
        assert_eq!(sections.len(), 2);
        append_input_messages(&input, &mut sections, &hidden);
        let section_texts: Vec<&str> = sections.iter().map(|s| s.text.as_str()).collect();
        assert_eq!(section_texts, vec!["历史问题 HIST_Q", "历史回答 HIST_A", "本轮增量 NEW_Q"]);
    }

    #[test]
    fn message_section_enforces_metadata_allowlist() {
        // Engine messages that carry record metadata get the transcript's allowlist.
        assert!(message_section(
            &json!({"role": "user", "text": "普通问题", "origin": {"kind": "human"}}),
            0
        )
        .is_some());
        assert!(message_section(
            &json!({"role": "user", "text": "通知正文", "origin": {"kind": "task-notification"}}),
            0
        )
        .is_none());
        assert!(message_section(&json!({"role": "user", "text": "注入", "isMeta": true}), 0).is_none());
        assert!(message_section(&json!({"role": "user", "text": "旁支", "isSidechain": true}), 0).is_none());
        assert!(message_section(&json!({"role": "system", "text": "系统消息"}), 0).is_none());
        assert!(message_section(&json!({"role": "tool", "text": "工具输出"}), 0).is_none());
    }

    #[test]
    fn old_snapshot_sections_with_injections_are_dropped_whole() {
        let legacy = "# Session snapshot (compaction replacement)\n\n\
## [0] user\n真实问题 REAL_Q\n\n\
## [1] user\n<task-notification>\n<task-id>abc</task-id>\n<result>REPORT_SECRET</result>\n</task-notification>\n\n\
## [2] assistant\n真实回答 REAL_A\n";
        let sections = parse_snapshot_sections(legacy);
        let texts: Vec<&str> = sections.iter().map(|s| s.text.trim()).collect();
        assert_eq!(texts, vec!["真实问题 REAL_Q", "真实回答 REAL_A"]);
        assert!(sections.iter().all(|s| !s.text.contains("REPORT_SECRET")));
    }

    #[test]
    fn sanitize_replaces_unsafe_characters() {
        assert_eq!(sanitize("a/b:c d"), "a_b_c_d");
        assert_eq!(sanitize(""), "unknown");
    }

    fn temp_home(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "cc-mod-{label}-{}-{}",
            std::process::id(),
            now_stamp()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn write_jsonl(home: &Path, session_id: &str, lines: &[&str]) -> PathBuf {
        let dir = home.join(".claude/projects/-test-project");
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join(format!("{session_id}.jsonl"));
        fs::write(&path, lines.join("\n") + "\n").unwrap();
        path
    }

    #[test]
    fn transcript_rebuild_keeps_only_visible_text() {
        let home = temp_home("parse");
        let sid = "11111111-2222-3333-4444-555555555555";
        write_jsonl(
            &home,
            sid,
            &[
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"原始任务 ORIG_TASK"}}"#,
                r#"{"type":"assistant","message":{"content":[{"type":"thinking","thinking":"HIDDEN_THINK"},{"type":"text","text":"我先读文件。"},{"type":"tool_use","id":"t1","name":"Read","input":{"file_path":"secret.md"}}]}}"#,
                r#"{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t1","content":"TOOL_OUTPUT_SECRET"}]}}"#,
                r#"{"type":"user","isMeta":true,"origin":{"kind":"human"},"message":{"content":"META_SECRET"}}"#,
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"<command-name>/compact</command-name>"}}"#,
                r#"{"type":"user","message":{"content":"[开头已压缩]\n旧快照内容"}}"#,
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"[SESSION SNAPSHOT — compaction replacement]\n旧注入"}}"#,
                r#"{"type":"assistant","isSidechain":true,"message":{"content":[{"type":"text","text":"SIDE_SECRET"}]}}"#,
                r#"{"type":"attachment","attachment":{"type":"queued_command","commandMode":"prompt","prompt":"排队消息 QUEUED"}}"#,
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"排队消息 QUEUED"}}"#,
                r#"{"type":"attachment","attachment":{"type":"hook_success","content":"HOOK_SECRET"}}"#,
                r#"{"type":"user","origin":{"kind":"task-notification"},"promptSource":"system","message":{"content":"<task-notification>\n<task-id>abc</task-id>\nTASK_REPORT_SECRET\n</task-notification>"}}"#,
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"未写完的半截"#,
            ],
        );
        let parsed = parse_transcript_messages(&home.join(".claude/projects/-test-project").join(format!("{sid}.jsonl"))).unwrap();
        let texts: Vec<(&str, &str)> = parsed.iter().map(|(r, t, _)| (r.as_str(), t.as_str())).collect();
        assert_eq!(
            texts,
            vec![
                ("user", "原始任务 ORIG_TASK"),
                ("assistant", "我先读文件。"),
                ("user", "排队消息 QUEUED"),
            ]
        );
    }

    #[test]
    fn transcript_rebuild_appends_unseen_increment_only() {
        let home = temp_home("merge");
        let sid = "22222222-3333-4444-5555-666666666666";
        write_jsonl(
            &home,
            sid,
            &[
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"原始任务 ORIG_TASK"}}"#,
                r#"{"type":"assistant","message":{"content":[{"type":"text","text":"第一轮回复"}]}}"#,
            ],
        );
        let input = Input {
            session_id: sid.into(),
            trigger: "manual".into(),
            window: None,
            max_chars_override: None,
            home: home.clone(),
            messages: vec![
                json!({"role": "user", "text": "原始任务 ORIG_TASK", "toolUses": []}),
                json!({"role": "assistant", "text": "第一轮回复", "toolUses": []}),
                json!({"role": "user", "text": "新问题 NEW_Q", "toolUses": []}),
            ],
        };
        let (mut sections, _path, hidden) = rebuild_from_transcript(&input).unwrap().unwrap();
        assert_eq!(sections.len(), 2);
        append_input_messages(&input, &mut sections, &hidden);
        assert_eq!(sections.len(), 3);
        assert_eq!(sections[2].index, 2);
        assert_eq!(sections[2].text, "新问题 NEW_Q");
    }

    #[test]
    fn missing_transcript_falls_back_to_snapshot_chain() {
        let home = temp_home("fallback");
        let sid = "33333333-4444-5555-6666-777777777777";
        let dir = home.join(".claude/session-snapshots").join(sid);
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("snapshot-2026-12-28T00-00-00-000Z-manual.md"),
            "# Session snapshot (compaction replacement)\n\n## [0] user\n旧问题 OLD_Q\n\n## [1] assistant\n旧回答 OLD_A\n",
        )
        .unwrap();
        let input = Input {
            session_id: sid.into(),
            trigger: "manual".into(),
            window: None,
            max_chars_override: None,
            home: home.clone(),
            messages: vec![json!({"role": "user", "text": "新问题 NEW_Q", "toolUses": []})],
        };
        let _ = compact(&input, Instant::now()).unwrap();
        let record: Value =
            serde_json::from_str(&fs::read_to_string(dir.join("last-compaction.json")).unwrap())
                .unwrap();
        assert_eq!(record["source"], "snapshot");
        assert_eq!(record["totalSections"], 3);
        let snapshot = fs::read_to_string(dir.join(record["paths"][0].as_str().unwrap())).unwrap();
        assert!(snapshot.contains("OLD_Q") && snapshot.contains("OLD_A") && snapshot.contains("NEW_Q"));
    }

    #[test]
    fn jsonl_source_wins_over_existing_snapshot() {
        let home = temp_home("prefer");
        let sid = "44444444-5555-6666-7777-888888888888";
        write_jsonl(
            &home,
            sid,
            &[
                r#"{"type":"user","origin":{"kind":"human"},"message":{"content":"源文件里的历史 FROM_JSONL"}}"#,
            ],
        );
        let dir = home.join(".claude/session-snapshots").join(sid);
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("snapshot-2026-12-28T00-00-00-000Z-manual.md"),
            "# Session snapshot (compaction replacement)\n\n## [0] user\n旧快照内容 STALE_SNAPSHOT\n",
        )
        .unwrap();
        let input = Input {
            session_id: sid.into(),
            trigger: "manual".into(),
            window: None,
            max_chars_override: None,
            home: home.clone(),
            messages: vec![json!({"role": "user", "text": "本轮增量 INCREMENT", "toolUses": []})],
        };
        let _ = compact(&input, Instant::now()).unwrap();
        let record: Value =
            serde_json::from_str(&fs::read_to_string(dir.join("last-compaction.json")).unwrap())
                .unwrap();
        assert_eq!(record["source"], "jsonl");
        let snapshot = fs::read_to_string(dir.join(record["paths"][0].as_str().unwrap())).unwrap();
        assert!(snapshot.contains("FROM_JSONL"));
        assert!(snapshot.contains("INCREMENT"));
        assert!(!snapshot.contains("STALE_SNAPSHOT"));
    }

    #[test]
    fn clean_text_matches_reader_rules() {
        assert_eq!(
            clean_text("<system-reminder>secret</system-reminder>hello", false).as_deref(),
            Some("hello")
        );
        assert_eq!(
            clean_text("see data:image/png;base64,QUJDREVGR0hJSktMTU5PUA== ok", false).as_deref(),
            Some("see [image/png base64 已省略] ok")
        );
        let long = format!("pre {} post", "A".repeat(1200));
        assert_eq!(
            clean_text(&long, false).as_deref(),
            Some("pre [base64 已省略] post")
        );
        assert!(clean_text("<command-name>/compact</command-name>", true).is_none());
        assert!(clean_text("<task-notification>\n<task-id>abc</task-id>\n</task-notification>", true).is_none());
        assert!(clean_text("[开头已压缩]\n旧内容", true).is_none());
        assert!(clean_text("[SESSION SNAPSHOT — compaction replacement]\n旧", true).is_none());
        assert!(clean_text("   \n  ", false).is_none());
    }

    fn texts(messages: &[(String, String, Option<String>)]) -> Vec<&str> {
        messages.iter().map(|(_, text, _)| text.as_str()).collect()
    }

    #[test]
    fn rewind_branch_messages_are_filtered() {
        let home = temp_home("rewind");
        let sid = "55555555-6666-7777-8888-999999999999";
        let path = write_jsonl(
            &home,
            sid,
            &[
                r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"message":{"content":"第一问"}}"#,
                r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","message":{"content":[{"type":"text","text":"回答A"}]}}"#,
                r#"{"uuid":"u2","parentUuid":"a1","type":"user","origin":{"kind":"human"},"message":{"content":"分支一问题"}}"#,
                r#"{"uuid":"a2","parentUuid":"u2","type":"assistant","message":{"content":[{"type":"text","text":"分支一回答 ABANDONED"}]}}"#,
                r#"{"uuid":"u2b","parentUuid":"a1","type":"user","origin":{"kind":"human"},"message":{"content":"分支二问题（活动）"}}"#,
                r#"{"uuid":"a2b","parentUuid":"u2b","type":"assistant","message":{"content":[{"type":"text","text":"分支二回答"}]}}"#,
                r#"{"type":"last-prompt","leafUuid":"a2b","lastPrompt":"x"}"#,
            ],
        );
        let parsed = parse_transcript_messages(&path).unwrap();
        assert_eq!(texts(&parsed), vec!["第一问", "回答A", "分支二问题（活动）", "分支二回答"]);
    }

    #[test]
    fn missing_logical_parent_bridges_before_boundary() {
        let home = temp_home("bridge");
        let sid = "66666666-7777-8888-9999-aaaaaaaaaaaa";
        let path = write_jsonl(
            &home,
            sid,
            &[
                r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"message":{"content":"段一问题"}}"#,
                r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","message":{"content":[{"type":"text","text":"段一回答"}]}}"#,
                r#"{"uuid":"cb1","type":"system","subtype":"compact_boundary","parentUuid":null,"logicalParentUuid":"missing-uuid","compactMetadata":{}}"#,
                r#"{"uuid":"r1","parentUuid":"cb1","type":"user","origin":{"kind":"human"},"message":{"content":"[开头已压缩]\n旧快照"}}"#,
                r#"{"uuid":"a2","parentUuid":"r1","type":"assistant","message":{"content":[{"type":"text","text":"段二回答"}]}}"#,
                r#"{"type":"last-prompt","leafUuid":"a2","lastPrompt":"x"}"#,
            ],
        );
        let parsed = parse_transcript_messages(&path).unwrap();
        assert_eq!(texts(&parsed), vec!["段一问题", "段一回答", "段二回答"]);
    }

    #[test]
    fn untrustworthy_chain_keeps_all_messages() {
        // No last-prompt record: the active leaf cannot be determined.
        let home = temp_home("noleaf");
        let sid = "77777777-8888-9999-aaaa-bbbbbbbbbbbb";
        let path = write_jsonl(
            &home,
            sid,
            &[
                r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"message":{"content":"甲"}}"#,
                r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","message":{"content":[{"type":"text","text":"乙"}]}}"#,
            ],
        );
        assert_eq!(texts(&parse_transcript_messages(&path).unwrap()), vec!["甲", "乙"]);

        // Missing parent that is not a compaction boundary: keep everything.
        let home2 = temp_home("missing");
        let path2 = write_jsonl(
            &home2,
            sid,
            &[
                r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"message":{"content":"甲"}}"#,
                r#"{"uuid":"u2","parentUuid":"ghost","type":"user","origin":{"kind":"human"},"message":{"content":"丙"}}"#,
                r#"{"uuid":"a2","parentUuid":"u2","type":"assistant","message":{"content":[{"type":"text","text":"丁"}]}}"#,
                r#"{"type":"last-prompt","leafUuid":"a2","lastPrompt":"x"}"#,
            ],
        );
        assert_eq!(texts(&parse_transcript_messages(&path2).unwrap()), vec!["甲", "丙", "丁"]);
    }
}
