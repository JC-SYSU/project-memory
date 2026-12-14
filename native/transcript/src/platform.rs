// All consumers use the same archive, including a headless Windows installation.
use std::{
    fs,
    path::{Path, PathBuf},
};

pub fn archive(home: &Path) -> PathBuf {
    home.join(".memory-palace-runtime")
        .join("data")
        .join("reader")
}

pub fn mkdir(path: &Path) -> std::io::Result<()> {
    let mut b = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        b.mode(0o700);
    }
    b.recursive(true).create(path)
}

#[cfg(unix)]
pub use std::os::unix::fs::MetadataExt;

// Keep the manifest wire shape stable. On Windows use creation time and
// modification time at the filesystem's native resolution, not POSIX ctime.
#[cfg(windows)]
pub trait MetadataExt {
    fn dev(&self) -> u64 {
        0
    }
    fn ino(&self) -> u64 {
        0
    }
    fn mtime(&self) -> i64;
    fn mtime_nsec(&self) -> i64;
    fn ctime(&self) -> i64;
    fn ctime_nsec(&self) -> i64;
}
#[cfg(windows)]
fn split(time: std::io::Result<std::time::SystemTime>) -> (i64, i64) {
    let t = time
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .unwrap_or_default();
    (t.as_secs() as i64, t.subsec_nanos() as i64)
}
#[cfg(windows)]
impl MetadataExt for fs::Metadata {
    fn mtime(&self) -> i64 {
        split(self.modified()).0
    }
    fn mtime_nsec(&self) -> i64 {
        split(self.modified()).1
    }
    fn ctime(&self) -> i64 {
        split(self.created()).0
    }
    fn ctime_nsec(&self) -> i64 {
        split(self.created()).1
    }
}

pub fn same_project(a: &str, b: &str) -> bool {
    if a == b {
        return true;
    }
    #[cfg(windows)]
    {
        // Limit aliases to equivalent spellings. Require the same resolved
        // target as well, including for case-sensitive directories.
        if a.replace('/', "\\")
            .eq_ignore_ascii_case(&b.replace('/', "\\"))
        {
            if let (Ok(first), Ok(second)) = (fs::canonicalize(a), fs::canonicalize(b)) {
                return first == second;
            }
        }
    }
    false
}
