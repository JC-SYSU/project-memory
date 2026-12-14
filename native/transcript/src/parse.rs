use super::{
    locate::{stream, Files},
    Error, Result,
};
use chrono::{DateTime, Datelike, Local, NaiveDate, NaiveDateTime, TimeZone, Timelike};
use regex::Regex;
use serde_json::Value as V;
use std::{borrow::Cow, collections::HashMap, io::BufRead, sync::LazyLock};

pub(super) fn ws(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}
fn trim(s: &str) -> &str {
    s.trim_matches(ws)
}
fn truth(v: &V) -> bool {
    match v {
        V::Null => false,
        V::Bool(b) => *b,
        V::String(s) => !s.is_empty(),
        V::Number(n) => n.as_f64() != Some(0.0),
        V::Array(a) => !a.is_empty(),
        V::Object(o) => !o.is_empty(),
    }
}
fn starts(s: &str, tags: &[&str]) -> bool {
    tags.iter().any(|p| s.starts_with(p))
}
static REQUEST: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?m)^## My request(?: for Codex)?:[ \t]*\n?").unwrap());
static XML: LazyLock<Regex> = LazyLock::new(|| {
    let tags = [
        "image",
        "appshot",
        "in-app-browser-context",
        "environment_context",
        "turn_aborted",
        "system-reminder",
    ];
    // Expand the Python pattern's backreference with one alternative per known tag.
    let blocks = tags
        .iter()
        .map(|t| format!(r"<{t}\b[^>]*>.*?</{t}>"))
        .collect::<Vec<_>>()
        .join("|");
    Regex::new(&format!(
        r"(?s){blocks}|<(?:{})\b[^>]*/>|</?image\b[^>]*>",
        tags.join("|")
    ))
    .unwrap()
});
static URI: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)data:([a-zİı]+/[a-zİı0-9.+-]+);base64,[A-Za-zİı0-9+/=]{16,}").unwrap()
});
static BASE64: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"[A-Za-z0-9+/]{1000,}={0,2}").unwrap());
fn clean(mut s: &str, user: bool) -> Result<Option<String>> {
    if user {
        let head = s.trim_start_matches(ws);
        if starts(
            head,
            &[
                "<codex_internal_context",
                "The following is the Codex agent history",
            ],
        ) {
            return Ok(None);
        }
        if starts(
            head,
            &[
                "# Files mentioned by the user:",
                "# Applications mentioned by the user:",
                "# Images mentioned by the user:",
                "# URLs mentioned by the user:",
            ],
        ) {
            if let Some(m) = REQUEST.find(s) {
                s = &s[m.end()..]
            } else {
                return Ok(None);
            }
        }
    }
    let mut text = if s.contains('<') {
        XML.replace_all(s, "")
    } else {
        Cow::Borrowed(s)
    };
    if text.contains(';') {
        if let Cow::Owned(changed) = URI.replace_all(&text, "[${1} base64 已省略]") {
            text = Cow::Owned(changed)
        }
    }
    if text.len() >= 1000 {
        if let Cow::Owned(changed) = BASE64.replace_all(&text, "[base64 已省略]") {
            text = Cow::Owned(changed)
        }
    }
    let visible = trim(&text);
    let control_only = [
        "<command-name>",
        "<command-message>",
        "<local-command-caveat>",
        "<local-command-stdout>",
        "<bash-input>",
    ]
    .iter()
    .any(|prefix| visible.starts_with(prefix));
    Ok((!visible.is_empty() && !control_only).then(|| text.into_owned()))
}
fn blocks<'a>(v: &'a V, kind: &'a str) -> impl Iterator<Item = &'a str> {
    v.as_array()
        .into_iter()
        .flatten()
        .filter(move |b| b["type"] == kind)
        .filter_map(|b| b["text"].as_str())
}
fn json_error(line: &str, e: serde_json::Error) -> Error {
    let raw = e.to_string();
    let reason = raw.split(" at line ").next().unwrap_or(&raw);
    let byte = if e.is_eof() {
        line.len()
    } else {
        e.column().saturating_sub(1).min(line.len())
    };
    let pos = line.as_bytes()[..byte]
        .iter()
        .filter(|b| **b & 0xc0 != 0x80)
        .count();
    let prefix = line.get(..byte).unwrap_or("");
    let col = prefix.rsplit('\n').next().unwrap_or("").chars().count() + 1;
    let desc = if reason.contains("key must be a string")
        || reason.contains("parsing an object") && prefix.trim_end().ends_with(['{', ','])
    {
        "Expecting property name enclosed in double quotes"
    } else if reason.contains("colon") {
        "Expecting ':' delimiter"
    } else if reason.contains("expected `,`") {
        "Expecting ',' delimiter"
    } else if reason.contains("trailing characters") {
        "Extra data"
    } else {
        "Expecting value"
    };
    Error::Detail(format!(
        "{desc}: line {} column {col} (char {pos})",
        prefix.bytes().filter(|b| *b == b'\n').count() + 1
    ))
}
pub(super) fn timestamp(s: &str) -> f64 {
    if let Ok(dt) = DateTime::parse_from_rfc3339(s) {
        return if dt.year() > 0 && dt.nanosecond() < 1_000_000_000 {
            dt.timestamp_micros() as f64 / 1e6
        } else {
            0.
        };
    }
    // datetime.fromisoformat also accepts basic dates, week dates, local
    // wall time and a single Unicode separator. Invalid input maps to zero.
    let date_form = ["%Y-%m-%d", "%Y%m%d", "%G-W%V-%u", "%GW%V%u"];
    for n in [10, 8, 7] {
        let Some(date) = s.get(..n) else { continue };
        let week = if date.len() == 8 && date.as_bytes().get(5) == Some(&b'W') {
            NaiveDate::parse_from_str(&format!("{date}-1"), "%G-W%V-%u").ok()
        } else if date.len() == 7 && date.as_bytes().get(4) == Some(&b'W') {
            NaiveDate::parse_from_str(&format!("{date}1"), "%GW%V%u").ok()
        } else {
            None
        };
        let Some(day) = date_form
            .iter()
            .find_map(|f| NaiveDate::parse_from_str(date, f).ok())
            .or(week)
        else {
            continue;
        };
        if day.year() < 1 {
            return 0.;
        }
        let rest = &s[n..];
        let tail = rest.chars().next().map_or("", |c| &rest[c.len_utf8()..]);
        if !rest.is_empty() && tail.is_empty() {
            return 0.;
        }
        let sep = tail.find(['+', '-', 'Z']).unwrap_or(tail.len());
        let (wall, zone) = tail.split_at(sep);
        fn seconds(v: &str) -> Option<i64> {
            let (t, frac) = v.split_once(['.', ',']).unwrap_or((v, ""));
            if t.contains(':') && !t.split(':').all(|v| v.len() == 2) {
                return None;
            }
            if (v.contains('.') || v.contains(',')) && frac.is_empty() {
                return None;
            }
            let digits = t.replace(':', "");
            if ![2, 4, 6].contains(&digits.len())
                || !digits.bytes().all(|x| x.is_ascii_digit())
                || !frac.bytes().all(|x| x.is_ascii_digit())
            {
                return None;
            }
            let h: i64 = digits[..2].parse().ok()?;
            let m: i64 = digits.get(2..4).unwrap_or("0").parse().ok()?;
            let sec: i64 = digits.get(4..6).unwrap_or("0").parse().ok()?;
            if h > 23 || m > 59 || sec > 59 {
                return None;
            }
            let us = frac
                .bytes()
                .take(6)
                .enumerate()
                .map(|(i, b)| (b - b'0') as i64 * 10i64.pow(5 - i as u32))
                .sum::<i64>();
            Some((h * 3600 + m * 60 + sec) * 1_000_000 + us)
        }
        let value = if rest.is_empty() {
            0
        } else if let Some(v) = seconds(wall) {
            v
        } else {
            return 0.;
        };
        let dt: NaiveDateTime =
            day.and_hms_opt(0, 0, 0).unwrap() + chrono::Duration::microseconds(value);
        if zone.is_empty() {
            return Local.from_local_datetime(&dt).earliest().map_or_else(
                || {
                    // A nonexistent spring-forward time uses the pre-transition offset (fold=0).
                    Local
                        .from_local_datetime(&(dt - chrono::Duration::hours(3)))
                        .earliest()
                        .map_or(0., |x| (x.timestamp_micros() + 10_800_000_000) as f64 / 1e6)
                },
                |x| x.timestamp_micros() as f64 / 1e6,
            );
        }
        let offset = if zone == "Z" {
            0
        } else if let Some(v) = seconds(&zone[1..]) {
            if zone.starts_with('-') {
                -v
            } else if zone.starts_with('+') {
                v
            } else {
                return 0.;
            }
        } else {
            return 0.;
        };
        return (dt.and_utc().timestamp_micros() - offset) as f64 / 1e6;
    }
    0.
}
struct Clock {
    last: String,
    time: f64,
}
impl Clock {
    fn stamp(&mut self, s: &str) -> Result<f64> {
        if self.last == s {
            return Ok(self.time);
        }
        self.time = timestamp(s);
        self.last.clear();
        self.last.push_str(s);
        Ok(self.time)
    }
}
#[derive(Clone)]
pub struct Message {
    pub line: i64,
    pub body: String,
    pub user: bool,
    pub time: f64,
    pub stamp: String,
}
#[derive(Clone, Default)]
pub(super) struct Summary {
    title: String,
    user: bool,
    latest: f64,
    count: i64,
}
pub(super) trait Aggregate: Clone {
    fn add_ref(&mut self, m: &Message);
}
impl Aggregate for Summary {
    fn add_ref(&mut self, m: &Message) {
        if self.count == 0 || (!self.user && m.user) {
            let mut chars = m
                .body
                .split(ws)
                .filter(|w| !w.is_empty())
                .enumerate()
                .flat_map(|(i, w)| (i > 0).then_some(' ').into_iter().chain(w.chars()));
            self.title = chars.by_ref().take(60).collect();
            if chars.next().is_some() {
                self.title.push('…')
            }
            self.user = m.user;
        }
        self.count += 1;
        self.latest = m.time;
    }
}
impl Summary {
    pub(super) fn finish(self) -> (String, f64, i64) {
        (self.title, self.latest, self.count)
    }
}
pub(super) fn visit<A: Aggregate>(
    files: Files,
    cancel: &impl Fn() -> bool,
    summary: Option<&mut A>,
    emit: impl FnMut(Message) -> Result<()>,
) -> Result<()> {
    visit_mode(files, cancel, summary, emit, false, None)
}
// A shared snapshot certifies the entire source, including the final line.
pub(super) fn snapshot(
    files: Files,
    cancel: &impl Fn() -> bool,
    fork: Option<(i64, Option<&str>)>,
    emit: impl FnMut(Message) -> Result<()>,
) -> Result<()> {
    visit_mode::<Summary>(files, cancel, None, emit, true, fork)
}
// Match the existing Codex fork registry semantics. Normal sessions have
// no registry entry and continue to parse in one pass.
fn resumed_after_fork(path: &std::path::Path, cutoff: i64, at: &str, cancel: &impl Fn() -> bool) -> Result<bool> {
    for line in stream(path)?.lines() {
        if cancel() { return Err(Error::Cancelled); }
        let line = line?;
        if let Ok(v) = serde_json::from_str::<V>(&line) {
            if v["type"] == "event_msg" && v["payload"]["type"] == "task_started"
                && v["ordinal"].as_i64().is_some_and(|o| o >= cutoff)
                && v["timestamp"].as_str().is_some_and(|t| t > at) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}
fn visit_mode<A: Aggregate>(
    files: Files,
    cancel: &impl Fn() -> bool,
    mut summary: Option<&mut A>,
    mut emit: impl FnMut(Message) -> Result<()>,
    strict: bool,
    fork: Option<(i64, Option<&str>)>,
) -> Result<()> {
    let mut clock = Clock {
        last: String::new(),
        time: 0.0,
    };
    match files {
        Files::Codex(paths) => {
            for path in paths {
                let fork_cutoff = match fork {
                    Some((ordinal, Some(at))) if resumed_after_fork(&path, ordinal, at, cancel)? => None,
                    Some((ordinal, _)) => Some(ordinal),
                    None => None,
                };
                let mut line_number = 0;
                let mut legacy = false;
                // A late legacy carrier discards modern users in this segment.
                // For a summary fork only the bounded aggregate, never retain all bodies.
                let mut without_modern: Option<A> = None;
                let mut deferred = Vec::<(bool, Message)>::new();
                let mut f = stream(&path)?;
                let mut line = String::new();
                loop {
                    if cancel() {
                        return Err(Error::Cancelled);
                    }
                    line.clear();
                    if f.read_line(&mut line)? == 0 {
                        break;
                    }
                    line_number += 1;
                    if strict && !line.ends_with('\n') && !line.trim().is_empty() {
                        return Err(Error::Detail("partial_tail".into()));
                    }
                    if trim(&line).is_empty() {
                        continue;
                    }
                    let r: V = serde_json::from_str(&line).map_err(|e| {
                        if strict && e.is_eof() && !line.ends_with('\n') {
                            Error::Detail("partial_tail".into())
                        } else { json_error(&line, e) }
                    })?;
                    let p = &r["payload"];
                    let old = r["type"] == "event_msg" && p["type"] == "user_message";
                    if old && !legacy {
                        legacy = true;
                        if let (Some(state), Some(prior)) =
                            (summary.as_deref_mut(), without_modern.take())
                        {
                            *state = prior;
                        }
                        for (modern, m) in deferred.drain(..) {
                            if !modern {
                                emit(m)?
                            }
                        }
                    }
                    if strict && (r["active"] == false || fork_cutoff.zip(r["ordinal"].as_i64())
                        .is_some_and(|(cutoff, ordinal)| ordinal >= cutoff)) {
                        continue;
                    }
                    let Some(ts) = r["timestamp"].as_str() else {
                        continue;
                    };
                    let (user, modern, body) = if old {
                        let Some(s) = p["message"].as_str() else {
                            continue;
                        };
                        (true, false, Cow::Borrowed(s))
                    } else if !legacy
                        && r["type"] == "event_msg"
                        && p["type"] == "item_completed"
                        && p["item"]["type"] == "UserMessage"
                    {
                        (
                            true,
                            true,
                            Cow::Owned(
                                blocks(&p["item"]["content"], "text")
                                    .filter(|s| {
                                        !trim(s).is_empty()
                                            && !s
                                                .trim_start_matches(ws)
                                                .starts_with("<in-app-browser-context")
                                    })
                                    .collect::<Vec<_>>()
                                    .join("\n"),
                            ),
                        )
                    } else if r["type"] == "response_item"
                        && p["type"] == "message"
                        && p["role"] == "assistant"
                    {
                        (
                            false,
                            false,
                            Cow::Owned(
                                blocks(&p["content"], "output_text")
                                    .filter(|s| !s.is_empty())
                                    .collect::<Vec<_>>()
                                    .join("\n"),
                            ),
                        )
                    } else {
                        continue;
                    };
                    if let Some(body) = clean(&body, user)? {
                        let msg = Message {
                            line: line_number,
                            body,
                            user,
                            time: clock.stamp(ts)?,
                            stamp: ts.to_owned(),
                        };
                        if let Some(state) = summary.as_deref_mut() {
                            if modern && without_modern.is_none() {
                                without_modern = Some(state.clone())
                            }
                            if !modern {
                                if let Some(prior) = &mut without_modern {
                                    // First possible title in the fork is bounded too.
                                    prior.add_ref(&msg);
                                }
                            }
                            state.add_ref(&msg);
                        } else if modern || !deferred.is_empty() {
                            deferred.push((modern, msg))
                        } else {
                            emit(msg)?
                        }
                    }
                }
                for (_, m) in deferred {
                    emit(m)?
                }
            }
        }
        Files::Claude(path) => {
            let mut emit = |m: Message| {
                if let Some(state) = summary.as_deref_mut() {
                    state.add_ref(&m);
                    Ok(())
                } else {
                    emit(m)
                }
            };
            let mut queued = HashMap::<String, usize>::new();
            let mut f = stream(&path)?;
            let mut buf = Vec::new();
            let mut bad_tail = false;
            loop {
                if cancel() {
                    return Err(Error::Cancelled);
                }
                buf.clear();
                if f.read_until(b'\n', &mut buf)? == 0 {
                    break;
                }
                if strict && !buf.ends_with(b"\n") && !buf.iter().all(u8::is_ascii_whitespace) {
                    return Err(Error::Detail("partial_tail".into()));
                }
                let line = String::from_utf8_lossy(&buf);
                if trim(&line).is_empty() {
                    continue;
                }
                if bad_tail {
                    return Err(Error::Detail("malformed_line".into()));
                }
                let r: V = match serde_json::from_str(&line) {
                    Ok(v) => v,
                    Err(e) => {
                        if strict {
                            return Err(Error::Detail(if e.is_eof() && !buf.ends_with(b"\n") {
                                "partial_tail".into()
                            } else { "malformed_line".into() }));
                        }
                        bad_tail = true;
                        continue;
                    }
                };
                let Some(ts) = r["timestamp"].as_str().filter(|s| !s.is_empty()) else {
                    continue;
                };
                if truth(&r["isSidechain"]) {
                    continue;
                }
                if r["type"] == "assistant" {
                    for s in blocks(&r["message"]["content"], "text") {
                        if let Some(body) = clean(s, false)? {
                            emit(Message {
                                line: 0,
                                body,
                                user: false,
                                time: clock.stamp(ts)?,
                            stamp: ts.to_owned(),
                            })?
                        }
                    }
                } else {
                    let attachment = r["type"] == "attachment";
                    let body = if attachment {
                        let a = &r["attachment"];
                        if a["type"] != "queued_command" || a["commandMode"] != "prompt" {
                            continue;
                        }
                        let Some(s) = a["prompt"].as_str() else {
                            continue;
                        };
                        Cow::Borrowed(s)
                    } else if r["type"] == "user"
                        && !truth(&r["isMeta"])
                        && r["origin"]["kind"] == "human"
                    {
                        let v = &r["message"]["content"];
                        v.as_str().map(Cow::Borrowed).unwrap_or_else(|| {
                            Cow::Owned(
                                blocks(v, "text")
                                    .filter(|s| !trim(s).is_empty())
                                    .collect::<Vec<_>>()
                                    .join("\n"),
                            )
                        })
                    } else {
                        continue;
                    };
                    let key = trim(&body);
                    if key.is_empty()
                        || starts(
                            key,
                            &[
                                "<command-name>",
                                "<command-message>",
                                "<local-command-caveat>",
                                "<local-command-stdout>",
                                "<bash-input>",
                            ],
                        )
                    {
                        continue;
                    }
                    if attachment {
                        *queued.entry(key.into()).or_default() += 1
                    } else if let Some(n) = queued.get_mut(key) {
                        *n -= 1;
                        if *n == 0 {
                            queued.remove(key);
                        }
                        continue;
                    }
                    if let Some(body) = clean(&body, true)? {
                        emit(Message {
                            line: 0,
                            body,
                            user: true,
                            time: clock.stamp(ts)?,
                            stamp: ts.to_owned(),
                        })?
                    }
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::clean;

    #[test]
    fn strips_known_protocol_wrappers_for_both_roles() {
        assert_eq!(clean("before<system-reminder>noise</system-reminder>after", false).ok().flatten().as_deref(), Some("beforeafter"));
        assert_eq!(clean("<image>payload</image>", false).ok().flatten(), None);
        assert_eq!(clean("\n  OK  \n", true).ok().flatten().as_deref(), Some("\n  OK  \n"));
    }

    #[test]
    fn drops_pure_claude_control_messages_but_keeps_prose() {
        assert_eq!(clean("<command-name>clear</command-name>", false).ok().flatten(), None);
        assert_eq!(clean("The command completed successfully.", false).ok().flatten().as_deref(), Some("The command completed successfully."));
    }
}
