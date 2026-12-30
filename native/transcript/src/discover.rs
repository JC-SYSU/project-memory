use crate::{
    locate,
    scan::{Receive, Row},
    snapshot, Error,
};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    ffi::{c_char, c_void, CStr},
    fs,
    io::BufRead,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::{Duration, Instant},
};
type R<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;
const DB: &str = ".memory-palace/memory-palace.sqlite3";
type Key = (String, String, &'static str);
type Groups = HashMap<Key, BTreeMap<String, PathBuf>>;

#[derive(Default)]
struct Event {
    kind: u32,
    path: String,
    id: String,
    client: &'static str,
    title: String,
    first: String,
    last: String,
    last_user: String,
    time: f64,
    count: i64,
    available: bool,
}
struct Sink {
    rows: Vec<Event>,
    last: Option<Instant>,
    projects: HashSet<String>,
    metrics: BTreeMap<String, (f64, i64)>,
    skipped: i64,
}
struct Scan {
    ctx: usize,
    receive: Receive,
    cancel: extern "C" fn(*mut c_void) -> bool,
    state: Mutex<Sink>,
    stop: AtomicBool,
}
impl Scan {
    fn ctx(&self) -> *mut c_void {
        self.ctx as *mut c_void
    }
    fn stopped(&self) -> bool {
        self.stop.load(Ordering::Relaxed) || (self.cancel)(self.ctx())
    }
    fn check(&self) -> R<()> {
        if self.stopped() {
            Err("cancelled".into())
        } else {
            Ok(())
        }
    }
    fn flush(&self, s: &mut Sink) -> R<()> {
        if s.rows.is_empty() {
            return Ok(());
        }
        let views: Vec<_> = s
            .rows
            .iter()
            .map(|r| {
                Row::view(
                    r.kind,
                    &r.path,
                    &r.id,
                    r.client,
                    &r.title,
                    r.time,
                    r.count,
                    r.available,
                    &r.first,
                    &r.last,
                    &r.last_user,
                )
            })
            .collect();
        let ok = (self.receive)(self.ctx(), views.as_ptr(), views.len());
        s.rows.clear();
        s.last = Some(Instant::now());
        if !ok {
            self.stop.store(true, Ordering::Relaxed);
            return Err("cancelled".into());
        }
        Ok(())
    }
    fn send_locked(&self, s: &mut Sink, e: Event) -> R<()> {
        s.rows.push(e);
        if s.rows.len() >= 40
            || s.last
                .is_none_or(|t| t.elapsed() > Duration::from_millis(80))
        {
            self.flush(s)?
        }
        Ok(())
    }
    fn send(&self, e: Event) -> R<()> {
        self.send_locked(&mut self.state.lock().unwrap(), e)
    }
    fn problem(&self) {
        self.state.lock().unwrap().skipped += 1
    }
    fn project(&self, path: &str, from_session: bool) -> R<()> {
        let mut s = self.state.lock().unwrap();
        if s.metrics.contains_key(path) {
            return Ok(());
        }
        let db = Path::new(path).join(DB);
        let counts = if s.projects.insert(path.into()) && db.is_file() {
            let result = (|| -> rusqlite::Result<(f64, i64)> {
                let c = readonly(&db, 1)?;
                if c.query_row("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('records','evidence','review_items','session_cursor','model_usage','audit_events','window_commit_markers','extraction_jobs')",[],|r|r.get::<_,i64>(0))?!=8{return Err(rusqlite::Error::InvalidQuery)}
                c.query_row("SELECT coalesce(max(unixepoch(captured_at)),0),count(*) FROM records WHERE project_id=?",[path],|r|Ok((r.get(0)?,r.get(1)?)))
            })();
            if result.is_err() {
                s.skipped += 1;
            }
            result.ok()
        } else {
            None
        };
        if let Some((time, count)) = counts.or_else(|| from_session.then_some((0., 0))) {
            s.metrics.insert(path.into(), (time, count));
            self.send_locked(
                &mut s,
                Event {
                    kind: 1,
                    path: path.into(),
                    time,
                    count,
                    ..Default::default()
                },
            )?;
        }
        Ok(())
    }
    fn walk(&self, roots: &[PathBuf]) -> R<()> {
        let mut todo: Vec<_> = roots.iter().rev().cloned().collect();
        while let Some(p) = todo.pop() {
            self.check()?;
            let Ok(entries) = fs::read_dir(&p) else {
                self.problem();
                continue;
            };
            let mut dirs = vec![];
            let mut palace = false;
            for entry in entries {
                let Ok(e) = entry else {
                    self.problem();
                    break;
                };
                let name = e.file_name();
                let n = name.to_string_lossy();
                if n == ".memory-palace" {
                    palace = e.path().is_dir();
                    continue;
                }
                if matches!(
                    n.as_ref(),
                    ".git" | ".Spotlight-V100" | ".fseventsd" | ".Trashes"
                ) || n.ends_with(".app")
                    || n.ends_with(".framework")
                    || (p == Path::new("/")
                        && matches!(
                            n.as_ref(),
                            "System" | "dev" | "net" | "home" | "Network" | "Volumes"
                        ))
                {
                    continue;
                }
                if e.file_type().is_ok_and(|t| t.is_dir()) {
                    dirs.push(e.path())
                }
            }
            if palace {
                self.project(p.to_str().ok_or("读取已取消")?, false)?;
            }
            todo.extend(dirs.into_iter().rev());
        }
        Ok(())
    }
    fn add(
        &self,
        g: &mut Groups,
        path: String,
        id: String,
        client: &'static str,
        f: PathBuf,
    ) -> R<()> {
        if Path::new(&path).is_absolute() && Path::new(&path).is_dir() {
            let n = f.file_name().and_then(|n| n.to_str()).ok_or("读取已取消")?;
            let files = g.entry((path, id, client)).or_default();
            if let Some(seg) = n.strip_suffix(".zst") {
                files.entry(seg.into()).or_insert(f);
            } else if files.get(n).is_none_or(|old| old.extension().is_some_and(|ext| ext == "zst")) {
                files.insert(n.into(), f);
            }
        }
        Ok(())
    }
    fn files(&self, home: &Path) -> R<(Groups, HashSet<Key>)> {
        let mut g = Groups::new();
        let mut excluded = HashSet::new();
        {
            // glob("**/*.jsonl") visits the parent before its children, in
            // directory-entry order. That order breaks same-segment ties.
            let mut dirs = vec![home.join(".codex/archived_sessions"), locate::codex_root(home)];
            while let Some(p) = dirs.pop() {
                self.check()?;
                let Ok(entries) = fs::read_dir(&p) else {
                    continue;
                };
                let mut children = vec![];
                for e in entries.flatten() {
                    self.check()?;
                    let name = e.file_name();
                    let n = name.to_string_lossy();
                    if n.starts_with('.') {
                        continue;
                    }
                    let f = e.path();
                    if n.ends_with(".jsonl") || n.ends_with(".jsonl.zst") {
                        match locate::codex_catalogue_meta(&f, &|| self.stopped()) {
                            Ok(Some((id, path, true))) => {
                                excluded.insert((path, id, "codex"));
                            }
                            Ok(Some((id, path, false))) if !id.is_empty() && path.starts_with('/') => {
                                self.add(&mut g, path, id, "codex", f.clone())?
                            }
                            Err(Error::Cancelled) => return Err("cancelled".into()),
                            _ => self.problem(),
                        }
                    }
                    if e.file_type()
                        .is_ok_and(|t| t.is_dir() || t.is_symlink() && f.is_dir())
                    {
                        children.push(f)
                    }
                }
                dirs.extend(children.into_iter().rev());
            }
        }
        if let Ok(dirs) = fs::read_dir(home.join(".claude/projects")) {
            for d in dirs
                .flatten()
                .filter(|d| !d.file_name().to_string_lossy().starts_with('.'))
            {
                let Ok(entries) = fs::read_dir(d.path()) else {
                    continue;
                };
                for e in entries.flatten() {
                    self.check()?;
                    let name = e.file_name();
                    let Some(id) = name
                        .to_str()
                        .and_then(|n| n.strip_suffix(".jsonl"))
                        .filter(|id| uuid(id))
                    else {
                        continue;
                    };
                    if let Some(p) = claude_cwd(&e.path()) {
                        self.add(&mut g, p, id.into(), "claude-code", e.path())?
                    }
                }
            }
        }
        Ok((g, excluded))
    }
    fn index(&self, home: &Path, cache: &Connection, generation: i64) -> R<()> {
        let mut work = vec![];
        let (mut groups, excluded) = self.files(home)?;
        for key in excluded {
            // A known exclusion is neither an unreadable prior entry nor an eligible segment.
            groups.remove(&key);
            snapshot::status(cache,&key.0,&key.1,key.2,"excluded",None)?;
            cache.execute("INSERT INTO seen VALUES(?,?,?)", params![key.0, key.1, key.2])?;
        }
        for (key, segments) in groups {
            let paths: Vec<_> = segments.into_values().collect();
            let Some(latest) = latest_mtime(&paths) else {
                self.problem();
                continue;
            };
            work.push((latest, key, paths));
        }
        work.sort_unstable_by(|a, b| (&b.0, &b.1).cmp(&(&a.0, &a.1)));
        {
            for (_, (p, id, client), files) in work {
                self.check()?;
                let row =
                    snapshot::body(home, cache, &p, &id, client, &files, generation, &|| {
                        self.stopped()
                    })?;
                let (title, time, count, available) = match row {
                    snapshot::BodyRead::Ready(title, time, count) => (title, time, count, true),
                    _ => {
                        self.problem();
                        ("原对话不可读".into(), 0., 0, false)
                    }
                };
                if !available || count != 0 {
                    self.project(&p, true)?;
                    self.record_session(
                        cache,
                        Event {
                            kind: 2,
                            path: p,
                            id,
                            client,
                            title,
                            time,
                            count,
                            available,
                            ..Default::default()
                        },
                    )?
                }
            }
        }
        self.send(Event {
            kind: 3,
            ..Default::default()
        })?;
        Ok(())
    }
}
pub(super) fn readonly(p: &Path, secs: u64) -> rusqlite::Result<Connection> {
    let c = Connection::open_with_flags(p, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    c.busy_timeout(Duration::from_secs(secs))?;
    Ok(c)
}
pub(super) fn uuid(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| {
            if [8, 13, 18, 23].contains(&i) {
                b == b'-'
            } else {
                b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
            }
        })
}
pub(super) fn claude_cwd(p: &Path) -> Option<String> {
    let f = fs::File::open(p).ok()?;
    for l in std::io::BufReader::new(f).split(b'\n').take(201) {
        let bytes = l.ok()?;
        let s = String::from_utf8_lossy(&bytes);
        if s.contains("\"cwd\"") {
            if let Ok(v) = serde_json::from_str::<serde_json::Value>(&s) {
                if let Some(p) = v["cwd"].as_str().filter(|v| !v.is_empty()) {
                    return Some(p.into());
                }
            }
        }
    }
    None
}
fn latest_mtime(files: &[PathBuf]) -> Option<i128> {
    files.iter().try_fold(i128::MIN, |latest, p| {
        let m = fs::metadata(p).ok()?;
        Some(latest.max(m.mtime() as i128 * 1_000_000_000 + m.mtime_nsec() as i128))
    })
}
impl Scan {
    fn endpoints(&self, c: &Connection, mut e: Event) -> R<Event> {
        if e.available {
            let mut q=c.prepare("SELECT (SELECT body FROM messages WHERE path=?1 AND id=?2 AND client=?3 ORDER BY ord LIMIT 1),(SELECT body FROM messages WHERE path=?1 AND id=?2 AND client=?3 ORDER BY ord DESC LIMIT 1),(SELECT body FROM messages WHERE path=?1 AND id=?2 AND client=?3 AND user=1 ORDER BY ord DESC LIMIT 1)")?;
            let (first, last, last_user) = q.query_row(params![e.path, e.id, e.client], |r| {
                Ok((
                    r.get::<_, Option<String>>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, Option<String>>(2)?,
                ))
            })?;
            fn preview(s: Option<String>) -> String {
                let s = s.unwrap_or_default();
                let mut chars = s
                    .split_whitespace()
                    .enumerate()
                    .flat_map(|(i, w)| (i > 0).then_some(' ').into_iter().chain(w.chars()));
                let mut title: String = chars.by_ref().take(60).collect();
                if chars.next().is_some() {
                    title.push('…')
                }
                title
            }
            e.first = preview(first);
            e.last = preview(last);
            e.last_user = preview(last_user);
        }
        Ok(e)
    }
    fn record_session(&self, c: &Connection, e: Event) -> R<()> {
        c.execute(
            "INSERT OR REPLACE INTO catalogue_session VALUES(?,?,?,?,?,?,?)",
            params![
                e.path,
                e.id,
                e.client,
                e.title,
                e.time,
                e.count,
                e.available
            ],
        )?;
        self.send(self.endpoints(c, e)?)
    }
    fn replay(&self, c: &Connection) -> R<()> {
        let mut ps = c.prepare(
            "SELECT path,time,count FROM catalogue_project ORDER BY time DESC,path DESC",
        )?;
        for e in ps.query_map([], |r| {
            Ok(Event {
                kind: 1,
                path: r.get(0)?,
                time: r.get(1)?,
                count: r.get(2)?,
                ..Default::default()
            })
        })? {
            self.check()?;
            self.send(e?)?
        }
        let mut rows=c.prepare("SELECT path,id,client,title,time,count,available FROM catalogue_session ORDER BY rowid")?;
        for e in rows.query_map([], |r| {
            let client: String = r.get(2)?;
            Ok(Event {
                kind: 2,
                path: r.get(0)?,
                id: r.get(1)?,
                client: if client == "codex" {
                    "codex"
                } else {
                    "claude-code"
                },
                title: r.get(3)?,
                time: r.get(4)?,
                count: r.get(5)?,
                available: r.get(6)?,
                ..Default::default()
            })
        })? {
            self.check()?;
            self.send(self.endpoints(c, e?)?)?
        }
        self.send(Event {
            kind: 6,
            ..Default::default()
        })?;
        self.flush(&mut self.state.lock().unwrap())
    }
    // Common create/append: one transcript, one transaction. For removals or
    // ambiguous segment ownership, fall back to the existing session-only reconciliation.
    fn changed(&self, home: &Path, paths: &[PathBuf], summarize: bool) -> R<bool> {
        let mut cache = snapshot::open(&home.join("Library/Caches/local.memorypalace.reader"))?;
        let tx = cache.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let generation: i64 = tx.query_row("SELECT n+1 FROM epoch", [], |r| r.get(0))?;
        let mut events = Vec::new();
        let mut keys = HashSet::new();
        for f in paths {
            self.check()?;
            if !f.is_file() { return Ok(false); }
            let (id,p,client,excluded) = if f.starts_with(locate::codex_root(home)) {
                match locate::codex_catalogue_meta(f, &||self.stopped()) {
                    Ok(Some((i,p,x))) => (i,p,"codex",x),
                    _ => continue, // newly created, header not complete yet
                }
            } else if f.parent().and_then(Path::parent)==Some(home.join(".claude/projects").as_path()) {
                let Some(id)=f.file_stem().and_then(|n|n.to_str()).filter(|n|uuid(n)) else {continue};
                let Some(p)=claude_cwd(f) else {continue};
                (id.to_owned(),p,"claude-code",false)
            } else {continue};
            if !keys.insert((p.clone(),id.clone(),client)) {return Ok(false)}
            let key=params![p,id,client];
            let prior:Option<String>=tx.query_row("SELECT manifest FROM bodies WHERE path=? AND id=? AND client=?",key,|r|r.get(0)).optional()?;
            let listed:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM catalogue_session WHERE path=? AND id=? AND client=?)",key,|r|r.get(0))?;
            if excluded {if listed{return Ok(false)} continue}
            if !Path::new(&p).is_absolute() || !Path::new(&p).is_dir() {continue}
            if let Some(sig)=prior {
                let files:serde_json::Value=serde_json::from_str(&sig)?;
                let Some(files)=files.as_array() else{return Ok(false)};
                let mut sources=files.iter().filter_map(|r|r[0].as_str()).filter(|p|p.ends_with(".jsonl") || p.ends_with(".jsonl.zst"));
                if sources.next()!=f.to_str() || sources.next().is_some(){return Ok(false)}
            }
            let (title,time,count) = match snapshot::body(home,&tx,&p,&id,client,std::slice::from_ref(f),generation,&||self.stopped())? {
                snapshot::BodyRead::Ready(title,time,count) => (title,time,count),
                snapshot::BodyRead::ChangedDuringRead => {
                    events.push(Event { kind: 7, path: f.to_string_lossy().into_owned(), ..Default::default() });
                    continue;
                }
                snapshot::BodyRead::Unavailable => continue,
            };
            if count==0 {if listed{return Ok(false)} continue}
            if !tx.query_row("SELECT EXISTS(SELECT 1 FROM catalogue_project WHERE path=?)",[&p],|r|r.get::<_,bool>(0))? {
                self.project(&p,true)?;
                let state=self.state.lock().unwrap();
                let (t,n)=state.metrics.get(&p).ok_or("missing project")?;
                tx.execute("INSERT INTO catalogue_project VALUES(?,?,?)",params![p,t,n])?;
            }
            tx.execute("INSERT OR REPLACE INTO catalogue_session VALUES(?,?,?,?,?,?,1)",params![p,id,client,title,time,count])?;
            if summarize && !listed {
                tx.execute("UPDATE bodies SET palace_title='' WHERE path=? AND id=? AND client=? AND palace_title IS NULL",key)?;
            }
            events.push(self.endpoints(&tx,Event{kind:2,path:p,id,client,title,time,count,available:true,..Default::default()})?);
        }
        tx.execute("UPDATE epoch SET n=?", [generation])?;
        self.check()?;
        tx.commit()?;
        for e in events {self.send(e)?;}
        self.send(Event{kind:4,..Default::default()})?;
        self.flush(&mut self.state.lock().unwrap())?;
        Ok(true)
    }
    fn run(&self, home: &Path, roots: &[PathBuf], summarize_new: bool) -> R<()> {
        let dir = home.join("Library/Caches/local.memorypalace.reader");
        fs::create_dir_all(dir.parent().unwrap())?;
        if let Err(e) = fs::DirBuilder::new().mode(0o700).create(&dir) {
            if !dir.is_dir() {
                return Err(e.into());
            }
        }
        let mut cache = snapshot::open(&dir)?;
        {
            let view = cache.transaction()?;
            self.replay(&view)?;
            view.commit()?;
        }
        self.walk(roots)?;
        let tx = cache.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let previous = tx.query_row("SELECT n FROM epoch", [], |r| r.get::<_, i64>(0)).optional()?;
        let generation = previous.unwrap_or(0) + 1;
        tx.execute_batch(
            "CREATE TEMP TABLE prior_projects AS SELECT * FROM catalogue_project;
            CREATE TEMP TABLE prior_sessions AS SELECT * FROM catalogue_session;
            DELETE FROM catalogue_session; DELETE FROM catalogue_project;",
        )?;
        {
            let mut stmt = tx.prepare("SELECT path FROM prior_projects ORDER BY path")?;
            for p in stmt.query_map([], |r| r.get::<_, String>(0))? {
                self.check()?;
                self.project(&p?, false)?;
            }
        }
        self.index(home, &tx, generation)?;
        self.check()?;
        {
            let state = self.state.lock().unwrap();
            for (p, (time, count)) in &state.metrics {
                tx.execute(
                    "INSERT INTO catalogue_project VALUES(?,?,?)",
                    params![p, time, count],
                )?;
            }
        }
        snapshot::prune(home, &tx, &|| self.stopped())?;
        // Preserve unverifiable entries as unavailable, not as a readable
        // offline library. Do not silently remove an inaccessible project.
        let old_projects:Vec<(String,f64,i64)>=tx.prepare("SELECT path,time,count FROM prior_projects WHERE path NOT IN(SELECT path FROM catalogue_project)")?
            .query_map([],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?.collect::<rusqlite::Result<_>>()?;
        for (p, time, count) in old_projects {
            // An absent project on an online local filesystem is not an
            // offline mount. Keep /Volumes entries until that volume returns.
            let mount = p
                .strip_prefix("/Volumes/")
                .and_then(|v| v.split('/').next())
                .map(|v| Path::new("/Volumes").join(v));
            let missing = fs::metadata(Path::new(&p).join(DB))
                .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound);
            let has_unverified_session: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM prior_sessions s JOIN bodies b USING(path,id,client) WHERE s.path=? AND NOT EXISTS(SELECT 1 FROM seen v WHERE (v.path,v.id,v.client)=(s.path,s.id,s.client)))",
                [&p],
                |r| r.get(0),
            )?;
            if missing
                && mount.is_none_or(|m| m.is_dir())
                && !(Path::new(&p).is_dir() && has_unverified_session)
            {
                continue;
            }
            self.problem();
            tx.execute(
                "INSERT INTO catalogue_project VALUES(?,?,?)",
                params![p, time, count],
            )?;
            self.send(Event {
                kind: 1,
                path: p,
                time,
                count,
                ..Default::default()
            })?;
        }
        let retained: Vec<(String, String, String, String, f64, i64)> = tx
            .prepare(
                "SELECT s.path,s.id,s.client,s.title,s.time,s.count FROM prior_sessions s
            WHERE EXISTS(SELECT 1 FROM catalogue_project p WHERE p.path=s.path)
            AND EXISTS(SELECT 1 FROM bodies b WHERE (b.path,b.id,b.client)=(s.path,s.id,s.client))
            AND NOT EXISTS(SELECT 1 FROM seen v WHERE (v.path,v.id,v.client)=(s.path,s.id,s.client))
            AND NOT EXISTS(SELECT 1 FROM catalogue_session n WHERE (n.path,n.id)=(s.path,s.id))",
            )?
            .query_map([], |r| {
                Ok((
                    r.get(0)?,
                    r.get(1)?,
                    r.get(2)?,
                    r.get(3)?,
                    r.get(4)?,
                    r.get(5)?,
                ))
            })?
            .collect::<rusqlite::Result<_>>()?;
        for (path, id, client, title, time, count) in retained {
            self.problem();
            self.record_session(
                &tx,
                Event {
                    kind: 2,
                    path,
                    id,
                    client: if client == "codex" {
                        "codex"
                    } else {
                        "claude-code"
                    },
                    title,
                    time,
                    count,
                    available: false,
                    ..Default::default()
                },
            )?;
        }
        // NULL: never requested; empty: queued by an opted-in admission; nonempty: immutable title.
        if summarize_new {
            tx.execute("UPDATE bodies AS b SET palace_title='' WHERE palace_title IS NULL AND EXISTS(SELECT 1 FROM catalogue_session s WHERE (s.path,s.id,s.client)=(b.path,b.id,b.client) AND available=1) AND NOT EXISTS(SELECT 1 FROM prior_sessions s WHERE (s.path,s.id,s.client)=(b.path,b.id,b.client))",[])?;
        }
        tx.execute("DELETE FROM epoch", [])?;
        tx.execute("INSERT INTO epoch VALUES(?)", [generation])?;
        self.check()?;
        tx.commit()?;
        let count = self.state.lock().unwrap().skipped;
        self.send(Event {
            kind: 4,
            count,
            ..Default::default()
        })?;
        self.flush(&mut self.state.lock().unwrap())
    }
}

#[no_mangle]
unsafe extern "C" fn ns_discover(
    home: *const c_char,
    roots: *const *const c_char,
    n: usize,
    incremental: bool,
    summarize_new: bool,
    ctx: *mut c_void,
    cancel: extern "C" fn(*mut c_void) -> bool,
    receive: Receive,
) -> i32 {
    let scan = Scan {
        ctx: ctx as usize,
        receive,
        cancel,
        state: Mutex::new(Sink {
            rows: Vec::with_capacity(40),
            last: None,
            projects: HashSet::new(),
            metrics: BTreeMap::new(),
            skipped: 0,
        }),
        stop: AtomicBool::new(false),
    };
    let run = || -> R<bool> {
        let home = Path::new(CStr::from_ptr(home).to_str()?);
        let roots = if n == 0 {
            &[][..]
        } else {
            std::slice::from_raw_parts(roots, n)
        };
        let roots = roots
            .iter()
            .map(|p| CStr::from_ptr(*p).to_str().map(PathBuf::from))
            .collect::<Result<Vec<_>, _>>()?;
        if incremental {return scan.changed(home,&roots,summarize_new)}
        scan.run(home, &roots, summarize_new)?; Ok(true)
    };
    match run() {
        Ok(true) => 0,
        Ok(false) => 3,
        Err(_) if cancel(ctx) => 2,
        Err(e) => {
            let mut s = scan.state.lock().unwrap();
            s.rows.push(Event {
                kind: 5,
                title: e.to_string(),
                ..Default::default()
            });
            let _ = scan.flush(&mut s);
            1
        }
    }
}

// The callback lives for this synchronous discovery call, including its worker reads.
pub(super) fn snapshot_sources<F: Fn() -> bool>(home: &Path, cancel: &F) -> R<(Groups, HashSet<Key>)> {
    extern "C" fn stopped<F: Fn() -> bool>(ctx: *mut c_void) -> bool {
        unsafe { (&*(ctx as *const F))() }
    }
    extern "C" fn discard(_: *mut c_void, _: *const Row, _: usize) -> bool { true }
    Scan {
        ctx: cancel as *const F as usize,
        receive: discard,
        cancel: stopped::<F>,
        state: Mutex::new(Sink { rows: vec![], last: None, projects: HashSet::new(), metrics: BTreeMap::new(), skipped: 0 }),
        stop: AtomicBool::new(false),
    }.files(home)
}
