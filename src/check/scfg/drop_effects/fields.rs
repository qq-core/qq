//! Direct owning fields share the local liveness walk, with independent bits.
//! Keep the field number separate from any compressed alias key.
use super::*;

#[derive(Default)]
pub(super) struct Fields {
    locals: usize,
    members: Vec<(usize, usize)>,
}

fn member(cfg: &Scfg, pid: u32, params: usize) -> Option<(usize, usize)> {
    let p = cfg.places.get(pid as usize)?;
    if p.projection_len != 1 { return None; }
    let pr = cfg.projections[p.projection_start as usize];
    if pr.kind != SC_PROJ_FIELD { return None; }
    let parent = match p.root_kind {
        SC_ROOT_LOCAL => p.root as usize,
        SC_ROOT_PARAM if p.root > 0 && p.root as usize <= params => p.root as usize - 1,
        _ => return None,
    };
    Some((parent, pr.value as usize))
}

// A shared flag identifies the field, but only writes reached with a live
// value can close it. Each write can gain liveness at a loop back edge.
#[derive(Default)]
pub(super) struct Stores {
    slots: FxMap<usize, Vec<(StmtId, bool)>>,
    fields: FxMap<(usize, u32), (usize, u32)>,
}

impl Stores {
    pub(super) fn add(&mut self, slot: usize, source: u32, sid: StmtId, field: bool) {
        let writes = self.slots.entry(slot).or_default();
        if field {
            let rank = self.fields.len() as u32;
            // Each exit can lower the same defer. Join all copies into its first entry.
            let std::collections::hash_map::Entry::Vacant(entry) = self.fields.entry((slot, source)) else { return };
            entry.insert((writes.len(), rank));
        }
        writes.push((sid, !field));
    }

    pub(super) fn live(&mut self, slot: usize, op: ScfgOp, owner: &mut Owner, cfg: &Scfg, c: &Checked, trusted: bool) {
        if let Some(&(index, rank)) = self.fields.get(&(slot, op.origin_expr)) {
            self.slots.get_mut(&slot).unwrap()[index].1 = true;
            owner.live_field(&c.program.arena, target(cfg, op.dst), rank, trusted);
        } else {
            owner.trusted &= trusted;
        }
    }

    pub(super) fn take(&mut self, slot: usize) -> Vec<(StmtId, bool)> {
        self.slots.remove(&slot).unwrap_or_default()
    }
}

fn target(cfg: &Scfg, pid: u32) -> ExprId {
    let p = cfg.places[pid as usize];
    ExprId(cfg.projections[p.projection_start as usize].origin_expr)
}

impl Fields {
    pub(super) fn collect(paths: &Paths<'_>, cfg: &Scfg, owners: &mut Vec<Option<Owner>>, params: usize) -> Self {
        let mut fields = Self { locals: owners.len(), members: Vec::new() };
        for &o in &cfg.ops {
            if o.kind != SC_MOVE || o.place != o.dst || !paths.assignments.contains_key(&ExprId(o.origin_expr)) { continue; }
            let Some(key) = member(cfg, o.dst, params) else { continue };
            let Some(src) = owners[key.0] else { continue };
            if fields.members.contains(&key) { continue; }
            let target = target(cfg, o.dst);
            fields.members.push(key);
            owners.push(Some(Owner::new(src.caller, site(o), paths.c.ty_of(target))));
        }
        fields
    }

    pub(super) fn slot(&self, cfg: &Scfg, pid: u32, params: usize) -> Option<usize> {
        let key = member(cfg, pid, params)?;
        self.members.iter().position(|&k| k == key).map(|i| self.locals + i)
    }

    pub(super) fn get(&self, slot: usize) -> Option<(usize, usize)> {
        self.members.get(slot.checked_sub(self.locals)?).copied()
    }

    // A whole write also reinitializes each tracked child. The old children
    // close with their parent, never as independent exits.
    pub(super) fn children(&self, slot: Option<usize>, base: usize, end: usize) -> u64 {
        if self.members.is_empty() || end <= self.locals { return 0; }
        let Some(parent) = slot.filter(|&i| i < self.locals) else { return 0 };
        let mut bits = 0;
        for i in base.max(self.locals)..end {
            if self.members[i - self.locals].0 == parent { bits |= 1 << (i - base); }
        }
        bits
    }
}
