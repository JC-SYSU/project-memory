use super::{
    locate::{stream, Files},
    Error, Result,
};
use chrono::{DateTime, Datelike, Local, NaiveDate, NaiveDateTime, TimeZone, Timelike};
use regex::Regex;
use serde_json::Value as V;
use std::{borrow::Cow, collections::{HashMap, HashSet}, io::BufRead, sync::LazyLock};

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
    .any(|prefix| visible.starts_with(prefix))
        || [
            "[SESSION SNAPSHOT",
            "[开头已压缩]",
            "[CURRENT SESSION SNAPSHOT",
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
struct Node {
    parent: Option<String>,
    logical_parent: Option<String>,
    order: usize,
    is_boundary: bool,
}

// The active conversation branch: start at the latest `last-prompt.leafUuid`
// and walk `parentUuid` back to the root. A compaction boundary has no
// parentUuid; its `logicalParentUuid` names the previous leaf. When that link
// is missing (Claude Code does not always keep the record), bridge to the
// newest uuid-bearing record before the boundary. A chain that cannot be
// trusted returns None, and the caller keeps every message.
fn active_chain_ids(nodes: &HashMap<String, Node>, leaf: &str) -> Option<HashSet<String>> {
    if !nodes.contains_key(leaf) {
        return None;
    }
    let mut children: HashMap<Option<&str>, Vec<&str>> = HashMap::new();
    for (uuid, node) in nodes {
        children.entry(node.parent.as_deref()).or_default().push(uuid.as_str());
    }
    // The last-prompt record may precede the turn's final records; take the
    // last appended descendant of that leaf.
    let mut best = leaf;
    let mut stack = vec![leaf];
    let mut seen: HashSet<&str> = HashSet::from([leaf]);
    while let Some(current) = stack.pop() {
        if let Some(kids) = children.get(&Some(current)) {
            for kid in kids {
                if !seen.insert(kid) {
                    continue;
                }
                stack.push(kid);
                let kid_order = nodes.get(*kid).map(|node| node.order).unwrap_or(0);
                let best_order = nodes.get(best).map(|node| node.order).unwrap_or(0);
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
        let node = nodes.get(&id)?;
        active.insert(id.clone());
        let parent = node.parent.clone().or_else(|| node.logical_parent.clone());
        match parent {
            Some(parent) if nodes.contains_key(&parent) => current = Some(parent),
            Some(_) if node.is_boundary => {
                let boundary_order = node.order;
                let target = nodes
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
    nodes: &HashMap<String, Node>,
    active: &mut HashSet<String>,
    human_roots: &HashSet<String>,
) {
    let mut root_cache: HashMap<String, Option<String>> = HashMap::new();
    let uuids: Vec<String> = nodes.keys().cloned().collect();
    for uuid in uuids {
        if active.contains(&uuid) {
            continue;
        }
        let mut path = Vec::new();
        let mut current = Some(uuid.clone());
        let mut root: Option<String> = None;
        while let Some(id) = current.take() {
            if let Some(cached) = root_cache.get(&id) {
                root = cached.clone();
                break;
            }
            let Some(node) = nodes.get(&id) else { break };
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
            let mut nodes = HashMap::<String, Node>::new();
            let mut leaf_candidates = Vec::<String>::new();
            let mut pending = Vec::<(Option<String>, Message)>::new();
            let mut human_roots = HashSet::<String>::new();
            let mut order = 0usize;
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
                order += 1;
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
                if r["type"] == "last-prompt" {
                    if let Some(leaf) = r["leafUuid"].as_str() {
                        leaf_candidates.push(leaf.to_string());
                    }
                }
                if let Some(uuid) = r["uuid"].as_str().filter(|u| !u.is_empty()) {
                    nodes.insert(
                        uuid.to_string(),
                        Node {
                            parent: r["parentUuid"]
                                .as_str()
                                .filter(|p| !p.is_empty())
                                .map(str::to_string),
                            logical_parent: r["logicalParentUuid"]
                                .as_str()
                                .filter(|p| !p.is_empty())
                                .map(str::to_string),
                            order,
                            is_boundary: r["type"] == "system"
                                && r["subtype"] == "compact_boundary",
                        },
                    );
                }
                let Some(ts) = r["timestamp"].as_str().filter(|s| !s.is_empty()) else {
                    continue;
                };
                if truth(&r["isSidechain"]) {
                    continue;
                }
                if r["type"] == "assistant" {
                    for s in blocks(&r["message"]["content"], "text") {
                        if let Some(body) = clean(s, false)? {
                            pending.push((
                                r["uuid"].as_str().filter(|u| !u.is_empty()).map(str::to_string),
                                Message {
                                    line: 0,
                                    body,
                                    user: false,
                                    time: clock.stamp(ts)?,
                                    stamp: ts.to_owned(),
                                },
                            ));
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
                    if let Some(id) = r["uuid"].as_str().filter(|u| !u.is_empty()) {
                        human_roots.insert(id.to_string());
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
                        pending.push((
                            r["uuid"].as_str().filter(|u| !u.is_empty()).map(str::to_string),
                            Message {
                                line: 0,
                                body,
                                user: true,
                                time: clock.stamp(ts)?,
                                stamp: ts.to_owned(),
                            },
                        ));
                    }
                }
            }
            // Drop messages on abandoned rewind branches when the active chain can be
            // determined; when it cannot, every message is kept (previous behaviour).
            let leaf = leaf_candidates
                .into_iter()
                .rev()
                .find(|candidate| nodes.contains_key(candidate));
            if let Some(leaf) = leaf {
                if let Some(mut active) = active_chain_ids(&nodes, &leaf) {
                    expand_active_by_human_root(&nodes, &mut active, &human_roots);
                    pending.retain(|(uuid, _)| match uuid {
                        Some(id) => active.contains(id),
                        None => true,
                    });
                }
            }
            for (_, message) in pending {
                emit(message)?;
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{clean, snapshot, Files};
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    fn bodies(lines: &[&str]) -> Vec<String> {
        let dir = std::env::temp_dir().join(format!(
            "native-parse-test-{}-{}",
            std::process::id(),
            SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("session.jsonl");
        std::fs::write(&path, format!("{}\n", lines.join("\n"))).unwrap();
        let mut out = Vec::new();
        if snapshot(Files::Claude(path.clone()), &|| false, None, |m| {
            out.push(m.body);
            Ok(())
        })
        .is_err()
        {
            panic!("snapshot failed");
        }
        let _ = std::fs::remove_dir_all(&dir);
        out
    }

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

    #[test]
    fn drops_compaction_injection_markers_for_both_roles() {
        for marker in [
            "[SESSION SNAPSHOT — compaction replacement]\n旧快照",
            "[开头已压缩]\n快照超过内联预算",
            "[CURRENT SESSION SNAPSHOT — compaction replacement]\n旧快照",
        ] {
            assert_eq!(clean(marker, true).ok().flatten(), None);
            assert_eq!(clean(marker, false).ok().flatten(), None);
        }
        assert_eq!(
            clean("正文里提到 [开头已压缩] 但不以它开头", true).ok().flatten().as_deref(),
            Some("正文里提到 [开头已压缩] 但不以它开头")
        );
    }

    #[test]
    fn rewind_branch_messages_are_filtered() {
        let lines = [
            r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:01Z","message":{"content":"第一问"}}"#,
            r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","timestamp":"2026-01-01T00:00:02Z","message":{"content":[{"type":"text","text":"回答A"}]}}"#,
            r#"{"uuid":"u2","parentUuid":"a1","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:03Z","message":{"content":"分支一问题"}}"#,
            r#"{"uuid":"a2","parentUuid":"u2","type":"assistant","timestamp":"2026-01-01T00:00:04Z","message":{"content":[{"type":"text","text":"分支一回答 ABANDONED"}]}}"#,
            r#"{"uuid":"u2b","parentUuid":"a1","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:05Z","message":{"content":"分支二问题"}}"#,
            r#"{"uuid":"a2b","parentUuid":"u2b","type":"assistant","timestamp":"2026-01-01T00:00:06Z","message":{"content":[{"type":"text","text":"分支二回答"}]}}"#,
            r#"{"type":"last-prompt","leafUuid":"a2b","lastPrompt":"x"}"#,
        ];
        assert_eq!(bodies(&lines), vec!["第一问", "回答A", "分支二问题", "分支二回答"]);
    }

    #[test]
    fn missing_logical_parent_bridges_before_boundary() {
        let lines = [
            r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:01Z","message":{"content":"段一问题"}}"#,
            r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","timestamp":"2026-01-01T00:00:02Z","message":{"content":[{"type":"text","text":"段一回答"}]}}"#,
            r#"{"uuid":"cb1","type":"system","subtype":"compact_boundary","parentUuid":null,"logicalParentUuid":"missing-uuid","timestamp":"2026-01-01T00:00:03Z"}"#,
            r#"{"uuid":"r1","parentUuid":"cb1","type":"user","timestamp":"2026-01-01T00:00:04Z","message":{"content":"[开头已压缩]\n旧快照"}}"#,
            r#"{"uuid":"a2","parentUuid":"r1","type":"assistant","timestamp":"2026-01-01T00:00:05Z","message":{"content":[{"type":"text","text":"段二回答"}]}}"#,
            r#"{"type":"last-prompt","leafUuid":"a2","lastPrompt":"x"}"#,
        ];
        assert_eq!(bodies(&lines), vec!["段一问题", "段一回答", "段二回答"]);
    }

    #[test]
    fn untrustworthy_chain_keeps_all_messages() {
        let no_leaf = [
            r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:01Z","message":{"content":"甲"}}"#,
            r#"{"uuid":"a1","parentUuid":"u1","type":"assistant","timestamp":"2026-01-01T00:00:02Z","message":{"content":[{"type":"text","text":"乙"}]}}"#,
        ];
        assert_eq!(bodies(&no_leaf), vec!["甲", "乙"]);
        let broken = [
            r#"{"uuid":"u1","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:01Z","message":{"content":"甲"}}"#,
            r#"{"uuid":"u2","parentUuid":"ghost","type":"user","origin":{"kind":"human"},"timestamp":"2026-01-01T00:00:02Z","message":{"content":"丙"}}"#,
            r#"{"uuid":"a2","parentUuid":"u2","type":"assistant","timestamp":"2026-01-01T00:00:03Z","message":{"content":[{"type":"text","text":"丁"}]}}"#,
            r#"{"type":"last-prompt","leafUuid":"a2","lastPrompt":"x"}"#,
        ];
        assert_eq!(bodies(&broken), vec!["甲", "丙", "丁"]);
    }
}
