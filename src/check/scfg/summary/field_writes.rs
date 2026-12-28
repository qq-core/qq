//! May-write paths relative to an explicit pointer parameter.
use super::*;
use crate::check::scfg::ir::{compose_field, field_tag, last_field, parent_tag};
use std::collections::{BTreeMap, btree_map::Entry};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(in crate::check::scfg) struct FieldWrites {
    paths: [u64; 8],
    len: usize,
}

impl FieldWrites {
    pub(in crate::check::scfg) fn paths(&self) -> &[u64] { &self.paths[..self.len] }

    pub(in crate::check::scfg) fn push(&mut self, path: u64) -> bool {
        if self.paths().contains(&path) { return true; }
        if self.len == self.paths.len() || path == 0 || path & (1 << 52) != 0 { return false; }
        self.paths[self.len] = path;
        self.len += 1;
        true
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(in crate::check::scfg) struct FieldWriteTable {
    rows: BTreeMap<(u32, u32), FieldWrites>,
    pub(super) changes: usize,
}

impl FieldWriteTable {
    pub(in crate::check::scfg) fn get(&self, fid: u32, slot: u32) -> Option<FieldWrites> {
        self.rows.get(&(fid, slot)).copied()
    }

    pub(in crate::check::scfg) fn record(&mut self, fid: u32, slot: u32, paths: FieldWrites) {
        match self.rows.entry((fid, slot)) {
            Entry::Vacant(entry) => { entry.insert(paths); }
            Entry::Occupied(mut entry) => {
                let old = *entry.get();
                if old.len == 0 { return; }
                let mut joined = old;
                if paths.len == 0 || !paths.paths().iter().all(|&p| joined.push(p)) {
                    // Once any write is unknown, the ordinary slot effect covers every path.
                    joined = FieldWrites::default();
                }
                if joined == old { return; }
                entry.insert(joined);
            }
        }
        self.changes += 1;
    }
}

impl Summary {
    pub(in crate::check::scfg) fn call_field_writes(&self, c: &Checked, eid: u32, slot: u32) -> FieldWrites {
        let Some(ExprRes::Fn(fid)) = resolved_call(c, eid) else { return FieldWrites::default() };
        let cs = self.fns[fid.0 as usize];
        if cs.has_defer || cs.has_cleanup_or_dispatch
            || (cs.close_p | cs.close_borrow | cs.reset_p | cs.invoke_p | cs.glob_p | cs.glob_mut) != 0
            || self.slot_facts(cs, slot as usize).scalar_mut {
            return FieldWrites::default();
        }
        self.field_writes.get(fid.0, slot).unwrap_or_default()
    }
}

pub(in crate::check::scfg) fn project_write(base: u64, path: u64) -> u64 {
    let tag = field_tag(path);
    if field_tag(base) == 0 || tag == 0 { return base | path; }
    compose_field(project_write(base, parent_tag(tag) << 24), last_field(tag))
}
