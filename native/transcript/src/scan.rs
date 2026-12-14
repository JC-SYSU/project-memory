// Python owns the UTF-8 buffers. C transfers one strong reference to the
// kwargs dictionary per row; keep it until Swift returns from the callback.
// All entry points run with the GIL (including when the walker emits a row).
use std::{
    ffi::c_void,
    time::{Duration, Instant},
};

#[repr(C)]
#[derive(Clone, Copy)]
pub(super) struct Text {
    p: *const u8,
    n: usize,
}
#[repr(C)]
#[derive(Clone, Copy)]
pub(super) struct Row {
    kind: u32,
    path: Text,
    id: Text,
    client: Text,
    title: Text,
    time: f64,
    count: i64,
    available: bool,
    first: Text,
    last: Text,
    last_user: Text,
}
impl Text {
    pub(super) fn view(s: &str) -> Self {
        Self {
            p: s.as_ptr(),
            n: s.len(),
        }
    }
}
impl Row {
    pub(super) fn view(
        kind: u32,
        path: &str,
        id: &str,
        client: &str,
        title: &str,
        time: f64,
        count: i64,
        available: bool,
        first: &str,
        last: &str,
        last_user: &str,
    ) -> Self {
        Self {
            kind,
            path: Text::view(path),
            id: Text::view(id),
            client: Text::view(client),
            title: Text::view(title),
            time,
            count,
            available,
            first: Text::view(first),
            last: Text::view(last),
            last_user: Text::view(last_user),
        }
    }
}
type Release = extern "C" fn(*mut c_void);
pub(super) type Receive = extern "C" fn(*mut c_void, *const Row, usize) -> bool;
const LIMIT: usize = 40;
struct Batch {
    rows: Vec<Row>,
    owners: Vec<*mut c_void>,
    release: Release,
    last: Option<Instant>,
}
impl Batch {
    fn clear(&mut self) {
        self.rows.clear();
        for p in self.owners.drain(..) {
            (self.release)(p);
        }
    }
}
#[no_mangle]
extern "C" fn ns_new(release: Release) -> *mut Batch {
    Box::into_raw(Box::new(Batch {
        rows: Vec::with_capacity(LIMIT),
        owners: Vec::with_capacity(LIMIT),
        release,
        last: None,
    }))
}
#[no_mangle]
unsafe extern "C" fn ns_free(batch: *mut Batch) {
    Box::from_raw(batch).clear();
}
#[no_mangle]
unsafe extern "C" fn ns_push(batch: *mut Batch, row: *const Row, owner: *mut c_void) -> bool {
    let b = &mut *batch;
    b.rows.push(*row);
    b.owners.push(owner);
    b.rows.len() >= LIMIT
        || b.last
            .is_none_or(|t| t.elapsed() > Duration::from_millis(80))
}
#[no_mangle]
unsafe extern "C" fn ns_flush(batch: *mut Batch, ctx: *mut c_void, receive: Receive) -> bool {
    let b = &mut *batch;
    if b.rows.is_empty() {
        return true;
    }
    let ok = receive(ctx, b.rows.as_ptr(), b.rows.len());
    b.clear();
    b.last = Some(Instant::now());
    ok
}
