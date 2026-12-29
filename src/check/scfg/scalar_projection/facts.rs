//! Resolve each formal through all its forwarding calls. A byte read needs
//! the backing storage, even when another use only reads the length.
use super::{BLOCKED, INDEXED, READ, Scan, UNREAD, byte_view, scalar};
use crate::ast::Decl;
use crate::check::{Checked, fx::FxSet, scfg::Facts};
use crate::types::{FnId, Ty};

type Slot = (u32, usize);
pub(super) type Forward = (usize, Slot);

struct Candidate {
    slot: Slot,
    head: usize,
    indexed: bool,
    borrowed: bool,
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
    pub(in super::super) fn collect(c: &Checked, facts: &Facts) -> Self {
        let declared: FxSet<_> = c
            .program
            .modules
            .iter()
            .enumerate()
            .flat_map(|(mi, module)| {
                module.decls.iter().filter_map(move |d| match d {
                    Decl::Fn(f) => Some((mi, f.span.file, f.span.start)),
                    _ => None,
                })
            })
            .collect();
        let mut candidates = Vec::new();
        let mut calls = Vec::new();
        let mut states = Vec::new();
        let mut heads = Vec::new();
        for (fid, _, req, ens, body) in &c.fn_bodies {
            if body.is_empty() || !req.is_empty() || !ens.is_empty() {
                continue;
            }
            let Some(sig) = c.fns.get(fid.0 as usize) else { continue };
            if sig.id != *fid || sig.has_trust || !declared.contains(&(sig.module, sig.span.file, sig.span.start)) {
                continue;
            }
            states.clear();
            states.extend(sig.params.iter().enumerate().map(|(i, (name, ty, implicit))| {
                let value = match *c.types.get(*ty) {
                    Ty::Ptr { is_const: true, inner } if !sig.fallible && scalar(c, sig.ret)
                        && (sig.declared_effects.0 | sig.inferred_effects.0) == 0 => inner,
                    _ => *ty,
                };
                let record = matches!(c.types.get(value), Ty::Struct(sid) if !c.types.structs[sid.0 as usize].opaque);
                if (record || byte_view(c, *ty))
                    && !facts.moves(value)
                    && !implicit
                    && name != "_"
                    && sig.default_of(i).is_none()
                    && sig.params.iter().filter(|p| p.0 == *name).count() == 1
                {
                    UNREAD
                } else {
                    BLOCKED
                }
            }));
            if !states.contains(&UNREAD) {
                continue;
            }
            heads.clear();
            heads.resize(states.len(), 0);
            let first = calls.len();
            let mut scan = Scan {
                heads: &mut heads,
                calls: &mut calls,
                c,
                sig,
                states: &mut states,
                unsupported: false,
            };
            scan.block(body, scalar(c, sig.ret) || sig.ret == c.types.void, 0);
            if scan.unsupported {
                calls.truncate(first);
                continue;
            }
            for (i, &state) in states.iter().enumerate() {
                if matches!(state, READ | INDEXED) {
                    candidates.push(Candidate {
                        slot: (fid.0, i),
                        head: heads[i],
                        indexed: state == INDEXED,
                        borrowed: matches!(c.types.get(sig.params[i].1), Ty::Ptr { .. }),
                    });
                }
            }
        }
        Self::resolve(candidates, &calls)
    }

    fn resolve(mut all: Vec<Candidate>, calls: &[Forward]) -> Self {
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
