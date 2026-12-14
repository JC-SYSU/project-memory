//! Shared, headless snapshot maintenance. SQLite serializes all writers,
//! including the reader's existing incremental discovery transactions.
use crate::{discover, snapshot};
use rusqlite::{params, TransactionBehavior};
use serde_json::{json, Value};
use std::path::Path;

type R<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

/// The returned ticket is emitted only after the snapshot transaction commits.
/// A deferred ticket retains old bodies and names the incomplete sources.
pub fn refresh(home: &Path, project: &str, cancel: &impl Fn() -> bool) -> R<Value> {
    if !Path::new(project).is_absolute() || project.contains('\0') {
        return Err("invalid_project".into());
    }
    let dir = crate::platform::archive(home);
    crate::platform::mkdir(&dir)?;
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
        if !crate::platform::same_project(&p, project) {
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
        snapshot::body(home, &tx, project, &id, client, &files, generation, cancel)?;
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
