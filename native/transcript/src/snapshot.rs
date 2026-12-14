// One WAL transaction publishes a complete snapshot revision. Source loss
// changes availability metadata while retaining the last committed body.
use crate::platform::MetadataExt;
use crate::{
    discover::readonly,
    locate::{self, codex_catalogue_meta, Files},
    parse::{self, Aggregate},
    Error,
};
use rusqlite::{params, Connection, OptionalExtension};
use std::{
    fs::{self, File, OpenOptions},

    path::{Path, PathBuf},
};
pub(super) type R<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;
pub(super) const NAME: &str = "snapshot-v1.sqlite";
pub(super) const RULES: i64 = 4; // bump when visible-message admission or timestamp semantics change
pub(super) fn open(dir: &Path) -> R<Connection> {
    let file = dir.join(NAME);
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.create(true).write(true).truncate(false).open(&file)?;
    let c = Connection::open(file)?;
    c.busy_timeout(std::time::Duration::from_secs(30))?;
    // Switching a brand-new DB to WAL can bypass SQLite's busy handler.
    // Retry that transition only; subsequent writes use SQLite's timeout.
    let until = std::time::Instant::now() + std::time::Duration::from_secs(2);
    loop {
        match c.pragma_update(None, "journal_mode", "WAL") {
            Ok(()) => break,
            Err(e)
                if e.sqlite_error_code() == Some(rusqlite::ErrorCode::DatabaseBusy)
                    && std::time::Instant::now() < until =>
            {
                std::thread::sleep(std::time::Duration::from_millis(20))
            }
            Err(e) => return Err(e.into()),
        }
    }
    c.execute_batch("PRAGMA secure_delete=ON;
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS snapshot_status(path TEXT,id TEXT,client TEXT,state TEXT NOT NULL,error TEXT,checked_at REAL NOT NULL,PRIMARY KEY(path,id,client));
        CREATE TABLE IF NOT EXISTS snapshot_refresh(path TEXT PRIMARY KEY,epoch INTEGER NOT NULL,status TEXT NOT NULL,checked_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS snapshot_notification(epoch INTEGER PRIMARY KEY CHECK(epoch >= 0));
        INSERT INTO snapshot_notification SELECT 0 WHERE NOT EXISTS(SELECT 1 FROM snapshot_notification);

        CREATE TABLE IF NOT EXISTS epoch(n INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS catalogue_project(path TEXT PRIMARY KEY, time REAL,count INTEGER);
        CREATE TABLE IF NOT EXISTS catalogue_session(path TEXT,id TEXT,client TEXT,title TEXT,time REAL,count INTEGER,available INTEGER,PRIMARY KEY(path,id,client));
        CREATE TABLE IF NOT EXISTS bodies(path TEXT,id TEXT,client TEXT,manifest TEXT,rules INTEGER,title TEXT,time REAL,count INTEGER,revision INTEGER,PRIMARY KEY(path,id,client));
        CREATE TABLE IF NOT EXISTS messages(path TEXT,id TEXT,client TEXT,ord INTEGER,body TEXT,user INTEGER,time REAL,PRIMARY KEY(path,id,client,ord)) WITHOUT ROWID;
        CREATE TEMP TABLE seen(path TEXT,id TEXT,client TEXT,PRIMARY KEY(path,id,client));")?;
    let has_title: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM pragma_table_info('bodies') WHERE name='palace_title')",
        [],
        |r| r.get(0),
    )?;
    if !has_title {
        c.execute("ALTER TABLE bodies ADD COLUMN palace_title TEXT", [])?;
    }
    let has_stamp: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM pragma_table_info('messages') WHERE name='stamp')",
        [],
        |r| r.get(0),
    )?;
    if !has_stamp {
        c.execute("ALTER TABLE messages ADD COLUMN stamp TEXT", [])?;
    }
    let has_manifest: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM pragma_table_info('snapshot_status') WHERE name='manifest')",
        [],
        |r| r.get(0),
    )?;
    if !has_manifest {
        c.execute("ALTER TABLE snapshot_status ADD COLUMN manifest TEXT", [])?;
    }
    c.execute(
        "INSERT INTO epoch SELECT 0 WHERE NOT EXISTS(SELECT 1 FROM epoch)",
        [],
    )?;
    c.execute_batch("COMMIT")?;
    Ok(c)
}
type Source = (PathBuf, u64, u64, i64, i64, i64, i64, u64);
fn meta(p: &Path, m: &fs::Metadata) -> Source {
    (
        p.into(),
        m.dev(),
        m.ino(),
        m.mtime(),
        m.mtime_nsec(),
        m.ctime(),
        m.ctime_nsec(),
        m.len(),
    )
}
fn fork_registry(project: &str, id: &str, client: &str) -> Option<PathBuf> {
    if client != "codex" || !crate::discover::uuid(id) {
        return None;
    }
    Some(
        Path::new(project)
            .join(".memory-palace/forks")
            .join(format!("{id}.json")),
    )
}

fn fork_edge(path: Option<&Path>) -> Option<(i64, Option<String>)> {
    let raw = fs::read(path?).ok()?;
    let registry: serde_json::Value = serde_json::from_slice(&raw).ok()?;
    let latest = registry["children"]
        .as_array()?
        .iter()
        .filter_map(|entry| {
            Some((
                entry["fork_ordinal"].as_i64()?,
                entry["forked_at"].as_str().unwrap_or(""),
                entry["child_session_id"].as_str().unwrap_or(""),
            ))
        })
        .max()?;
    Some((
        latest.0,
        (!latest.1.is_empty()).then(|| latest.1.to_owned()),
    ))
}

fn manifest(paths: &[PathBuf], fork: Option<&Path>) -> R<String> {
    let mut v = paths
        .iter()
        .map(|p| fs::metadata(p).map(|m| meta(p, &m)))
        .collect::<std::io::Result<Vec<_>>>()?;
    if let Some(path) = fork {
        match fs::metadata(path) {
            Ok(m) => v.push(meta(path, &m)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    Ok(serde_json::to_string(&v)?)
}
fn is_transcript(path: &Path) -> bool {
    path.extension()
        .is_some_and(|ext| ext == "jsonl" || ext == "zst")
}
pub(super) enum BodyRead {
    Ready(String, f64, i64),
    ChangedDuringRead,
    Unavailable,
}
pub(super) fn body(
    home: &Path,
    c: &Connection,
    p: &str,
    id: &str,
    client: &str,
    files: &[PathBuf],
    generation: i64,
    cancel: &impl Fn() -> bool,
) -> R<BodyRead> {
    let fork = fork_registry(p, id, client);
    let sig = match manifest(files, fork.as_deref()) {
        Ok(sig) => sig,
        Err(e) => {
            status(c, p, id, client, "unavailable", Some(&e.to_string()))?;
            return Ok(BodyRead::Unavailable);
        }
    };
    c.execute("INSERT INTO seen VALUES(?,?,?)", params![p, id, client])?;
    status(c, p, id, client, "checking", None)?;
    c.execute(
        "UPDATE snapshot_status SET manifest=? WHERE path=? AND id=? AND client=?",
        params![sig, p, id, client],
    )?;
    let prior = c
        .query_row(
            "SELECT manifest,rules,title,time,count FROM bodies WHERE path=? AND id=? AND client=?",
            params![p, id, client],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, f64>(3)?,
                    r.get::<_, i64>(4)?,
                ))
            },
        )
        .optional()?;
    if let Some((old, rules, title, time, count)) = &prior {
        if old == &sig && *rules == RULES {
            status(c, p, id, client, "ready", None)?;
            return Ok(BodyRead::Ready(title.clone(), *time, *count));
        }
    }
    // Discovery and parsing open the source separately. Certify ownership against
    // the same manifest that will be checked again after parsing.
    for file in files {
        match source_owner(file, client, cancel) {
            Some((found_id, found_project, false)) if found_id == id && crate::platform::same_project(&found_project, p) => (),
            Some(_) => {
                status(
                    c,
                    p,
                    id,
                    client,
                    "source_changed",
                    Some("source_identity_changed"),
                )?;
                return Ok(BodyRead::ChangedDuringRead);
            }
            None => {
                let state = if File::open(file)
                    .is_err_and(|e| e.kind() == std::io::ErrorKind::PermissionDenied)
                {
                    "permission_denied"
                } else {
                    "parse_failed"
                };
                status(c, p, id, client, state, None)?;
                return Ok(BodyRead::Unavailable);
            }
        }
    }
    if manifest(files, fork.as_deref()).ok().as_ref() != Some(&sig) {
        status(c, p, id, client, "source_changed", None)?;
        return Ok(BodyRead::ChangedDuringRead);
    }
    if let Some((old, ..)) = prior {
        // Discovery cannot identify an unreadable segment from its metadata.
        // Never replace a complete manifest with the readable subset.
        fn segment(p: &Path) -> Option<&str> {
            p.file_name()
                .and_then(|s| s.to_str())
                .map(|s| s.strip_suffix(".zst").unwrap_or(s))
        }
        for (path, ..) in serde_json::from_str::<Vec<Source>>(&old)? {
            if is_transcript(&path) && !files.contains(&path) && in_scope(home, client, &path) {
                match File::open(&path) {
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                        if !files.iter().any(|p| segment(p) == segment(&path)) {
                            status(c, p, id, client, "missing", Some("source_segment_missing"))?;
                            return Ok(BodyRead::Unavailable);
                        }
                    }
                    Err(_) => {
                        status(c, p, id, client, "permission_denied", None)?;
                        return Ok(BodyRead::Unavailable);
                    }
                    Ok(_) if files.iter().any(|f| segment(f) == segment(&path)) => (),
                    Ok(_) => match source_owner(&path, client, cancel) {
                        Some((other_id, other_project, false))
                            if other_id == id && crate::platform::same_project(&other_project, p) =>
                        {
                            ()
                        }
                        Some(_) => {
                            status(
                                c,
                                p,
                                id,
                                client,
                                "missing",
                                Some("source_segment_reassigned"),
                            )?;
                            return Ok(BodyRead::Unavailable);
                        }
                        None => {
                            status(c, p, id, client, "parse_failed", None)?;
                            return Ok(BodyRead::Unavailable);
                        }
                    },
                }
            }
        }
    }
    c.execute_batch("SAVEPOINT transcript")?;
    c.execute(
        "DELETE FROM messages WHERE path=? AND id=? AND client=?",
        params![p, id, client],
    )?;
    let src = if client == "codex" {
        Files::Codex(files.into())
    } else {
        Files::Claude(files[0].clone())
    };
    let mut insert = c.prepare(
        "INSERT INTO messages(path,id,client,ord,body,user,time,stamp) VALUES(?,?,?,?,?,?,?,?)",
    )?;
    let mut summary = parse::Summary::default();
    let mut ord = 0i64;
    let mut storage = None;
    let edge = fork_edge(fork.as_deref());
    let parsed = parse::snapshot(
        src,
        cancel,
        edge.as_ref().map(|(o, t)| (*o, t.as_deref())),
        |m| {
            if let Err(e) =
                insert.execute(params![p, id, client, ord, m.body, m.user, m.time, m.stamp])
            {
                storage = Some(e);
                return Err(Error::Compat);
            }
            summary.add_ref(&m);
            ord += 1;
            Ok(())
        },
    );
    if let Some(e) = storage {
        return Err(e.into());
    }
    if cancel() {
        return Err("cancelled".into());
    }
    let after = manifest(files, fork.as_deref()).ok();
    if parsed.is_err() || after.as_ref() != Some(&sig) {
        c.execute_batch("ROLLBACK TO transcript; RELEASE transcript")?;
        let changed = after.is_some_and(|observed| observed != sig);
        let state = match &parsed {
            _ if changed => "source_changed",
            Err(Error::Detail(s)) if s == "partial_tail" => "partial_tail",
            _ => "parse_failed",
        };
        status(c, p, id, client, state, Some(state))?;
        return Ok(if changed {
            BodyRead::ChangedDuringRead
        } else {
            BodyRead::Unavailable
        });
    }
    let row = summary.finish();
    c.execute(
        "INSERT INTO bodies(path,id,client,manifest,rules,title,time,count,revision) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(path,id,client) DO UPDATE SET manifest=excluded.manifest,rules=excluded.rules,title=excluded.title,time=excluded.time,count=excluded.count,revision=excluded.revision,palace_title=CASE WHEN bodies.palace_title='' THEN NULL ELSE bodies.palace_title END",
        params![p, id, client, sig, RULES, row.0, row.1, row.2, generation],
    )?;
    c.execute_batch("RELEASE transcript")?;
    status(c, p, id, client, "ready", None)?;
    Ok(BodyRead::Ready(row.0, row.1, row.2))
}
pub(super) fn status(
    c: &Connection,
    p: &str,
    id: &str,
    client: &str,
    state: &str,
    error: Option<&str>,
) -> R<()> {
    c.execute("INSERT INTO snapshot_status(path,id,client,state,error,checked_at) VALUES(?,?,?,?,?,?) ON CONFLICT(path,id,client) DO UPDATE SET state=excluded.state,error=excluded.error,checked_at=excluded.checked_at",
        params![p,id,client,state,error,chrono::Utc::now().timestamp_millis() as f64 / 1000.])?;
    Ok(())
}
// Retention is independent of catalogue visibility. A missing source never
// authorizes deleting its last successfully deshelled snapshot.
pub(super) fn prune(home: &Path, c: &Connection, cancel: &impl Fn() -> bool) -> R<()> {
    let mut stmt=c.prepare("SELECT path,id,client,manifest FROM bodies b WHERE NOT EXISTS(SELECT 1 FROM seen s WHERE (s.path,s.id,s.client)=(b.path,b.id,b.client))")?;
    let rows = stmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
        ))
    })?;
    for row in rows {
        if cancel() {
            return Err("cancelled".into());
        }
        let (p, id, client, sig) = row?;
        missing_status(home, c, &p, &id, &client, &sig, cancel)?;
    }
    Ok(())
}
fn source_owner(
    file: &Path,
    client: &str,
    cancel: &impl Fn() -> bool,
) -> Option<(String, String, bool)> {
    if client == "codex" {
        codex_catalogue_meta(file, cancel).ok().flatten()
    } else {
        let id = file.file_stem()?.to_str()?;
        crate::discover::claude_cwd(file).map(|cwd| (id.to_owned(), cwd, false))
    }
}

pub(super) fn missing_status(
    home: &Path,
    c: &Connection,
    p: &str,
    id: &str,
    client: &str,
    sig: &str,
    cancel: &impl Fn() -> bool,
) -> R<()> {
    let files: Vec<_> = serde_json::from_str::<Vec<Source>>(sig)?
        .into_iter()
        .filter(|(path, ..)| is_transcript(path))
        .collect();
    let (state, error) = if !online(p) {
        ("project_offline", None)
    } else if files.iter().any(|s| !in_scope(home, client, &s.0)) {
        ("missing", None)
    } else if files
        .iter()
        .any(|s| File::open(&s.0).is_err_and(|e| e.kind() == std::io::ErrorKind::PermissionDenied))
    {
        ("permission_denied", None)
    } else if files
        .iter()
        .all(|s| fs::metadata(&s.0).is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound))
    {
        ("missing", None)
    } else if files.iter().all(|s| {
        fs::metadata(&s.0).is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
            || source_owner(&s.0, client, cancel)
                .is_some_and(|(other_id, cwd, _)| other_id != id || !crate::platform::same_project(&cwd,p))
    }) {
        ("missing", Some("source_identity_changed"))
    } else {
        ("unavailable", None)
    };
    status(c, p, id, client, state, error)
}
fn online(p: &str) -> bool {
    Path::new(p).is_dir()
}
fn in_scope(home: &Path, client: &str, source: &Path) -> bool {
    client != "codex"
        || source.starts_with(locate::codex_root(home))
        || source.starts_with(home.join(".codex/archived_sessions"))
}
// Resolve old short IDs within the same project and committed catalogue.
pub(super) fn read(
    home: &Path,
    p: &str,
    id: &str,
    cancel: &impl Fn() -> bool,
    mut emit: impl FnMut(parse::Message) -> crate::Result<()>,
) -> crate::Result<bool> {
    let sid = id.trim_matches(parse::ws);
    let sid = sid.strip_prefix("claude-code-v1:").unwrap_or(sid);
    if sid.is_empty()
        || !sid
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b) || b == b'-')
    {
        return Err(Error::Detail("invalid_argument".into()));
    }
    let ticket = crate::snapshot_backend::refresh(home, p, cancel).map_err(|e| {
        if cancel() {
            Error::Cancelled
        } else {
            Error::Detail(e.to_string())
        }
    })?;
    let db = crate::platform::archive(home)
        .join(NAME);
    let mut c = readonly(&db, 30).map_err(|_| Error::Compat)?;
    let tx = c.transaction().map_err(|_| Error::Compat)?;
    let epoch: i64 = tx
        .query_row("SELECT n FROM epoch", [], |r| r.get(0))
        .map_err(|_| Error::Compat)?;
    if ticket["epoch"]
        .as_i64()
        .is_none_or(|minimum| epoch < minimum)
    {
        return Err(Error::Detail("snapshot_ticket_not_committed".into()));
    }
    let (resolved, client, count, state) = {
        // Exact match wins; never silently skip an incomplete exact match.
        let mut q = tx.prepare("SELECT s.id,s.client,b.count,s.state FROM snapshot_status s LEFT JOIN bodies b USING(path,id,client)
            WHERE s.path=?1 AND s.state!='excluded' AND (s.id=?2 OR (?3 AND substr(s.id,1,length(?2))=?2))
            ORDER BY (s.id=?2) DESC,s.id,(s.state!='missing') DESC,(s.client='codex') DESC")
            .map_err(|_| Error::Compat)?;
        let mut rows = q
            .query_map(
                params![p, sid, !crate::discover::uuid(sid) && sid.len() >= 8],
                |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, Option<i64>>(2)?,
                        r.get::<_, String>(3)?,
                    ))
                },
            )
            .map_err(|_| Error::Compat)?;
        let first = rows
            .next()
            .transpose()
            .map_err(|_| Error::Compat)?
            .ok_or_else(|| Error::Detail("unknown_session".into()))?;
        if first.0 != sid {
            for row in rows {
                if row.map_err(|_| Error::Compat)?.0 != first.0 {
                    return Err(Error::Detail("ambiguous_session".into()));
                }
            }
        }
        first
    };
    if !matches!(state.as_str(), "ready" | "missing") || count.is_none() {
        return Err(Error::Detail(format!("snapshot_{state}")));
    }
    let mut stmt = tx
        .prepare(
            "SELECT body,user,time FROM messages WHERE path=? AND id=? AND client=? ORDER BY ord",
        )
        .map_err(|_| Error::Compat)?;
    let rows = stmt
        .query_map(params![p, resolved, client], |r| {
            Ok(parse::Message {
                body: r.get(0)?,
                user: r.get(1)?,
                time: r.get(2)?,
                line: 0,
                stamp: String::new(),
            })
        })
        .map_err(|_| Error::Compat)?;
    let mut n = 0;
    for row in rows {
        if cancel() {
            return Err(Error::Cancelled);
        }
        emit(row.map_err(|_| Error::Compat)?)?;
        n += 1
    }
    if Some(n) != count {
        return Err(Error::Detail("session_unavailable".into()));
    }
    Ok(state == "missing")
}

#[cfg(test)]
mod overlap_test {
    use super::*;
    use std::{cell::Cell, io::Write, time::SystemTime};

    #[test]
    fn changed_read_preserves_prior_messages_until_retry() {
        let dir = std::env::temp_dir().join(format!(
            "reader-overlap-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&dir).unwrap();
        let file = dir.join("session.jsonl");
        let line = |minute| {
            format!("{{\"cwd\":\"/project\",\"type\":\"user\",\"origin\":{{\"kind\":\"human\"}},\"timestamp\":\"2026-11-30T10:{minute:02}:00Z\",\"message\":{{\"content\":\"message {minute}\"}}}}\n")
        };
        fs::write(&file, line(0)).unwrap();
        let read = |cancel: &dyn Fn() -> bool| {
            let c = open(&dir).unwrap();
            body(
                &dir,
                &c,
                "/project",
                "session",
                "claude-code",
                std::slice::from_ref(&file),
                1,
                &|| cancel(),
            )
            .unwrap()
        };
        assert!(matches!(read(&|| false), BodyRead::Ready(_, _, 1)));
        let append = |minute| {
            OpenOptions::new()
                .append(true)
                .open(&file)
                .unwrap()
                .write_all(line(minute).as_bytes())
                .unwrap()
        };
        append(1);
        let injected = Cell::new(false);
        assert!(matches!(
            read(&|| {
                if !injected.replace(true) {
                    append(2);
                }
                false
            }),
            BodyRead::ChangedDuringRead
        ));
        let count: i64 = open(&dir)
            .unwrap()
            .query_row("SELECT count(*) FROM messages", [], |r| r.get(0))
            .unwrap();
        assert_eq!(count, 1);
        assert!(
            matches!(read(&|| false), BodyRead::Ready(_, time, 3) if time == parse::timestamp("2026-11-30T10:02:00Z"))
        );
        fs::remove_dir_all(dir).unwrap();
    }
}

// Poll metadata only. Rebuilds still use the same transactional body() path.
pub(super) fn poll(home: &Path) -> R<(i64, bool)> {
    let db = crate::platform::archive(home)
        .join(NAME);
    let mut c = readonly(&db, 1)?;
    let c = c.transaction()?;
    let epoch: i64 = c.query_row("SELECT epoch FROM snapshot_notification", [], |r| r.get(0))?;
    let (mut groups, excluded) = crate::discover::snapshot_sources(home, &|| false)?;
    for key in &excluded {
        groups.remove(key);
    }
    for ((p, id, client), segments) in &groups {
        let paths: Vec<_> = segments.values().cloned().collect();
        let fork = fork_registry(p, id, client);
        let sig = manifest(&paths, fork.as_deref())?;
        let prior: Option<(Option<String>, Option<i64>, String)> = c.query_row(
            "SELECT s.manifest,b.rules,s.state FROM snapshot_status s LEFT JOIN bodies b USING(path,id,client) WHERE s.path=? AND s.id=? AND s.client=?",
            params![p,id,client], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?;
        if !prior.is_some_and(|(m, r, state)| {
            m.as_ref() == Some(&sig)
                && if state == "ready" {
                    r == Some(RULES)
                } else {
                    matches!(state.as_str(), "partial_tail" | "parse_failed" | "missing")
                }
        }) {
            return Ok((epoch, true));
        }
    }
    let mut q = c.prepare("SELECT path,id,client FROM snapshot_status WHERE state='ready'")?;
    for row in q.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
        ))
    })? {
        let (p, id, client) = row?;
        let key = (
            p,
            id,
            if client == "codex" {
                "codex"
            } else {
                "claude-code"
            },
        );
        if !groups.contains_key(&key) || excluded.contains(&key) {
            return Ok((epoch, true));
        }
    }
    Ok((epoch, false))
}
