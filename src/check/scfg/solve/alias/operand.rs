use super::*;

#[derive(Clone, Copy)]
pub(super) struct AliasPlace {
    pub(super) key: u64,
    pub(super) group: usize,
    pub(super) mutable: bool,
    pub(super) expr: Option<ExprId>,
    pub(super) slot_address: bool,
    pub(super) direct: bool,
}

impl AliasPlace {
    pub(super) fn write(key: u64, group: usize) -> Self {
        Self { key, group, mutable: true, expr: None, slot_address: false, direct: false }
    }
}

struct Access {
    key: u64,
    slot: Option<u64>,
    write: bool,
}

impl Access {
    fn new(key: u64, slot: Option<(u64, u64)>, write: bool) -> Self {
        Self { key, slot: slot.filter(|s| s.0 == key).map(|s| s.1), write }
    }
}

// An indexed operand reads storage while the expression runs. Its result
// can be a detached scalar, so these reads do not become callee loans.
#[derive(Default)]
pub(super) struct Effects {
    pub(super) pending: Vec<write::Pending>,
    pub(super) writes: Vec<u64>,
    pub(super) indexed: bool,
    pub(super) reads: Vec<u64>,
    accesses: Vec<Access>,
    pub(super) hit: u64,
    previous: usize,
    recorded: usize,
}

impl Effects {
    pub(super) fn operands() -> Self { Self { indexed: true, ..Self::default() } }

    pub(super) fn read(&mut self, c: &Checked, cfg: &Scfg, st: &State, eid: ExprId, base: ExprId) {
        write::argument(c, cfg, st, base, true, 0, &mut self.reads);
        let slot = indexed_slot(c, cfg, eid);
        self.accesses.extend(self.reads.drain(..).map(|key| Access::new(key, slot, false)));
    }

    fn record(&mut self, end: usize, slot: Option<(u64, u64)>) {
        for &key in &self.writes[self.recorded..end] {
            self.accesses.push(Access::new(key, slot, true));
        }
        self.recorded = end;
    }

    // A pointer loaded from a slot can name any element. Only an address
    // of the slot itself proves which element the nested call writes.
    pub(super) fn address(&mut self, c: &Checked, cfg: &Scfg, eid: ExprId, start: usize) {
        if !self.indexed || start == self.writes.len() { return; }
        let id = match *c.program.arena.get_expr(eid).0 {
            Expr::Cast { inner, .. } if matches!((c.types.get(c.ty_of(eid)), c.types.get(c.ty_of(inner))),
                (Ty::Ptr { inner: a, .. }, Ty::Ptr { inner: b, .. }) if a == b) => inner,
            _ => eid,
        };
        if matches!(c.program.arena.get_expr(id).0, Expr::AddrOf(_))
            && let Some(slot) = indexed_slot(c, cfg, id)
        {
            self.record(start, None);
            self.record(self.writes.len(), Some(slot));
        }
    }

    pub(super) fn merge(&mut self, vals: &mut Vec<AliasPlace>, group: usize) -> bool {
        self.record(self.writes.len(), None);
        let (before, current) = self.accesses.split_at(self.previous);
        if let Some(b) = current.iter().find_map(|a| before.iter().find(|b| {
            a.write != b.write && overlap(a.key, b.key)
                && !(a.key == b.key && a.slot.zip(b.slot).is_some_and(|(i, j)| i != j))
        })) { self.hit = b.key; return true; }
        self.previous = self.accesses.len();
        self.recorded = 0;
        vals.extend(self.writes.drain(..).map(|k| AliasPlace::write(k, group)));
        false
    }
}
