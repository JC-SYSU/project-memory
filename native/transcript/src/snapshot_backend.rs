//! Shared, headless snapshot maintenance. SQLite serializes all writers,
//! including the reader's existing incremental discovery transactions.
//! Inputs are session transcripts only (Codex/Claude Code JSONL); it never
//! reads the retired `.memory-palace/memory-palace.sqlite3` or captures.
use crate::{discover, snapshot};
use rusqlite::{params, TransactionBehavior};
use serde_json::{json, Value};
use std::{fs, os::unix::fs::DirBuilderExt, path::Path};

type R<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

/// The returned ticket is emitted only after the snapshot transaction commits.
/// A deferred ticket retains old bodies and names the incomplete sources.
pub fn refresh(home: &Path, project: &str, cancel: &impl Fn() -> bool) -> R<Value> {
    if !Path::new(project).is_absolute() || project.contains('\0') {
        return Err("invalid_project".into());
    }
    let dir = home.join("Library/Caches/local.memorypalace.reader");
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&dir)?;
    let mut c = snapshot::open(&dir)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let generation = tx
        .query_row("SELECT n FROM epoch", [], |r| r.get::<_, i64>(0))?
        .checked_add(1)
        .ok_or("epoch_overflow")?;
    let (groups, excluded) = discover::snapshot_sources(home, cancel)?;
    let states = || -> rusqlite::Result<Vec<(String, String, String)>> {
        tx.prepare("SELECT id,client,state FROM snapshot_status WHERE path=? ORDER BY id,client")?
            .query_map([project], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
            .collect()
    };
    let before = states()?;
    let prior: Vec<(String,String,Option<String>)> = tx.prepare("SELECT s.id,s.client,coalesce(s.manifest,b.manifest) FROM snapshot_status s LEFT JOIN bodies b USING(path,id,client) WHERE s.path=? UNION SELECT b.id,b.client,b.manifest FROM bodies b WHERE b.path=? AND NOT EXISTS(SELECT 1 FROM snapshot_status s WHERE (s.path,s.id,s.client)=(b.path,b.id,b.client))")?
        .query_map([project,project], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let mut observed = std::collections::HashSet::new();
    for ((p, id, client), segments) in groups {
        if p != project {
            continue;
        }
        if cancel() {
            return Err("cancelled".into());
        }
        if excluded.contains(&(p.clone(), id.clone(), client)) {
            continue;
        }
        observed.insert((id.clone(), client.to_owned()));
        let files: Vec<_> = segments.into_values().collect();
        snapshot::body(home, &tx, &p, &id, client, &files, generation, cancel)?;
    }
    for (id, client, sig) in prior {
        if observed.contains(&(id.clone(), client.clone())) {
            continue;
        }
        if excluded.contains(&(
            project.to_owned(),
            id.clone(),
            if client == "codex" {
                "codex"
            } else {
                "claude-code"
            },
        )) {
            snapshot::status(&tx, project, &id, &client, "excluded", None)?;
        } else {
            if let Some(sig) = sig {
                snapshot::missing_status(home, &tx, project, &id, &client, &sig, cancel)?;
            } else {
                // No committed body or manifest: a transient first observation
                // must not leave an unresolvable failure after the source vanishes.
                tx.execute(
                    "DELETE FROM snapshot_status WHERE path=? AND id=? AND client=?",
                    params![project, id, client],
                )?;
            }
        }
    }
    let mut rows = tx.prepare("SELECT b.id,b.client,b.revision,b.rules,s.state,s.error FROM bodies b JOIN snapshot_status s USING(path,id,client) WHERE b.path=? ORDER BY b.client,b.id")?;
    let sessions: Vec<Value> = rows
        .query_map([project], |r| {
            Ok(json!({
                "id": r.get::<_,String>(0)?, "client":r.get::<_,String>(1)?,
                "revision":r.get::<_,i64>(2)?, "rules":r.get::<_,i64>(3)?,
                "state":r.get::<_,String>(4)?, "error":r.get::<_,Option<String>>(5)?
            }))
        })?
        .collect::<rusqlite::Result<_>>()?;
    drop(rows);
    // Include failed first builds, which deliberately have no committed body yet.
    let failures: Vec<Value> = tx.prepare("SELECT id,client,state,error FROM snapshot_status WHERE path=? AND state NOT IN ('ready','missing','project_offline','permission_denied','excluded')")?
        .query_map([project], |r| Ok(json!({"id":r.get::<_,String>(0)?,"client":r.get::<_,String>(1)?,"state":r.get::<_,String>(2)?,"error":r.get::<_,Option<String>>(3)?})))?
        .collect::<rusqlite::Result<_>>()?;
    let state = if failures.is_empty() {
        "ready"
    } else {
        "deferred"
    };
    let checked_at = chrono::Utc::now().timestamp_millis() as f64 / 1000.;
    let updated = sessions
        .iter()
        .filter(|s| s["revision"] == generation)
        .count();
    if updated > 0 || before != states()? {
        tx.execute("UPDATE snapshot_notification SET epoch=?", [generation])?;
    }
    tx.execute("UPDATE epoch SET n=?", [generation])?;
    tx.execute("INSERT INTO snapshot_refresh VALUES(?,?,?,?) ON CONFLICT(path) DO UPDATE SET epoch=excluded.epoch,status=excluded.status,checked_at=excluded.checked_at",params![project,generation,state,checked_at])?;
    if cancel() {
        return Err("cancelled".into());
    }
    tx.commit()?;
    Ok(
        json!({"schema":1,"database":dir.join(snapshot::NAME),"project":project,"epoch":generation,
        "rules":snapshot::RULES,"status":state,"checked_at":checked_at,
        "updated_sessions":updated,"sessions":sessions,"failures":failures}),
    )
}

// Read-only on-disk attribution for a single session id. Used when an engine
// reports a project cwd that differs from session_meta.cwd (for example Codex
// Desktop agent threads whose runtime cwd is the home directory while the
// rollout files keep the original project path). Writes nothing to SQLite.
pub fn resolve_session_project(
    home: &Path,
    session_id: &str,
    client: &str,
    cancel: &dyn Fn() -> bool,
) -> R<Value> {
    if session_id.is_empty() || session_id.contains('\0') {
        return Ok(json!({"status": "not_found"}));
    }
    let cancel_cb = || cancel();
    let (groups, excluded) = discover::snapshot_sources(home, &cancel_cb)?;
    let mut found = std::collections::BTreeSet::<String>::new();
    let mut excluded_projects = std::collections::BTreeSet::<String>::new();
    for ((p, id, c), _) in &groups {
        if id == session_id && *c == client {
            found.insert(p.clone());
        }
    }
    for (p, id, c) in &excluded {
        if id == session_id && *c == client {
            excluded_projects.insert(p.clone());
        }
    }
    // A session can only be ambiguous on disk when distinct non-excluded
    // directories own its id; stale SQLite rows cannot create ambiguity here.
    found.retain(|p| !excluded_projects.contains(p));
    if found.len() == 1 {
        let p = found.into_iter().next().unwrap();
        if !Path::new(&p).is_absolute() || p.contains('\0') {
            return Ok(json!({"status": "not_found"}));
        }
        return Ok(json!({"status": "ok", "project": p}));
    }
    if found.len() > 1 {
        return Ok(json!({"status": "ambiguous", "projects": found.into_iter().collect::<Vec<_>>()}));
    }
    if !excluded_projects.is_empty() {
        return Ok(json!({"status": "excluded", "projects": excluded_projects.into_iter().collect::<Vec<_>>()}));
    }
    Ok(json!({"status": "not_found"}))
}

#[cfg(test)]
mod session_resolve_tests {
    use super::*;

    fn make_home(tag: &str) -> (std::path::PathBuf, std::path::PathBuf, std::path::PathBuf) {
        let base = std::env::temp_dir().join(format!("session-resolve-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        let home = base.join("home");
        let proj_a = base.join("proj-a");
        let proj_b = base.join("proj-b");
        for d in [&home, &proj_a, &proj_b] {
            fs::create_dir_all(d).unwrap();
        }
        (home, proj_a, proj_b)
    }

    fn write_session(home: &Path, sub: &str, id: &str, cwd: &Path, source: &str) {
        let dir = home.join(".codex/sessions").join(sub);
        fs::create_dir_all(&dir).unwrap();
        let body = format!(
            "{{\"timestamp\":\"2026-12-01T00:00:00Z\",\"type\":\"session_meta\",\"payload\":{{\"id\":\"{id}\",\"cwd\":\"{}\",\"source\":\"{source}\"}}}}\n\
             {{\"timestamp\":\"2026-12-01T00:00:01Z\",\"type\":\"response_item\",\"payload\":{{\"type\":\"message\",\"role\":\"assistant\",\"content\":[{{\"type\":\"output_text\",\"text\":\"text\"}}]}}}}\n",
            cwd.display()
        );
        fs::write(dir.join(format!("rollout-{sub}-{id}.jsonl")), body).unwrap();
    }

    #[test]
    fn resolves_project_across_directories() {
        let (home, proj_a, proj_b) = make_home("ok");
        write_session(&home, "a", "s-a", &proj_a, "cli");
        write_session(&home, "b", "s-b", &proj_b, "cli");
        let r = resolve_session_project(&home, "s-b", "codex", &|| false).unwrap();
        assert_eq!(r["status"], "ok");
        assert_eq!(r["project"], proj_b.to_string_lossy().as_ref());
        let _ = fs::remove_dir_all(home.parent().unwrap());
    }

    #[test]
    fn distinguishes_not_found_excluded_and_ambiguous() {
        let (home, proj_a, proj_b) = make_home("edges");
        write_session(&home, "a", "s-exec", &proj_a, "exec");
        write_session(&home, "b", "s-dup", &proj_a, "cli");
        write_session(&home, "c", "s-dup", &proj_b, "cli");
        assert_eq!(
            resolve_session_project(&home, "missing-id", "codex", &|| false).unwrap()["status"],
            "not_found"
        );
        assert_eq!(
            resolve_session_project(&home, "s-exec", "codex", &|| false).unwrap()["status"],
            "excluded"
        );
        assert_eq!(
            resolve_session_project(&home, "s-dup", "codex", &|| false).unwrap()["status"],
            "ambiguous"
        );
        // Read-only guarantee: resolving never creates the snapshot database.
        assert!(!home.join("Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite").exists());
        let _ = fs::remove_dir_all(home.parent().unwrap());
    }
}
