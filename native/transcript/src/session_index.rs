// One handle per project, confined to the Swift main actor. The UI owns
// Session values; this index returns stable slots, never copies titles.
use std::{
    collections::{BTreeSet, HashMap},
    sync::Arc,
};

#[derive(Default)]
struct Index {
    ids: HashMap<Arc<str>, usize>,
    entries: Vec<(Arc<str>, u64, bool)>,
    order: BTreeSet<(u64, Arc<str>, usize)>,
    codex: usize,
    // Length of the last materialized snapshot, or zero if a change may
    // affect its prefix. Pure tail insertions need only deliver new slots.
    prefix: usize,
}
fn stamp(t: f64) -> u64 {
    let bits = if t == 0.0 { 0 } else { t.to_bits() };
    if bits >> 63 != 0 {
        !bits
    } else {
        bits ^ (1 << 63)
    }
}
impl Index {
    fn upsert(&mut self, id: &str, time: f64, codex: bool) -> usize {
        let t = stamp(time);
        if let Some(&slot) = self.ids.get(id) {
            let (key, old, was) = &mut self.entries[slot];
            self.prefix = 0; // A title-only edit invalidates the Swift row too.
            if *old != t {
                self.order.remove(&(*old, key.clone(), slot));
                self.order.insert((t, key.clone(), slot));
                *old = t;
            }
            self.codex = self.codex - usize::from(*was) + usize::from(codex);
            *was = codex;
            return slot;
        }
        let slot = self.entries.len();
        let key: Arc<str> = id.into();
        let tuple = (t, key.clone(), slot);
        if self.order.first().is_some_and(|tail| &tuple > tail) {
            self.prefix = 0;
        }
        self.ids.insert(key.clone(), slot);
        self.entries.push((key, t, codex));
        self.order.insert(tuple);
        self.codex += usize::from(codex);
        slot
    }
}
unsafe fn id<'a>(p: *const u8, n: usize) -> &'a str {
    // Swift supplies normalized, valid UTF-8 for the duration of the call.
    if n == 0 {
        ""
    } else {
        std::str::from_utf8_unchecked(std::slice::from_raw_parts(p, n))
    }
}
#[no_mangle]
extern "C" fn si_new() -> *mut Index {
    Box::into_raw(Box::default())
}
#[no_mangle]
unsafe extern "C" fn si_free(p: *mut Index) {
    drop(Box::from_raw(p))
}
#[no_mangle]
unsafe extern "C" fn si_put(
    p: *mut Index,
    k: *const u8,
    n: usize,
    time: f64,
    codex: bool,
) -> usize {
    (*p).upsert(id(k, n), time, codex)
}
#[no_mangle]
unsafe extern "C" fn si_find(p: *const Index, k: *const u8, n: usize) -> isize {
    (*p).ids.get(id(k, n)).map_or(-1, |&i| i as isize)
}
#[no_mangle]
unsafe extern "C" fn si_codex(p: *const Index) -> usize {
    (*p).codex
}
#[no_mangle]
unsafe extern "C" fn si_prefix(p: *const Index) -> usize {
    (*p).prefix
}
type Receive = extern "C" fn(*mut std::ffi::c_void, *const usize, usize);
#[no_mangle]
unsafe extern "C" fn si_order(
    p: *mut Index,
    skip: usize,
    ctx: *mut std::ffi::c_void,
    receive: Receive,
) {
    let idx = &mut *p;
    let mut buf = [0usize; 256];
    let mut n = 0;
    // Ascending iteration starts at the tail. Do not traverse the whole
    // project for a batch that only appended older sessions.
    let count = idx.entries.len() - skip;
    if skip == 0 {
        for &(_, _, slot) in idx.order.iter().rev() {
            buf[n] = slot;
            n += 1;
            if n == buf.len() {
                receive(ctx, buf.as_ptr(), n);
                n = 0;
            }
        }
    } else {
        let tail: Vec<_> = idx.order.iter().take(count).map(|e| e.2).collect();
        for slot in tail.into_iter().rev() {
            buf[n] = slot;
            n += 1;
            if n == buf.len() {
                receive(ctx, buf.as_ptr(), n);
                n = 0;
            }
        }
    }
    if n != 0 {
        receive(ctx, buf.as_ptr(), n)
    }
    idx.prefix = idx.entries.len();
}
