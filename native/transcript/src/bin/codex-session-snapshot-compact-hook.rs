//! Codex SessionStart(compact) hook, written as a Rust binary.
//!
//! It calls the shared `snapshot_backend::refresh` library directly (no
//! Python, no helper subprocess), waits for this exact session to be ready
//! with the same 2 s short-wait as the MCP, then writes the full snapshot to
//! `~/.memory-palace-runtime/data/codex-snapshots/` and emits `additionalContext`.
//!
//! If the snapshot is too large for the inline budget, older messages are
//! dropped from the front and the context starts with `[开头已压缩]`.
//! The full file is always complete.

use reader_native_transcript::platform::{archive, MetadataExt};
use reader_native_transcript::snapshot_backend;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde_json::{json, Value};
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

// Inline budget 35,000 chars (raised from 24,000 on 2026-12-29). At the
// GPT-series Chinese-dominant lower bound (120k chars per 100k tokens),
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
    // Registration precedes explicit activation. Never layer the snapshot
    // on top of an existing native summary during the trust review.
    let state = home_dir().join(".memory-palace-runtime/installed.json");
    if state.exists() {
        let active = fs::read(state)
            .ok()
            .and_then(|data| serde_json::from_slice::<Value>(&data).ok())
            .is_some_and(|v| v["activated"] == true);
        if !active {
            return;
        }
    }
    let session = event
        .get("session_id")
        .and_then(Value::as_str)
        .unwrap_or("");
    let project = event.get("cwd").and_then(Value::as_str).unwrap_or("");
    if session.is_empty() || project.is_empty() {
        log(json!({"status": "warning", "reason": "missing session_id/cwd"}));
        warn("The hook input did not carry a session id or project path.");
        return;
    }

    let started = Instant::now();
    match compact(session, project, started) {
        Ok(()) => {}
        Err(error) => {
            log(json!({
                "status": "warning",
                "session": session,
                "project": project,
                "error": error,
                "ms": started.elapsed().as_millis() as u64,
            }));
            warn(&format!(
                "The snapshot backend could not provide this session: {error}"
            ));
        }
    }
}

fn compact(session: &str, project: &str, started: Instant) -> Result<(), String> {
    let home = home_dir();
    let db = shared_db(&home);
    // Fast path: session is indexed under event.cwd. Fallback: Codex sessions
    // moved to another project directory (or Desktop agent threads) carry an
    // event.cwd that differs from session_meta.cwd, which keys the snapshot
    // database. Resolve the attribution on disk and run the normal refresh.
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
    let full_path = write_full(&home, session, &path_used, &rows)?;
    let budget = budget();
    let context = build_inline(session, &path_used, &rows, &full_path, budget);
    log(json!({
        "status": "injected",
        "session": session,
        "project": project,
        "snapshotProject": path_used,
        "viaAttributionFallback": via_fallback,
        "rows": rows.len(),
        "chars": char_len(&context),
        "budget": budget,
        "path": full_path.display().to_string(),
        "ms": started.elapsed().as_millis() as u64,
    }));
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
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

fn shared_db(home: &Path) -> PathBuf {
    archive(home).join("snapshot-v1.sqlite")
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
            let path = values[0].as_str().ok_or("snapshot_refresh_failed")?;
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
            || metadata.len() != source.size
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
                item.get("id").and_then(Value::as_str) == Some(session) && item["client"] == "codex"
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
            "SELECT user, body FROM messages WHERE path=?1 AND id=?2 AND client='codex' ORDER BY ord",
        )
        .map_err(|error| format!("snapshot query failed: {error}"))?;
    let rows = statement
        .query_map(params![project, session], |row| {
            Ok(Row {
                user: row.get::<_, i64>(0)? != 0,
                body: row.get::<_, String>(1)?,
            })
        })
        .map_err(|error| format!("snapshot query failed: {error}"))?;
    rows.collect::<Result<Vec<_>, _>>()
        .map_err(|error| format!("snapshot read failed: {error}"))
}

fn label(user: bool) -> &'static str {
    if user {
        "User: "
    } else {
        "Assistant: "
    }
}

fn body_text(rows: &[Row]) -> String {
    rows.iter()
        .map(|row| format!("{}{}", label(row.user), row.body))
        .collect::<Vec<_>>()
        .join("\n")
}

fn char_len(text: &str) -> usize {
    text.chars().count()
}

fn build_inline(
    session: &str,
    project: &str,
    rows: &[Row],
    full_path: &Path,
    budget: usize,
) -> String {
    let full = body_text(rows);
    let header = [
        "[CURRENT SESSION SNAPSHOT — compaction replacement]".to_string(),
        "No summary was generated. This is the current session's deep-deshelled snapshot."
            .to_string(),
        format!("Session: {session}"),
        format!("Project: {project}"),
        format!("Messages: {}", rows.len()),
        format!("Full snapshot: {}", full_path.display()),
    ];
    let head = header.join("\n");
    if char_len(&full) + char_len(&head) + 2 <= budget {
        return format!("{head}\n\n{full}");
    }

    let tail_budget = budget.saturating_sub(HEADER_RESERVE);
    let mut blocks: Vec<String> = Vec::new();
    let mut used = 0usize;
    let mut truncated_last = false;
    for row in rows.iter().rev() {
        let block = format!("{}{}", label(row.user), row.body);
        let cost = char_len(&block) + if blocks.is_empty() { 0 } else { 1 };
        if used + cost > tail_budget {
            if blocks.is_empty() {
                let keep = tail_budget.saturating_sub(char_len(label(row.user)));
                if keep > 0 {
                    let chars: Vec<char> = row.body.chars().collect();
                    let start = chars.len().saturating_sub(keep);
                    blocks.push(format!(
                        "{}{}",
                        label(row.user),
                        chars[start..].iter().copied().collect::<String>()
                    ));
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
    lines.push(format!("Full snapshot: {}", full_path.display()));
    format!("{}\n\n{}", lines.join("\n"), blocks.join("\n"))
}

fn write_full(home: &Path, session: &str, project: &str, rows: &[Row]) -> Result<PathBuf, String> {
    let stamp = chrono::Utc::now().format("%Y%m%dT%H%M%S%fZ").to_string();
    let dir = home
        .join(".memory-palace-runtime/data/codex-snapshots")
        .join(sanitize(session));
    fs::create_dir_all(&dir).map_err(|error| format!("snapshot dir failed: {error}"))?;
    #[cfg(unix)]
    let _ = fs::set_permissions(&dir, fs::Permissions::from_mode(0o700));
    let path = dir.join(format!("{stamp}-compact.md"));
    let header = format!(
        "# Session snapshot (compaction replacement)\n\n\
         - Session: {session}\n\
         - Project: {project}\n\
         - Messages: {}\n\
         - This file is the complete deep-deshelled snapshot. No summary was generated.\n\n",
        rows.len()
    );
    let text = format!("{header}{}\n", body_text(rows));
    fs::write(&path, text).map_err(|error| format!("snapshot write failed: {error}"))?;
    #[cfg(unix)]
    let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
    Ok(path)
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
    if cleaned.is_empty() || cleaned == "." || cleaned == ".." {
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
        object.insert("ts".to_string(), json!(chrono::Utc::now().to_rfc3339()));
    }
    let path = home_dir()
        .join(".memory-palace-runtime/data/codex-snapshots")
        .join("hook-log.jsonl");
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
        #[cfg(unix)]
        let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
    }
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(
            file,
            "{}",
            serde_json::to_string(&entry).unwrap_or_else(|_| "{}".into())
        );
        #[cfg(unix)]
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
            },
            Row {
                user: false,
                body: "old answer".into(),
            },
            Row {
                user: true,
                body: "recent instruction".into(),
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
        );
        assert!(text.starts_with("[CURRENT SESSION SNAPSHOT"));
        assert!(text.contains("SNAP_TEST_1"));
        assert!(!text.contains("[开头已压缩]"));
    }

    #[test]
    fn over_budget_front_truncates() {
        let mut rows = rows();
        rows.push(Row {
            user: true,
            body: "最近的内容".repeat(1_000),
        });
        let text = build_inline(
            "session-2",
            "/tmp/project",
            &rows,
            Path::new("/tmp/full.md"),
            4_000,
        );
        assert!(text.starts_with("[开头已压缩]"));
        assert!(text.contains("最近的内容"));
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
        let path =
            std::env::temp_dir().join(format!("codex-hook-source-{}.txt", std::process::id()));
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
            size: metadata.len(),
        };
        assert!(!pending_sources_changed(&[source.clone()]).expect("unchanged"));
        fs::write(&path, "ab").expect("grow source");
        assert!(pending_sources_changed(&[source]).expect("changed"));
        let _ = fs::remove_file(&path);
    }
}
