//! Resolve each formal through all its forwarding calls. A byte read needs
//! the backing storage, even when another use only reads the length.
use crate::types::FnId;

type Slot = (u32, usize);
pub(super) type Forward = (usize, Slot);

pub(super) struct Candidate {
    pub(super) slot: Slot,
    pub(super) head: usize,
    pub(super) indexed: bool,
    pub(super) borrowed: bool,
}

// Share the budget between branches. Missing proofs and cycles stay conservative.
fn indexed(all: &[Candidate], calls: &[Forward], c: &Candidate, budget: &mut usize) -> Option<bool> {
    let mut reads = c.indexed;
    let mut head = c.head;
    while head != 0 {
        let (previous, target) = calls[head - 1];
        head = previous;
        *budget = budget.checked_sub(1)?;
        let i = all.binary_search_by_key(&target, |x| x.slot).ok()?;
        reads |= indexed(all, calls, &all[i], budget)?;
    }
    Some(reads)
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(in crate::check::scfg) struct ScalarProjections(Vec<(Slot, bool)>);

impl ScalarProjections {
    pub(super) fn resolve(mut all: Vec<Candidate>, calls: &[Forward]) -> Self {
        all.sort_unstable_by_key(|p| p.slot);
        // A borrowed formal can justify a copy passed by address, never a loan at the call site.
        let values = all.iter().filter(|p| !p.borrowed);
        Self(values.filter_map(|p| Some((p.slot, indexed(&all, calls, p, &mut 32)?))).collect())
    }

    fn lookup(&self, function_id: FnId, formal_index: usize) -> Option<bool> {
        let key = (function_id.0, formal_index);
        let i = self.0.binary_search_by_key(&key, |p| p.0).ok()?;
        Some(self.0[i].1)
    }

    pub(in crate::check::scfg) fn scalar_projection_only(&self, function_id: FnId, formal_index: usize) -> bool {
        self.lookup(function_id, formal_index) == Some(false)
    }

    pub(in crate::check::scfg) fn reads_bytes_only(&self, function_id: FnId, formal_index: usize) -> bool {
        self.lookup(function_id, formal_index).is_some()
    }
}
