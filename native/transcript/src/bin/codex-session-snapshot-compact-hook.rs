//! Codex SessionStart(compact) hook, written as a Rust binary.
//!
//! It calls the shared `snapshot_backend::refresh` library directly (no
//! Python, no helper subprocess), waits for this exact session to be ready
//! with the same 2 s short-wait as the MCP, then writes the full snapshot to
//! `~/.codex/session-snapshots/` and emits `additionalContext`.
//!
//! If the snapshot is too large for the inline budget, older messages are
//! dropped from the front and the context starts with `[开头已压缩]`.
//! The full file is always complete.

use reader_native_transcript::snapshot_backend;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde_json::{json, Value};
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

// Inline budget raised from 24,000 to 35,000 chars on 2026-12-29 (user decision).
// At the GPT-series Chinese-dominant lower bound (120k chars per 100k tokens),
// 35k chars is ~29k tokens, still well inside the model window. The env var
// can only lower the cap.
const MAX_INLINE_CHARS: usize = 35_000;
const MIN_INLINE_CHARS: usize = 4_000;
const MAX_INLINE_LIMIT: usize = 35_000;
const HEADER_RESERVE: usize = 900;
const WAIT: Duration = Duration::from_secs(2);
const REFRESH_TIMEOUT: Duration = Duration::from_secs(20);
const POLL: Duration = Duration::from_millis(50);
const RETRYABLE: [&str; 2] = ["partial_tail", "source_changed"];

#[derive(Clone, Debug)]
struct Row {
    user: bool,
    body: String,
    stamp: Option<String>,
}

#[derive(Clone, Debug)]
struct Source {
    path: PathBuf,
    dev: u64,
    ino: u64,
    mtime: i64,
    mtime_ns: i64,
    ctime: i64,
    ctime_ns: i64,
    size: u64,
}

fn main() {
    let mut input = String::new();
    if io::stdin().read_to_string(&mut input).is_err() {
        return;
    }
    let event: Value = match serde_json::from_str(&input) {
        Ok(value) => value,
        Err(_) => return,
    };
    if event.get("source").and_then(Value::as_str) != Some("compact") {
        return;
    }
    let session = event.get("session_id").and_then(Value::as_str).unwrap_or("");
    let project = event.get("cwd").and_then(Value::as_str).unwrap_or("");
    if session.is_empty() || project.is_empty() {
        let entry = json!({"status": "warning", "reason": "missing session_id/cwd"});
        log(entry.clone());
        diag_log(diag_record("warning", entry));
        warn("The hook input did not carry a session id or project path.");
        return;
    }

    let trigger = event
        .get("trigger")
        .and_then(Value::as_str)
        .filter(|value| !value.is_empty())
        .or_else(|| event.get("source").and_then(Value::as_str))
        .unwrap_or("compact");

    let started = Instant::now();
    match compact(session, project, trigger, started) {
        Ok(()) => {}
        Err(error) => {
            let entry = json!({
                "status": "warning",
                "session": session,
                "project": project,
                "error": error,
                "ms": started.elapsed().as_millis() as u64,
            });
            log(entry.clone());
            diag_log(diag_record("warning", entry));
            warn(&format!("The snapshot backend could not provide this session: {error}"));
        }
    }
}

fn compact(session: &str, project: &str, trigger: &str, started: Instant) -> Result<(), String> {
    let home = home_dir();
    let db = shared_db(&home);
    // Fast path: session is indexed under event.cwd. Fallback: Desktop agent
    // threads (or cross-directory resumes) carry an event.cwd that differs
    // from session_meta.cwd, which keys the snapshot database. Resolve the
    // attribution on disk and run the normal refresh for that project.
    let (path_used, via_fallback) = match wait_for_ready(&home, &db, project, session) {
        Ok(_) => (project.to_string(), false),
        Err(fast_error) => {
            let target = resolve_session_path(&home, session)
                .map_err(|fallback_error| format!("{fast_error}; {fallback_error}"))?;
            wait_for_ready(&home, &db, &target, session)
                .map_err(|error| format!("{error} (resolved project {target} for cwd {project})"))?;
            (target, true)
        }
    };
    let rows = read_rows(&db, &path_used, session)?;
    if rows.is_empty() {
        return Err("snapshot has no messages for this session".into());
    }
    let dir = snapshot_dir(&home, session);
    let created = chrono::Utc::now()
        .format("%Y-%m-%dT%H:%M:%S%.3fZ")
        .to_string();
    let new_messages = previous_message_count(&dir)
        .map(|previous| rows.len().saturating_sub(previous))
        .unwrap_or(rows.len());
    let full_path = write_full(
        &home,
        session,
        &path_used,
        &rows,
        trigger,
        &created,
        new_messages,
    )?;
    let budget = budget();
    let context = build_inline(
        session,
        &path_used,
        &rows,
        &full_path,
        budget,
        trigger,
        &created,
        new_messages,
    );
    let truncated = context.starts_with("[开头已压缩]");
    let elapsed_ms = started.elapsed().as_millis() as u64;
    write_run_record(
        &dir,
        session,
        project,
        &path_used,
        trigger,
        via_fallback,
        &rows,
        new_messages,
        budget,
        &full_path,
        &context,
        truncated,
        elapsed_ms,
    )?;
    let entry = json!({
        "status": "injected",
        "session": session,
        "project": project,
        "snapshotProject": path_used,
        "viaAttributionFallback": via_fallback,
        "trigger": trigger,
        "rows": rows.len(),
        "newMessages": new_messages,
        "chars": char_len(&context),
        "budget": budget,
        "truncated": truncated,
        "path": full_path.display().to_string(),
        "ms": elapsed_ms,
    });
    log(entry.clone());
    diag_log(diag_record("injected", entry));
    emit(&context);
    Ok(())
}

// Parse the read-only resolve_session_project ticket into either a unique
// project path or a precise failure reason. Pure for unit tests.
fn parse_attribution(value: &Value) -> Result<String, String> {
    let status = value.get("status").and_then(Value::as_str).unwrap_or("");
    match status {
        "ok" => {
            let project = value.get("project").and_then(Value::as_str).unwrap_or("");
            if Path::new(project).is_absolute() && !project.is_empty() {
                Ok(project.to_string())
            } else {
                Err("attribution ok with invalid project".into())
            }
        }
        "not_found" => Err("attribution not_found on disk".into()),
        "excluded" => Err("attribution excluded (subagent/exec source)".into()),
        "ambiguous" => {
            let count = value.get("projects").and_then(Value::as_array).map_or(0, Vec::len);
            Err(format!("attribution ambiguous ({count} distinct project paths)"))
        }
        other => Err(format!("unexpected attribution status: {other}")),
    }
}

fn resolve_session_path(home: &Path, session: &str) -> Result<String, String> {
    let deadline = Instant::now() + REFRESH_TIMEOUT;
    let value = snapshot_backend::resolve_session_project(home, session, "codex", &|| {
        Instant::now() >= deadline
    })
    .map_err(|error| format!("attribution resolve failed: {error}"))?;
    parse_attribution(&value)
}

fn home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

fn shared_db(home: &Path) -> PathBuf {
    home.join("Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite")
}

fn budget() -> usize {
    budget_from(std::env::var("CODEX_SNAPSHOT_COMPACT_MAX_CHARS").ok().as_deref())
}

fn budget_from(raw: Option<&str>) -> usize {
    raw.and_then(|value| value.parse::<usize>().ok())
        .map(|value| value.clamp(MIN_INLINE_CHARS, MAX_INLINE_LIMIT))
        .unwrap_or(MAX_INLINE_CHARS)
}

fn refresh_ticket(
    home: &Path,
    db: &Path,
    project: &str,
    timeout: Duration,
) -> Result<Value, String> {
    let deadline = Instant::now() + timeout;
    let ticket = snapshot_backend::refresh(home, project, &|| Instant::now() >= deadline)
        .map_err(|error| format!("refresh failed: {error}"))?;
    let object = ticket.as_object().ok_or("refresh returned a non-object")?;
    if object.get("schema").and_then(Value::as_i64) != Some(1) {
        return Err("refresh returned an invalid schema".into());
    }
    if object.get("project").and_then(Value::as_str) != Some(project) {
        return Err("refresh returned another project".into());
    }
    let expected_db = db.to_string_lossy();
    if object.get("database").and_then(Value::as_str) != Some(expected_db.as_ref()) {
        return Err("refresh returned another database".into());
    }
    if object.get("epoch").and_then(Value::as_i64).is_none() {
        return Err("refresh returned an invalid epoch".into());
    }
    match object.get("status").and_then(Value::as_str) {
        Some("ready") | Some("deferred") => {}
        _ => return Err("refresh returned an invalid status".into()),
    }
    Ok(ticket)
}

fn request_refresh(home: &Path, db: &Path, project: &str) -> Result<Value, String> {
    let mut ticket = refresh_ticket(home, db, project, REFRESH_TIMEOUT)?;
    let deadline = Instant::now() + WAIT;
    while ticket.get("status").and_then(Value::as_str) == Some("deferred") {
        let failures = ticket
            .get("failures")
            .and_then(Value::as_array)
            .ok_or("snapshot_refresh_failed")?;
        if failures.is_empty() {
            return Err("snapshot_refresh_failed".into());
        }
        for failure in failures {
            let state = failure.get("state").and_then(Value::as_str).unwrap_or("");
            if !RETRYABLE.contains(&state)
                || failure.get("id").and_then(Value::as_str).is_none()
                || failure.get("client").and_then(Value::as_str).is_none()
            {
                return Err("snapshot_refresh_failed".into());
            }
        }
        let sources = pending_manifests(db, project, &ticket, failures)?;
        loop {
            if Instant::now() >= deadline {
                return Err("snapshot_not_ready".into());
            }
            if pending_sources_changed(&sources)? {
                break;
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            thread::sleep(POLL.min(remaining));
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("snapshot_not_ready".into());
        }
        ticket = refresh_ticket(home, db, project, remaining)?;
    }
    Ok(ticket)
}

fn pending_manifests(
    db: &Path,
    project: &str,
    ticket: &Value,
    failures: &[Value],
) -> Result<Vec<Source>, String> {
    let connection = Connection::open_with_flags(db, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|error| format!("snapshot DB open failed: {error}"))?;
    let epoch: i64 = connection
        .query_row("SELECT n FROM epoch", [], |row| row.get(0))
        .map_err(|error| format!("snapshot epoch read failed: {error}"))?;
    let ticket_epoch = ticket
        .get("epoch")
        .and_then(Value::as_i64)
        .ok_or("snapshot_ticket_not_committed")?;
    if epoch < ticket_epoch {
        return Err("snapshot_ticket_not_committed".into());
    }

    let mut sources = Vec::new();
    for failure in failures {
        let id = failure
            .get("id")
            .and_then(Value::as_str)
            .ok_or("snapshot_refresh_failed")?;
        let client = failure
            .get("client")
            .and_then(Value::as_str)
            .ok_or("snapshot_refresh_failed")?;
        let state = failure
            .get("state")
            .and_then(Value::as_str)
            .ok_or("snapshot_refresh_failed")?;
        let row: Option<(Option<String>, String)> = connection
            .query_row(
                "SELECT manifest,state FROM snapshot_status WHERE path=?1 AND id=?2 AND client=?3",
                params![project, id, client],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()
            .map_err(|error| format!("snapshot status read failed: {error}"))?;
        let Some((Some(manifest), row_state)) = row else {
            return Ok(Vec::new());
        };
        if row_state != state {
            return Ok(Vec::new());
        }
        let parsed: Value =
            serde_json::from_str(&manifest).map_err(|_| "snapshot_refresh_failed")?;
        let entries = parsed
            .as_array()
            .filter(|entries| !entries.is_empty())
            .ok_or("snapshot_refresh_failed")?;
        for entry in entries {
            let values = entry.as_array().ok_or("snapshot_refresh_failed")?;
            if values.len() != 8 {
                return Err("snapshot_refresh_failed".into());
            }
            let path = values[0]
                .as_str()
                .ok_or("snapshot_refresh_failed")?;
            if !Path::new(path).is_absolute() {
                return Err("snapshot_refresh_failed".into());
            }
            let dev = values[1].as_u64().ok_or("snapshot_refresh_failed")?;
            let ino = values[2].as_u64().ok_or("snapshot_refresh_failed")?;
            let mtime = values[3].as_i64().ok_or("snapshot_refresh_failed")?;
            let mtime_ns = values[4].as_i64().ok_or("snapshot_refresh_failed")?;
            let ctime = values[5].as_i64().ok_or("snapshot_refresh_failed")?;
            let ctime_ns = values[6].as_i64().ok_or("snapshot_refresh_failed")?;
            let size = values[7].as_u64().ok_or("snapshot_refresh_failed")?;
            sources.push(Source {
                path: PathBuf::from(path),
                dev,
                ino,
                mtime,
                mtime_ns,
                ctime,
                ctime_ns,
                size,
            });
        }
    }
    Ok(sources)
}

fn pending_sources_changed(sources: &[Source]) -> Result<bool, String> {
    if sources.is_empty() {
        return Ok(true);
    }
    for source in sources {
        let metadata = match fs::metadata(&source.path) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(true),
            Err(error) => return Err(format!("snapshot source unreadable: {error}")),
        };
        if metadata.dev() != source.dev
            || metadata.ino() != source.ino
            || metadata.mtime() != source.mtime
            || metadata.mtime_nsec() != source.mtime_ns
            || metadata.ctime() != source.ctime
            || metadata.ctime_nsec() != source.ctime_ns
            || metadata.size() != source.size
        {
            return Ok(true);
        }
    }
    Ok(false)
}

fn wait_for_ready(home: &Path, db: &Path, project: &str, session: &str) -> Result<Value, String> {
    let ticket = request_refresh(home, db, project)?;
    let state = ticket
        .get("sessions")
        .and_then(Value::as_array)
        .and_then(|sessions| {
            sessions.iter().find(|item| {
                item.get("id").and_then(Value::as_str) == Some(session)
            })
        })
        .and_then(|item| item.get("state").and_then(Value::as_str));
    if state != Some("ready") {
        return Err(format!(
            "session snapshot not ready (state={})",
            state.unwrap_or("missing")
        ));
    }
    Ok(ticket)
}

fn read_rows(db: &Path, project: &str, session: &str) -> Result<Vec<Row>, String> {
    let connection = Connection::open_with_flags(db, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|error| format!("snapshot DB open failed: {error}"))?;
    let mut statement = connection
        .prepare(
            "SELECT user, body, stamp FROM messages WHERE path=?1 AND id=?2 AND client='codex' ORDER BY ord",
        )
        .map_err(|error| format!("snapshot query failed: {error}"))?;
    let rows = statement
        .query_map(params![project, session], |row| {
            Ok(Row {
                user: row.get::<_, i64>(0)? != 0,
                body: row.get::<_, String>(1)?,
                stamp: row.get::<_, Option<String>>(2)?,
            })
        })
        .map_err(|error| format!("snapshot query failed: {error}"))?;
    rows.collect::<Result<Vec<_>, _>>()
        .map_err(|error| format!("snapshot read failed: {error}"))
}

fn snapshot_dir(home: &Path, session: &str) -> PathBuf {
    home.join(".codex/session-snapshots").join(sanitize(session))
}

fn label(user: bool) -> &'static str {
    if user { "user" } else { "assistant" }
}

// One numbered section per message, mirroring the Claude Code snapshot layout:
// `## [i] role · timestamp` followed by the body.
fn render_section(index: usize, row: &Row) -> String {
    match row.stamp.as_deref().map(str::trim).filter(|stamp| !stamp.is_empty()) {
        Some(stamp) => format!("## [{index}] {} · {stamp}\n{}", label(row.user), row.body),
        None => format!("## [{index}] {}\n{}", label(row.user), row.body),
    }
}

fn body_text(rows: &[Row]) -> String {
    rows.iter()
        .enumerate()
        .map(|(index, row)| render_section(index, row))
        .collect::<Vec<_>>()
        .join("\n\n")
}

fn char_len(text: &str) -> usize {
    text.chars().count()
}

fn text_chars(rows: &[Row]) -> usize {
    rows.iter().map(|row| char_len(&row.body)).sum()
}

// Read the message count of the newest previous snapshot in this session
// directory, so the header can report how many messages are new.
fn previous_message_count(dir: &Path) -> Option<usize> {
    let mut files: Vec<PathBuf> = fs::read_dir(dir)
        .ok()?
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .filter(|path| {
            path.file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.ends_with(".md"))
        })
        .collect();
    files.sort();
    let latest = files.pop()?;
    let text = fs::read_to_string(latest).ok()?;
    text.lines()
        .find_map(|line| line.strip_prefix("- Messages: "))
        .and_then(|value| value.trim().parse::<usize>().ok())
}

fn build_inline(
    session: &str,
    project: &str,
    rows: &[Row],
    full_path: &Path,
    budget: usize,
    trigger: &str,
    created: &str,
    new_messages: usize,
) -> String {
    let full = body_text(rows);
    // Full inline branch: every message is already below, so no snapshot path
    // is printed and the header says so explicitly.
    let header = [
        "[CURRENT SESSION SNAPSHOT — compaction replacement]".to_string(),
        "No summary was generated. This message replaces the conversation for the next context window."
            .to_string(),
        format!("Session: {session}"),
        format!("Project: {project}"),
        format!("Trigger: {trigger}"),
        format!("Created: {created}"),
        format!("Messages: {}", rows.len()),
        format!("New messages in this compaction: {new_messages}"),
        format!("Text characters: {}", text_chars(rows)),
        "All messages are included inline below; no snapshot file needs to be read.".to_string(),
    ];
    let head = header.join("\n");
    if char_len(&full) + char_len(&head) + 2 <= budget {
        return format!("{head}\n\n{full}");
    }

    let tail_budget = budget.saturating_sub(HEADER_RESERVE);
    let mut blocks: Vec<String> = Vec::new();
    let mut used = 0usize;
    let mut truncated_last = false;
    for (index, row) in rows.iter().enumerate().rev() {
        let block = render_section(index, row);
        let cost = char_len(&block) + if blocks.is_empty() { 0 } else { 2 };
        if used + cost > tail_budget {
            if blocks.is_empty() {
                let chars: Vec<char> = block.chars().collect();
                let keep = tail_budget.min(chars.len());
                if keep > 0 {
                    let start = chars.len() - keep;
                    blocks.push(chars[start..].iter().collect());
                    truncated_last = true;
                }
            }
            break;
        }
        blocks.push(block);
        used += cost;
    }
    blocks.reverse();
    let mut omitted = rows.len().saturating_sub(blocks.len());
    let mut text = render_tail(
        session,
        project,
        full_path,
        &blocks,
        omitted,
        truncated_last,
        trigger,
        created,
    );
    while char_len(&text) > budget && blocks.len() > 1 {
        blocks.remove(0);
        omitted = rows.len().saturating_sub(blocks.len());
        text = render_tail(
            session,
            project,
            full_path,
            &blocks,
            omitted,
            truncated_last,
            trigger,
            created,
        );
    }
    if char_len(&text) > budget && !blocks.is_empty() {
        let header_len = char_len(&render_tail(
            session,
            project,
            full_path,
            &blocks,
            omitted,
            truncated_last,
            trigger,
            created,
        )) - char_len(&blocks[0]);
        let keep = budget.saturating_sub(header_len);
        let chars: Vec<char> = blocks[0].chars().collect();
        let start = chars.len().saturating_sub(keep);
        blocks[0] = chars[start..].iter().collect();
        truncated_last = true;
        text = render_tail(
            session,
            project,
            full_path,
            &blocks,
            omitted,
            truncated_last,
            trigger,
            created,
        );
    }
    text
}

fn render_tail(
    session: &str,
    project: &str,
    full_path: &Path,
    blocks: &[String],
    omitted: usize,
    truncated_last: bool,
    trigger: &str,
    created: &str,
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
    lines.push(format!("Session: {session}"));
    lines.push(format!("Project: {project}"));
    lines.push(format!("Trigger: {trigger}"));
    lines.push(format!("Created: {created}"));
    lines.push(format!("Messages: {}", omitted + blocks.len()));
    lines.push(format!("Full snapshot: {}", full_path.display()));
    format!("{}\n\n{}", lines.join("\n"), blocks.join("\n\n"))
}

fn write_full(
    home: &Path,
    session: &str,
    project: &str,
    rows: &[Row],
    trigger: &str,
    created: &str,
    new_messages: usize,
) -> Result<PathBuf, String> {
    let stamp = chrono::Utc::now().format("%Y%m%dT%H%M%SZ").to_string();
    let dir = snapshot_dir(home, session);
    fs::create_dir_all(&dir).map_err(|error| format!("snapshot dir failed: {error}"))?;
    let _ = fs::set_permissions(&dir, fs::Permissions::from_mode(0o700));
    let path = dir.join(format!("{stamp}-{}.md", sanitize(trigger)));
    let header = format!(
        "# Session snapshot (compaction replacement)\n\n\
         - Session: {session}\n\
         - Project: {project}\n\
         - Trigger: {trigger}\n\
         - Created: {created}\n\
         - Messages: {}\n\
         - New messages in this compaction: {new_messages}\n\
         - Text characters: {}\n\n\
         This file contains every user and assistant text message in the session.\n\
         Tool calls and tool results are omitted (deshelled snapshot).\n\
         It replaces the compaction summary; no summary was generated.\n\n",
        rows.len(),
        text_chars(rows)
    );
    let text = format!("{header}{}\n", body_text(rows));
    fs::write(&path, text).map_err(|error| format!("snapshot write failed: {error}"))?;
    let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    Ok(path)
}

#[allow(clippy::too_many_arguments)]
fn write_run_record(
    dir: &Path,
    session: &str,
    project: &str,
    snapshot_project: &str,
    trigger: &str,
    via_fallback: bool,
    rows: &[Row],
    new_messages: usize,
    budget: usize,
    full_path: &Path,
    replacement: &str,
    truncated: bool,
    elapsed_ms: u64,
) -> Result<(), String> {
    let full_text = fs::read_to_string(full_path).unwrap_or_default();
    let record = json!({
        "session": session,
        "project": project,
        "snapshotProject": snapshot_project,
        "viaAttributionFallback": via_fallback,
        "trigger": trigger,
        "source": "reader-db",
        "messages": rows.len(),
        "totalSections": rows.len(),
        "newMessages": new_messages,
        "budget": budget,
        "snapshotChars": char_len(&full_text),
        "snapshotLines": full_text.split('\n').count(),
        "replacementChars": char_len(replacement),
        "truncated": truncated,
        "paths": [full_path.display().to_string()],
        "elapsedMs": elapsed_ms,
    });
    let text = serde_json::to_string_pretty(&record).unwrap_or_else(|_| "{}".into());
    let record_path = dir.join("last-compaction.json");
    fs::write(&record_path, format!("{text}\n"))
        .map_err(|error| format!("run record write failed: {error}"))?;
    let _ = fs::set_permissions(&record_path, fs::Permissions::from_mode(0o600));
    Ok(())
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

fn emit(additional: &str) {
    let output = json!({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": additional,
        }
    });
    println!("{output}");
}

fn warn(message: &str) {
    emit(&format!(
        "[CURRENT SESSION SNAPSHOT — unavailable]\n\
         No compaction summary was generated. {message}\n\
         Do not assume the previous conversation was summarized; ask the user \
         before continuing if you need that context."
    ));
}

fn log(mut entry: Value) {
    if let Value::Object(ref mut object) = entry {
        object.insert(
            "ts".to_string(),
            json!(chrono::Utc::now().to_rfc3339()),
        );
    }
    let path = home_dir()
        .join(".codex/session-snapshots")
        .join("hook-log.jsonl");
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
        let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
    }
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(
            file,
            "{}",
            serde_json::to_string(&entry).unwrap_or_else(|_| "{}".into())
        );
        let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    }
}

const DEFAULT_DIAG_DIR: &str = "/tmp/memory-palace-logs";
const DIAG_LOG_FILE: &str = "codex-compact.jsonl";

// Build the shared diagnostic record: same metadata as the hook-log entry
// plus `event` (injected / warning) and `pid`, never message text.
fn diag_record(event: &str, entry: Value) -> Value {
    let mut record = entry;
    if let Value::Object(ref mut object) = record {
        object.insert("event".to_string(), json!(event));
        object.insert("pid".to_string(), json!(std::process::id()));
    }
    record
}

// Append one JSON line to the shared diagnostic log
// (`/tmp/memory-palace-logs/codex-compact.jsonl` or `$MEMORY_PALACE_DIAG_DIR`).
// Best effort: logging must never change hook output or exit status.
fn diag_log(mut entry: Value) {
    // Unit tests drive helpers directly; keep them out of the real log.
    if cfg!(test) && std::env::var_os("MEMORY_PALACE_DIAG_DIR").is_none() {
        return;
    }
    let dir = match std::env::var("MEMORY_PALACE_DIAG_DIR") {
        Ok(value) if !value.trim().is_empty() => PathBuf::from(value.trim()),
        _ => PathBuf::from(DEFAULT_DIAG_DIR),
    };
    if let Value::Object(ref mut object) = entry {
        object
            .entry("ts".to_string())
            .or_insert_with(|| json!(chrono::Utc::now().to_rfc3339()));
    }
    diag_log_to(&dir, &entry);
}

fn diag_log_to(dir: &Path, entry: &Value) {
    if fs::create_dir_all(dir).is_err() {
        return;
    }
    let _ = fs::set_permissions(dir, fs::Permissions::from_mode(0o700));
    let path = dir.join(DIAG_LOG_FILE);
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) {
        let line = serde_json::to_string(entry).unwrap_or_else(|_| "{}".into());
        let _ = writeln!(file, "{line}");
        let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows() -> Vec<Row> {
        vec![
            Row {
                user: true,
                body: "old task SNAP_TEST_1".into(),
                stamp: Some("2026-12-29T07:11:00.100Z".into()),
            },
            Row {
                user: false,
                body: "old answer".into(),
                stamp: None,
            },
            Row {
                user: true,
                body: "recent instruction".into(),
                stamp: Some("2026-12-29T07:11:02.300Z".into()),
            },
        ]
    }

    #[test]
    fn full_snapshot_fits() {
        let text = build_inline(
            "session-1",
            "/tmp/project",
            &rows(),
            Path::new("/tmp/full.md"),
            24_000,
            "compact",
            "2026-12-29T07:12:00.000Z",
            2,
        );
        assert!(text.starts_with("[CURRENT SESSION SNAPSHOT"));
        assert!(text.contains("SNAP_TEST_1"));
        assert!(!text.contains("[开头已压缩]"));
        // Numbered sections with timestamps.
        assert!(text.contains("## [0] user · 2026-12-29T07:11:00.100Z\nold task SNAP_TEST_1"));
        assert!(text.contains("## [1] assistant\nold answer"));
        assert!(text.contains("## [2] user · 2026-12-29T07:11:02.300Z\nrecent instruction"));
        // Header metadata.
        assert!(text.contains("Trigger: compact"));
        assert!(text.contains("Created: 2026-12-29T07:12:00.000Z"));
        assert!(text.contains("Messages: 3"));
        assert!(text.contains("New messages in this compaction: 2"));
        assert!(text.contains("Text characters:"));
        // Fully inline: no snapshot path, and the header says nothing needs reading.
        assert!(!text.contains("Full snapshot"));
        assert!(!text.contains("/tmp/full.md"));
        assert!(text.contains("included inline"));
    }

    #[test]
    fn over_budget_front_truncates() {
        let mut rows = rows();
        rows.push(Row {
            user: true,
            body: "最近的内容".repeat(1_000),
            stamp: Some("2026-12-29T07:11:03.400Z".into()),
        });
        let text = build_inline(
            "session-2",
            "/tmp/project",
            &rows,
            Path::new("/tmp/full.md"),
            4_000,
            "compact",
            "2026-12-29T07:12:00.000Z",
            1,
        );
        assert!(text.starts_with("[开头已压缩]"));
        assert!(text.contains("最近的内容"));
        assert!(text.contains("Full snapshot: /tmp/full.md"));
        assert!(text.contains("Trigger: compact"));
        assert!(text.contains("Messages: 4"));
        assert!(char_len(&text) <= 4_000);
    }

    #[test]
    fn budget_defaults_to_35k_and_override_cannot_exceed() {
        assert_eq!(budget_from(None), 35_000);
        assert_eq!(budget_from(Some("20000")), 20_000);
        assert_eq!(budget_from(Some("80000")), 35_000);
        assert_eq!(budget_from(Some("1000")), 4_000);
        assert_eq!(budget_from(Some("bad")), 35_000);
    }

    #[test]
    fn attribution_status_mapping_is_distinct() {
        assert_eq!(
            parse_attribution(&json!({"status": "ok", "project": "/tmp/proj"})).unwrap(),
            "/tmp/proj"
        );
        assert!(parse_attribution(&json!({"status": "not_found"}))
            .unwrap_err()
            .contains("not_found"));
        assert!(parse_attribution(&json!({"status": "excluded", "projects": ["/tmp/p"]}))
            .unwrap_err()
            .contains("excluded"));
        assert!(parse_attribution(&json!({"status": "ambiguous", "projects": ["/a", "/b"]}))
            .unwrap_err()
            .contains("2 distinct"));
        assert!(parse_attribution(&json!({"status": "ok", "project": "relative"})).is_err());
    }

    #[test]
    fn source_metadata_change_is_detected() {
        let path = std::env::temp_dir().join(format!(
            "codex-hook-source-{}.txt",
            std::process::id()
        ));
        fs::write(&path, "a").expect("write source");
        let metadata = fs::metadata(&path).expect("source metadata");
        let source = Source {
            path: path.clone(),
            dev: metadata.dev(),
            ino: metadata.ino(),
            mtime: metadata.mtime(),
            mtime_ns: metadata.mtime_nsec(),
            ctime: metadata.ctime(),
            ctime_ns: metadata.ctime_nsec(),
            size: metadata.size(),
        };
        assert!(!pending_sources_changed(&[source.clone()]).expect("unchanged"));
        fs::write(&path, "ab").expect("grow source");
        assert!(pending_sources_changed(&[source]).expect("changed"));
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn diag_log_writes_json_lines_with_private_permissions() {
        let dir = std::env::temp_dir().join(format!(
            "codex-hook-diag-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|value| value.as_nanos())
                .unwrap_or(0)
        ));
        let _ = fs::remove_dir_all(&dir);
        let entry = diag_record(
            "injected",
            json!({
                "ts": "2026-12-29T07:12:00.000Z",
                "status": "injected",
                "session": "s1",
                "project": "/tmp/project",
            }),
        );
        diag_log_to(&dir, &entry);
        let path = dir.join("codex-compact.jsonl");
        assert!(path.is_file(), "diag file written with expected name");
        let text = fs::read_to_string(&path).expect("diag log readable");
        let lines: Vec<&str> = text.lines().collect();
        assert_eq!(lines.len(), 1);
        let parsed: Value = serde_json::from_str(lines[0]).expect("valid JSON line");
        assert_eq!(parsed["event"], "injected");
        assert_eq!(parsed["status"], "injected");
        assert_eq!(parsed["session"], "s1");
        assert!(parsed["pid"].as_u64().is_some());
        assert_eq!(
            fs::metadata(&path).expect("file metadata").permissions().mode() & 0o777,
            0o600
        );
        assert_eq!(
            fs::metadata(&dir).expect("dir metadata").permissions().mode() & 0o777,
            0o700
        );
        // Appending a second line keeps the first one intact.
        diag_log_to(
            &dir,
            &json!({"ts": "2026-12-29T07:12:01.000Z", "event": "warning", "reason": "x"}),
        );
        let text = fs::read_to_string(&path).expect("diag log readable");
        assert_eq!(text.lines().count(), 2);
        let _ = fs::remove_dir_all(&dir);
    }
}
