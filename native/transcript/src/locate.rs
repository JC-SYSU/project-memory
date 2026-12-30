use crate::{Error, Result};
use serde_json::Value;
use std::{
    fs::File,
    io::{BufRead, BufReader},
    path::{Path, PathBuf},
};

pub fn stream(path: &Path) -> Result<Box<dyn BufRead>> {
    let file = File::open(path)?;
    if path.extension().is_some_and(|s| s == "zst") {
        Ok(Box::new(BufReader::new(zstd::stream::read::Decoder::new(
            file,
        )?)))
    } else {
        Ok(Box::new(BufReader::new(file)))
    }
}

// Metadata, not the filename, decides Codex membership.
pub(super) fn codex_meta(p: &Path, cancel: &impl Fn() -> bool) -> Result<Option<(String, String)>> {
    Ok(codex_catalogue_meta(p, cancel)?.map(|(id, cwd, _)| (id, cwd)))
}

pub(super) fn codex_catalogue_meta(p: &Path, cancel: &impl Fn() -> bool) -> Result<Option<(String, String, bool)>> {
    let mut f = stream(p)?;
    let mut line = String::new();
    loop {
        if cancel() {
            return Err(Error::Cancelled);
        }
        line.clear();
        if f.read_line(&mut line)? == 0 {
            return Ok(None);
        }
        if line.trim().is_empty() {
            continue;
        }
        let v: Value = serde_json::from_str(&line)?;
        if v["type"] == "session_meta" {
            let meta = &v["payload"];
            let source = &meta["source"];
            let excluded = meta["thread_source"] == "subagent" || source == "subagent"
                || source.get("subagent").is_some() || source == "exec";
            return Ok(meta["id"]
                .as_str()
                .zip(meta["cwd"].as_str())
                .map(|(a, b)| (a.into(), b.into(), excluded)));
        }
    }
}

pub enum Files {
    Codex(Vec<PathBuf>),
    Claude(PathBuf),
}
pub(super) fn codex_root(home: &Path) -> PathBuf {
    home.join(".codex/sessions")
}

