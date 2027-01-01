//! Keep test-only and unused storage out of executable global layouts.
use super::{Inst, MirProgram, reachable_fns};
use crate::check::Checked;
use crate::types::{FnId, align_up};
use std::collections::HashMap;

// Record object boundaries before lowering loses string lengths and array alignment.
#[derive(Debug, Clone)]
pub(super) struct Constant {
    offset: u32,
    len: u32,
    align: u32,
}

#[derive(Default)]
pub(super) struct RodataPool {
    pub(super) bytes: Vec<u8>,
    pub(super) objects: Vec<Constant>,
    map: HashMap<Vec<u8>, u32>,
}

impl RodataPool {
    pub(super) fn intern(&mut self, data: &[u8]) -> u32 {
        if let Some(&off) = self.map.get(data) { return off; }
        let off = self.push(data, 1, true);
        self.map.insert(data.to_vec(), off);
        off
    }

    pub(super) fn intern_aligned(&mut self, data: &[u8], align: u32) -> u32 {
        self.push(data, align.clamp(1, 16), false)
    }

    fn push(&mut self, data: &[u8], align: u32, string: bool) -> u32 {
        let offset = self.bytes.len().next_multiple_of(align as usize);
        self.bytes.resize(offset, 0);
        self.bytes.extend_from_slice(data);
        // Give empty arrays a base distinct from the next object.
        if string || data.is_empty() { self.bytes.push(0); }
        let len = self.bytes.len() - offset;
        self.objects.push(Constant { offset: offset as u32, len: len as u32, align });
        offset as u32
    }
}

fn compact_constants(bytes: &mut Vec<u8>, objects: &mut Vec<Constant>, arrays: usize, sites: Vec<&mut u32>) {
    // A dead function can intern a live string first. Record first use in live MIR instead.
    let mut offsets = HashMap::with_capacity(sites.len().min(objects.len()));
    for off in &sites {
        let rank = offsets.len() as u32;
        offsets.entry(**off).or_insert(rank);
    }

    // Lowering puts aligned arrays before strings. Keep that prefix in declaration order
    // so padding cannot grow. Only reordered strings can overwrite a later source.
    let strings = &mut objects[arrays..];
    let saved = if strings.iter().filter_map(|obj| offsets.get(&obj.offset)).is_sorted() {
        if offsets.len() == objects.len() { return; }
        None
    } else {
        let base = strings[0].offset as usize;
        strings.sort_unstable_by_key(|obj| offsets.get(&obj.offset));
        Some((base, bytes[base..].to_vec()))
    };

    let mut end = 0usize;
    objects.retain_mut(|obj| {
        let Some(slot) = offsets.get_mut(&obj.offset) else { return false };
        let start = end.next_multiple_of(obj.align as usize);
        let old = obj.offset as usize;
        let len = obj.len as usize;
        bytes[end..start].fill(0);
        if let Some((base, source)) = &saved && old >= *base {
            bytes[start..start + len].copy_from_slice(&source[old - base..][..len]);
        } else if old != start {
            bytes.copy_within(old..old + len, start);
        }
        obj.offset = start as u32;
        *slot = obj.offset;
        end = start + len;
        true
    });
    bytes.truncate(end);
    if bytes.is_empty() { bytes.push(0); }
    for off in sites { *off = offsets[&*off]; }
}

impl MirProgram {
    pub(crate) fn compact_globals(&mut self, checked: &Checked, entry: FnId) {
        let all_init = checked.globals.iter().all(|g| g.init.is_some());
        let keep_globals = all_init && self.globals_size != 0;
        if keep_globals && self.constants.is_empty() { return; }
        // The initializer is a root. Its stores and every function it calls stay live.
        let live = reachable_fns(self, &[entry]);
        let mut offsets = HashMap::new();
        let mut sites = Vec::new();
        let mut constants = Vec::new();
        for (f, used) in self.fns.iter_mut().zip(live) {
            if !used { continue; }
            for inst in f.blocks.iter_mut().flat_map(|b| &mut b.insts) {
                match inst {
                    Inst::GlobalAddr(_, off) => constants.push(off),
                    Inst::GlobalDataAddr(_, off) if !keep_globals => {
                        if *off < checked.globals_size { offsets.insert(*off, 0); }
                        sites.push(off);
                    }
                    _ => {}
                }
            }
        }
        compact_constants(&mut self.rodata, &mut self.constants, checked.const_arrays.len(), constants);
        // A reachable zero-sized global can sit at globals_size. Keep a base
        // object for its address even when no global needs compaction.
        if all_init {
            if !sites.is_empty() { self.globals_size = 16; }
            return;
        }

        // Global instructions name bases. Equal offsets can include zero-sized aliases.
        let mut end = 0;
        for g in &checked.globals {
            if g.init.is_some() { offsets.entry(g.offset).or_default(); }
            let Some(slot) = offsets.get_mut(&g.offset) else { continue };
            let layout = checked.types.layout(g.ty);
            end = align_up(end, layout.align);
            *slot = end as u32;
            end += layout.size;
        }
        let Some(delta) = checked.globals_size.checked_sub(align_up(end, 16) as u32) else { return };
        self.globals_size -= delta;
        // An addressable zero-sized global still needs a base symbol.
        if !sites.is_empty() && self.globals_size == 0 { self.globals_size = 16; }
        for off in sites {
            // Vtables follow the aligned global section. Move the whole suffix together.
            *off = if *off >= checked.globals_size { *off - delta } else { offsets[&*off] };
        }
    }
}
