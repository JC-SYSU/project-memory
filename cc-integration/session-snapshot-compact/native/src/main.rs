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
    let full_text = snapshot_text(input);
    let path = store_snapshot(input, &full_text)?;
    let text = build_replacement(input, &full_text, &path, budget);
    write_run_record(input, &full_text, &text, &path, budget, started)?;
    Ok(json!([{ "role": "user", "text": text, "toolUses": [] }]))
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

fn snapshot_text(input: &Input) -> String {
    let stamp = now_stamp();
    let mut logical: Vec<String> = snapshot_header(input, &stamp);
    logical.push(String::new());
    for (index, message) in input.messages.iter().enumerate() {
        logical.extend(render_message(message, index));
        logical.push(String::new());
    }
    logical.join("\n")
}

fn snapshot_header(input: &Input, stamp: &str) -> Vec<String> {
    let total_chars: usize = input
        .messages
        .iter()
        .map(|message| message.get("text").and_then(Value::as_str).map(utf16_len).unwrap_or(0))
        .sum();
    vec![
        "# Session snapshot (compaction replacement)".to_string(),
        String::new(),
        format!("- Session: {}", input.session_id),
        format!("- Trigger: {}", input.trigger),
        format!("- Created: {stamp}"),
        format!("- Messages: {}", input.messages.len()),
        format!("- Text characters: {total_chars}"),
        String::new(),
        "This file is the complete transcript snapshot. It replaces the compaction".to_string(),
        "summary; no summary was generated.".to_string(),
    ]
}

fn render_message(message: &Value, index: usize) -> Vec<String> {
    let role = message.get("role").and_then(Value::as_str).unwrap_or("unknown");
    let mut lines = vec![format!("## [{index}] {role}")];
    if let Some(text) = message.get("text").and_then(Value::as_str) {
        if !text.is_empty() {
            lines.push(text.to_string());
        }
    }

    let mut answered: Vec<String> = Vec::new();
    if let Some(uses) = message.get("toolUses").and_then(Value::as_array) {
        for tool_use in uses {
            let name = tool_use.get("tool").and_then(Value::as_str).unwrap_or("tool");
            let id = tool_use.get("tool_use_id").and_then(Value::as_str);
            let suffix = id.map(|id| format!(" ({id})")).unwrap_or_default();
            lines.push(format!("### tool_use {name}{suffix}"));
            lines.push("```json".to_string());
            lines.push(safe_stringify(tool_use.get("input").unwrap_or(&Value::Object(Default::default()))));
            lines.push("```".to_string());
            if let Some(result) = tool_result_text(tool_use) {
                if let Some(id) = id {
                    answered.push(id.to_string());
                }
                let is_error = tool_use.get("isError").and_then(Value::as_bool).unwrap_or(false);
                lines.push(if is_error {
                    "### tool_result (error)".to_string()
                } else {
                    "### tool_result".to_string()
                });
                lines.push(result);
            }
        }
    }

    if let Some(results) = message.get("toolResults").and_then(Value::as_array) {
        for result in results {
            let id = result.get("tool_use_id").and_then(Value::as_str);
            if let Some(id) = id {
                if answered.iter().any(|answered_id| answered_id == id) {
                    continue;
                }
            }
            let id_suffix = id.map(|id| format!(" ({id})")).unwrap_or_default();
            let is_error = result.get("isError").and_then(Value::as_bool).unwrap_or(false);
            let error_suffix = if is_error { " (error)" } else { "" };
            lines.push(format!("### tool_result{id_suffix}{error_suffix}"));
            let text = result
                .get("text")
                .and_then(Value::as_str)
                .map(str::to_string)
                .unwrap_or_else(|| {
                    safe_stringify(result.get("result").unwrap_or(&Value::Null))
                });
            lines.push(text);
        }
    }
    lines
}

fn tool_result_text(tool_use: &Value) -> Option<String> {
    if let Some(text) = tool_use.get("text").and_then(Value::as_str) {
        if !text.is_empty() {
            return Some(text.to_string());
        }
    }
    tool_use.get("result").map(|result| safe_stringify(result))
}

fn safe_stringify(value: &Value) -> String {
    serde_json::to_string_pretty(value).unwrap_or_else(|_| value.to_string())
}

fn build_replacement(input: &Input, full_text: &str, path: &Path, budget: usize) -> String {
    let header = vec![
        "[SESSION SNAPSHOT — compaction replacement]".to_string(),
        "No summary was generated. This message replaces the conversation for the next context window."
            .to_string(),
        format!("Session: {}", input.session_id),
        format!("Trigger: {}", input.trigger),
        format!("Messages: {}", input.messages.len()),
        format!("Full snapshot: {}", path.display()),
    ];
    let head = header.join("\n");
    if utf16_len(full_text) + utf16_len(&head) + 2 <= budget {
        return format!("{head}\n\n{full_text}");
    }

    // Over budget: drop older messages from the front, keep the newest tail,
    // and mark the truncated start. The full file still holds every message.
    let sections: Vec<String> = input
        .messages
        .iter()
        .enumerate()
        .map(|(index, message)| render_message(message, index).join("\n"))
        .collect();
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
    lines.push(format!("Messages: {}", input.messages.len()));
    lines.push(format!("Full snapshot: {}", path.display()));
    format!("{}\n\n{}", lines.join("\n"), blocks.join("\n\n"))
}

fn store_snapshot(input: &Input, full_text: &str) -> Result<PathBuf, String> {
    let stamp = now_stamp();
    let dir = input
        .home
        .join(".memory-palace-runtime/data/claude-snapshots")
        .join(sanitize(&input.session_id));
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
    full_text: &str,
    replacement: &str,
    path: &Path,
    budget: usize,
    started: Instant,
) -> Result<(), String> {
    let dir = input
        .home
        .join(".memory-palace-runtime/data/claude-snapshots")
        .join(sanitize(&input.session_id));
    fs::create_dir_all(&dir).map_err(|error| format!("snapshot dir failed: {error}"))?;
    let record = json!({
        "trigger": input.trigger,
        "messages": input.messages.len(),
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

    #[test]
    fn full_snapshot_fits() {
        let text = build_replacement(
            &input(small_messages(), None, None),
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
        let full = snapshot_text(&input);
        let text = build_replacement(&input, &full, Path::new("/tmp/snapshot.md"), 4_000);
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
    fn tool_calls_and_results_are_rendered() {
        let lines = render_message(&small_messages()[1], 1);
        let text = lines.join("\n");
        assert!(text.contains("## [1] assistant"));
        assert!(text.contains("### tool_use Read (tool-1)"));
        assert!(text.contains("```json"));
        assert!(text.contains("\"file_path\": \"README.md\""));
        assert!(text.contains("### tool_result"));
        assert!(text.contains("README contents"));
    }

    #[test]
    fn chinese_and_emoji_do_not_panic_when_truncated() {
        let mut messages = small_messages();
        messages.push(json!({"role": "user", "text": "中文🙂内容".repeat(2_000), "toolUses": []}));
        let input = input(messages, None, Some(2_500.0));
        let full = snapshot_text(&input);
        let text = build_replacement(&input, &full, Path::new("/tmp/snapshot-😀.md"), 2_500);
        assert!(!text.is_empty());
        assert!(utf16_len(&text) <= 2_500 || text.starts_with("[开头已压缩]"));
    }

    #[test]
    fn sanitize_replaces_unsafe_characters() {
        assert_eq!(sanitize("a/b:c d"), "a_b_c_d");
        assert_eq!(sanitize(""), "unknown");
    }
}
