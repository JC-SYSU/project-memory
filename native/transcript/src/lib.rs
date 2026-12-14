pub mod platform;
pub mod snapshot_backend;
mod session_index;
mod snapshot;
mod discover;
mod locate;
mod memory;
mod parse;
mod scan;

use std::{
    ffi::{c_char, c_void, CStr},
    path::Path,
};

enum Error {
    Compat,
    Detail(String),
    Cancelled,
}
type Result<T> = std::result::Result<T, Error>;
impl From<std::io::Error> for Error {
    fn from(_: std::io::Error) -> Self {
        Self::Compat
    }
}
impl From<serde_json::Error> for Error {
    fn from(_: serde_json::Error) -> Self {
        Self::Compat
    }
}

#[repr(C)]
pub struct NativeRow {
    title: *const u8,
    len: usize,
    time: f64,
    user: bool,
}
type Receive = extern "C" fn(*mut c_void, *const NativeRow, usize) -> bool;
fn deliver(rows: &mut Vec<parse::Message>, ctx: *mut c_void, receive: Receive) -> Result<()> {
    if rows.is_empty() {
        return Ok(());
    }
    let mut view = [const {
        NativeRow {
            title: std::ptr::null(),
            len: 0,
            time: 0.0,
            user: false,
        }
    }; 128];
    for (r, m) in view.iter_mut().zip(rows.iter()) {
        *r = NativeRow {
            title: m.body.as_ptr(),
            len: m.body.len(),
            user: m.user,
            time: m.time,
        };
    }
    if !receive(ctx, view.as_ptr(), rows.len()) {
        return Err(Error::Cancelled);
    }
    rows.clear();
    Ok(())
}

// 0 current, 1 failed, 2 cancelled, 3 retained after source loss.
#[no_mangle]
pub unsafe extern "C" fn nt_read(
    home: *const c_char,
    project: *const c_char,
    sid: *const c_char,
    ctx: *mut c_void,
    cancelled: extern "C" fn(*mut c_void) -> bool,
    receive: Receive,
    report: extern "C" fn(*mut c_void, *const u8, usize, usize),
) -> i32 {
    let mut pending = Vec::with_capacity(128);
    let mut run = || -> Result<bool> {
        let arg = |p| CStr::from_ptr(p).to_str().map_err(|_| Error::Compat);
        let cancel = || cancelled(ctx);
        let (home, project, sid) = (Path::new(arg(home)?), arg(project)?, arg(sid)?);
        let retained = snapshot::read(home, project, sid, &cancel, |m| {
            pending.push(m);
            if pending.len() == 128 { deliver(&mut pending, ctx, receive)?; }
            Ok(())
        })?;
        deliver(&mut pending, ctx, receive)?;
        Ok(retained)
    };
    match run() {
        Ok(retained) => if retained { 3 } else { 0 },
        Err(e) if !matches!(e, Error::Cancelled) => {
            let msg = match e {
                Error::Detail(s) => s,
                _ => "读取失败".into(),
            };
            report(ctx, msg.as_ptr(), msg.len(), 0);
            1
        }
        Err(_) => 2,
    }
}

#[no_mangle]
pub unsafe extern "C" fn ns_snapshot_changed(home: *const c_char, epoch: *mut i64) -> bool {
    let Ok(home) = CStr::from_ptr(home).to_str() else { return true; };
    match snapshot::poll(Path::new(home)) {
        Ok((observed, dirty)) => {
            let newer = observed > *epoch;
            *epoch = observed;
            newer || dirty
        }
        Err(_) => true,
    }
}
