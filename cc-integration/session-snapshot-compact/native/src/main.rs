//! Claude Code `session.compact` snapshot builder.
//!
//! The hooks module in `hooks/register.js` is a thin bridge: it writes the
//! event (session id, trigger, window, messages) into an inbox directory and
//! runs this binary. Everything a compaction needs happens here: rendering the
//! transcript, the fixed 40k-character budget, front truncation, writing the
//! complete snapshot, and the run record.
//!
//! The binary always exits 0 and prints one JSON object: `{ "messages": [...] }`
//! on success, `{ "skip": "..." }` on failure. A skip keeps the conversation as
//! it is; it never falls back to a model summary.

use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

// 50k Claude tokens at the Chinese-dominant lower bound from the conversion
// table: 80k chars / 100k tokens * 50k = 40k chars. A fixed char cap uses the
// densest case so Chinese text cannot exceed 50k tokens; English/code stays
// well under the token budget.
const DEFAULT_MAX_CONTEXT_CHARS: usize = 40_000;
const MAX_CONTEXT_CHARS: usize = 40_000;
const MIN_OVERRIDE_CHARS: usize = 2_000;
const MIN_WINDOW_CHARS: usize = 20_000;
const HEADER_RESERVE: usize = 900;

struct Input {
    session_id: String,
    trigger: String,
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
    let Some(home) = std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).map(PathBuf::from) else {
        emit(json!({"skip":"no home directory"}));
        return;
    };
    let allowed = home.join(".memory-palace-runtime/data/claude-snapshots/.inbox");
    if !home.is_absolute() || inbox.parent() != Some(allowed.as_path()) ||
        !valid_inbox(&inbox) || inbox.is_symlink() || allowed.is_symlink() {
        emit(json!({"skip":"unexpected inbox"}));
        return;
    }
    cleanup_stale_inboxes(&inbox);
    let mut input = match read_input(&inbox) {
        Ok(input) => input,
        Err(error) => {
            let _ = fs::remove_dir_all(&inbox);
            emit(json!({"skip": format!("session-snapshot-compact: {error}")}));
            return;
        }
    };
    let _ = fs::remove_dir_all(&inbox);

    input.home = home;
    match compact(&input, started) {
        Ok(messages) => emit(json!({"messages": messages})),
        Err(error) => emit(json!({"skip": format!("session-snapshot-compact: {error}")})),
    }
}

fn emit(value: Value) {
    println!("{value}");
}

// A run that fails before the builder starts leaves its inbox behind (the
// write side has no delete call). Every later run removes inboxes older than
// an hour, so transcript copies do not accumulate.
fn valid_inbox(path: &Path) -> bool {
    path.file_name().and_then(|s| s.to_str()).and_then(|s| s.split_once('-'))
        .is_some_and(|(time, suffix)| time.len() >= 10 && time.bytes().all(|b| b.is_ascii_digit())
            && !suffix.is_empty() && suffix.bytes().all(|b| b.is_ascii_alphanumeric()))
}

fn cleanup_stale_inboxes(inbox: &Path) {
    let Some(parent) = inbox.parent() else { return };
    let Ok(entries) = fs::read_dir(parent) else { return };
    let now = SystemTime::now();
    for entry in entries.flatten() {
        let path = entry.path();
        if path == inbox || !valid_inbox(&path) || path.is_symlink() {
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
    // The engine passes only the messages added since the previous compaction:
    // earlier history and the injected replacement are not in `e.messages`.
    // Chain the newest stored snapshot in as the history prefix so a second
    // compaction does not drop everything before the previous one.
    let (previous_path, previous) = load_previous_sections(&dir)?;
    let sections = merge_sections(input, previous);
    let full_text = snapshot_text(input, &sections);
    let path = store_snapshot(input, &full_text)?;
    let text = build_replacement(input, &sections, &full_text, &path, budget);
    write_run_record(input, &sections, &full_text, &text, &path, budget, started, previous_path)?;
    Ok(json!([{ "role": "user", "text": text, "toolUses": [] }]))
}

fn snapshot_dir(input: &Input) -> PathBuf {
    input
        .home
        .join(".memory-palace-runtime/data/claude-snapshots")
        .join(sanitize(&input.session_id))
}

// One kept message: deshelled user/assistant text with a stable index.
struct Section {
    index: usize,
    role: String,
    text: String,
}

impl Section {
    fn render(&self) -> String {
        format!("## [{}] {}\n{}", self.index, self.role, self.text)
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
// format and the earlier format that embedded tool calls/results;
// `### tool_use` / `### tool_result` sub-sections are stripped so history from
// an old-format snapshot is deshelled on the way in.
fn parse_snapshot_sections(text: &str) -> Vec<Section> {
    let mut sections = Vec::new();
    let mut current: Option<Section> = None;
    let mut skipping_tools = false;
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
                    number.trim().parse::<usize>().ok().map(|index| Section {
                        index,
                        role: role.trim().to_string(),
                        text: String::new(),
                    })
                });
            continue;
        }
        if line.starts_with("### tool_use") || line.starts_with("### tool_result") {
            skipping_tools = true;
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
        .filter(|section| !section.text.trim().is_empty())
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

fn context_budget(input: &Input) -> usize {
    if let Some(raw) = input.max_chars_override {
        if raw.is_finite() && raw > MIN_OVERRIDE_CHARS as f64 {
            let capped = raw.floor().min(MAX_CONTEXT_CHARS as f64).max(MIN_OVERRIDE_CHARS as f64);
            return capped as usize;
        }
    }
    if let Some(window) = input.window {
        if window.is_finite() && window > 0.0 {
            let scaled = (window * 0.24).floor() as usize;
            return scaled.clamp(MIN_WINDOW_CHARS, MAX_CONTEXT_CHARS);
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
    let text = message.get("text").and_then(Value::as_str)?;
    if text.trim().is_empty() {
        return None;
    }
    // A replacement injected by an earlier compaction of this mod carries the
    // inline snapshot itself. History comes from the snapshot chain, so never
    // reingest it as a normal message.
    let trimmed = text.trim_start();
    if trimmed.starts_with("[SESSION SNAPSHOT") || trimmed.starts_with("[开头已压缩]") {
        return None;
    }
    Some(Section {
        index,
        role: role.to_string(),
        text: text.to_string(),
    })
}

fn build_replacement(input: &Input, merged: &[Section], full_text: &str, path: &Path, budget: usize) -> String {
    let header = vec![
        "[SESSION SNAPSHOT — compaction replacement]".to_string(),
        "No summary was generated. This message replaces the conversation for the next context window."
            .to_string(),
        format!("Session: {}", input.session_id),
        format!("Trigger: {}", input.trigger),
        format!("Messages: {}", merged.len()),
        format!("Full snapshot: {}", path.display()),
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
) -> Result<(), String> {
    let dir = snapshot_dir(input);
    fs::create_dir_all(&dir).map_err(|error| format!("snapshot dir failed: {error}"))?;
    let record = json!({
        "trigger": input.trigger,
        "messages": input.messages.len(),
        "totalSections": sections.len(),
        "previousSnapshot": previous_path.map(|path| path.display().to_string()),
        "snapshotChars": utf16_len(full_text),
        "snapshotLines": full_text.split('\n').count(),
        "budget": budget,
        "paths": [path.display().to_string()],
        "replacementChars": utf16_len(replacement),
        "elapsedMs": started.elapsed().as_millis() as u64,
    });
    let text = serde_json::to_string_pretty(&record).unwrap_or_else(|_| "{}".into());
    let record_path = dir.join("last-compaction.json");
    fs::write(&record_path, format!("{text}\n"))
        .map_err(|error| format!("run record write failed: {error}"))?;
    let _ = set_mode(&record_path, 0o600);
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
    if cleaned.is_empty() || cleaned == "." || cleaned == ".." {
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
    fn budget_uses_fixed_cap_and_window_floor() {
        assert_eq!(context_budget(&input(vec![], None, Some(80_000.0))), 40_000);
        assert_eq!(context_budget(&input(vec![], None, Some(3_000.0))), 3_000);
        assert_eq!(context_budget(&input(vec![], Some(1_000_000.0), None)), 40_000);
        assert_eq!(context_budget(&input(vec![], Some(100_000.0), None)), 24_000);
        assert_eq!(context_budget(&input(vec![], Some(50_000.0), None)), 20_000);
        assert_eq!(context_budget(&input(vec![], None, None)), 40_000);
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
            Section { index: 0, role: "user".into(), text: "原始任务 PROBE_TASK_1".into() },
            Section { index: 1, role: "assistant".into(), text: "第一轮回复".into() },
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
    fn sanitize_replaces_unsafe_characters() {
        assert_eq!(sanitize("a/b:c d"), "a_b_c_d");
        assert_eq!(sanitize(""), "unknown");
    }
}
