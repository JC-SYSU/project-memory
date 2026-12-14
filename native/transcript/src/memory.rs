use super::{
    discover::readonly,
    locate::{codex_meta, Files},
    parse::{self, Message},
    scan::Text,
};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::Value;
use std::{
    collections::HashMap,
    ffi::{c_char, c_void, CStr},
    path::{Path, PathBuf},
};
type R<T> = Result<T, Box<dyn std::error::Error>>;
#[repr(C)]
struct Item {
    id: Text,
    title: Text,
    body: Text,
    status: Text,
    time: f64,
    line: i64,
    user: bool,
    source: bool,
}
type Receive = extern "C" fn(*mut c_void, *const Item) -> bool;
fn run(
    db: &Connection,
    project: &str,
    id: Option<&str>,
    cancel: &impl Fn() -> bool,
    mut emit: impl FnMut(Item) -> bool,
) -> R<()> {
    let text = Text::view;
    let Some(id) = id else {
        let mut stmt=db.prepare("SELECT record_id,title,summary,status,captured_at FROM records WHERE project_id=? ORDER BY julianday(captured_at) DESC,record_id")?;
        let mut rows = stmt.query([project])?;
        while let Some(r) = rows.next()? {
            if cancel() {
                break;
            }
            let get = |i| r.get::<_, Option<String>>(i);
            let Some(id) = get(0)? else { continue };
            let (title, body, status, date) = (
                get(1)?.unwrap_or_default(),
                get(2)?.unwrap_or_default(),
                get(3)?.unwrap_or_default(),
                get(4)?.unwrap_or_default(),
            );
            if !emit(Item {
                id: text(&id),
                title: text(&title),
                body: text(&body),
                status: text(&status),
                time: parse::timestamp(&date),
                line: 0,
                user: false,
                source: false,
            }) {
                break;
            }
        }
        return Ok(());
    };
    let Some((run,sid))=db.query_row("SELECT window_run_id,source_session_id FROM records WHERE record_id=? AND project_id=?",params![id,project],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))).optional()? else{return Ok(())};
    let Ok(Value::Array(key)) = serde_json::from_str(&run) else {
        return Ok(());
    };
    if key.len() != 4 || key[0] != "w01" || key[2] != sid {
        return Ok(());
    }
    let (Some(job), Some(end)) = (key[1].as_str(), key[3].as_i64()) else {
        return Ok(());
    };
    let Some(path)=db.query_row("SELECT capture_path FROM extraction_jobs WHERE job_id=? AND project_id=? AND source_session_id=?",params![job,project,sid],|r|r.get::<_,String>(0)).optional()? else{return Ok(())};
    let root = Path::new(project)
        .canonicalize()?
        .join(".memory-palace/captures");
    let Ok(path) = PathBuf::from(path).canonicalize() else {
        return Ok(());
    };
    if !path.starts_with(root) || !path.is_file() {
        return Ok(());
    }
    let mut stmt=db.prepare("SELECT source_line FROM evidence WHERE record_id=? AND source_session_id=? AND source_line BETWEEN 1 AND ? ORDER BY evidence_index")?;
    let mut rank = HashMap::new();
    for (i, row) in stmt
        .query_map(params![id, sid, end], |r| r.get::<_, i64>(0))?
        .enumerate()
    {
        rank.entry(row?).or_insert(i);
    }
    if rank.is_empty() || codex_meta(&path, cancel).ok().flatten() != Some((sid, project.into())) {
        return Ok(());
    }
    // Fork only the three-row window if a later legacy carrier can replace modern users.
    #[derive(Clone)]
    struct Window<'a> {
        rank: &'a HashMap<i64, usize>,
        best: usize,
        anchor: i64,
        next: bool,
        prior: Option<Message>,
        rows: Vec<Message>,
    }
    impl parse::Aggregate for Window<'_> {
        fn add_ref(&mut self, m: &Message) {
            if let Some(&r) = self.rank.get(&m.line).filter(|r| **r < self.best) {
                self.best = r;
                self.anchor = m.line;
                self.rows.clear();
                self.rows.extend(self.prior.take());
                self.rows.push(m.clone());
                self.next = true;
            } else if self.next {
                self.rows.push(m.clone());
                self.next = false
            }
            self.prior = Some(m.clone());
        }
    }
    let mut window = Window {
        rank: &rank,
        best: usize::MAX,
        anchor: 0,
        next: false,
        prior: None,
        rows: vec![],
    };
    parse::visit(
        Files::Codex(vec![path]),
        cancel,
        Some(&mut window),
        |_| unreachable!(),
    )
    .map_err(|_| "原文不可读")?;
    let anchor = window.anchor;
    for m in window.rows {
        if !emit(Item {
            id: text(""),
            title: text(""),
            body: text(&m.body),
            status: text(""),
            time: m.time,
            line: m.line,
            user: m.user,
            source: m.line == anchor,
        }) {
            break;
        }
    }
    Ok(())
}
#[no_mangle]
unsafe extern "C" fn nt_memory(
    project: *const c_char,
    id: *const u8,
    id_len: usize,
    ctx: *mut c_void,
    cancel: extern "C" fn(*mut c_void) -> bool,
    receive: Receive,
    report: extern "C" fn(*mut c_void, *const u8, usize),
) {
    let op = || -> R<()> {
        let project = CStr::from_ptr(project).to_str()?;
        let id = if id.is_null() {
            None
        } else {
            Some(std::str::from_utf8(std::slice::from_raw_parts(id, id_len))?)
        };
        let path = Path::new(project).join(".memory-palace/memory-palace.sqlite3");
        if id.is_none() && Path::new(project).is_dir() && !path.try_exists()? {
            return Ok(());
        }
        let db = readonly(&path, 5)?;
        run(&db, project, id, &|| cancel(ctx), |item| {
            receive(ctx, &item)
        })
    };
    if let Err(e) = op() {
        let msg = e.to_string();
        report(ctx, msg.as_ptr(), msg.len())
    }
}
