//! Record writes that stay in the original argument's inline storage.
use super::super::{Expr, ExprId, ExprRes, Mask, Ty, Walk, close::stability::stable_binding};
use crate::check::scfg::{ir::compose_field, summary::field_writes::{FieldWrites, project_write}};

#[derive(Clone, Copy)]
pub(in crate::check::scfg::summary_ast) enum Write {
    Store,
    Call(ExprId, u32),
    Unknown,
}

impl Walk<'_> {
    pub(in crate::check::scfg::summary_ast) fn record_field_writes(&mut self, m: Mask, expr: Option<ExprId>, write: Write) {
        if (m.0 | m.1) & !1 == 0 || self.facts.const_validation || self.sig.has_trust || self.sig.has_arena_trust {
            return;
        }
        for (slot, arena) in self.origins.slots(m.0, m.1, m.5) {
            let Some((_, ty, _)) = (slot as usize).checked_sub(1).and_then(|i| self.sig.params.get(i)) else { continue };
            if !matches!(self.c.types.get(*ty), Ty::Ptr { inner, is_const: false }
                if matches!(self.c.types.get(*inner), Ty::Struct(_))) { continue; }
            let prior = self.sum.field_writes.get(self.fid, slot);
            if prior.is_some_and(|paths| paths.paths().is_empty()) { continue; }
            let paths = expr.filter(|_| !arena)
                .and_then(|id| self.inline_write_paths(id, slot as usize, write))
                .filter(|_| prior.is_some() || stable_binding(self, slot as usize))
                .unwrap_or_default();
            self.sum.field_writes.record(self.fid, slot, paths);
        }
    }

    fn inline_write_paths(&self, id: ExprId, slot: usize, write: Write) -> Option<FieldWrites> {
        let mut paths = FieldWrites::default();
        match write {
            Write::Store => {
                // Replacing an owner or a descriptor can also affect storage elsewhere.
                let place = std::iter::successors(Some(id), |&p| self.indexed_storage(p, true)).try_fold(id, |_, p| {
                    let ty = self.c.ty_of(p);
                    (ty != self.c.types.error && !self.facts.moves(ty) && !self.facts.owns(ty) && !self.facts.escape(ty)).then_some(p)
                })?;
                paths.push(self.inline_write_path(place, slot)?).then_some(paths)
            }
            Write::Call(call, callee_slot) => {
                let callee = self.sum.call_field_writes(self.c, call.0, callee_slot);
                if callee.paths().is_empty() { return None; }
                let expr = self.c.program.arena.get_expr(id).0;
                let prefix = if let Expr::AddrOf(inner) = expr { self.inline_write_path(*inner, slot)? }
                    else if self.incoming_pointer(id, slot) { 0 } else { return None };
                callee.paths().iter().all(|&p| paths.push(project_write(prefix, p))).then_some(paths)
            }
            Write::Unknown => None,
        }
    }

    fn incoming_pointer(&self, id: ExprId, slot: usize) -> bool {
        // The empty store path includes identity casts and &*p but excludes field projections.
        self.c.ty_of(id) == self.sig.params[slot - 1].1 && self.store_path(id, slot as u32) == 0
    }

    fn inline_write_path(&self, mut id: ExprId, slot: usize) -> Option<u64> {
        let mut fields = [0; 16];
        let mut len = 0;
        for _ in 0..16 {
            let root = match *self.c.program.arena.get_expr(id).0 {
                Expr::Field { base, .. } => {
                    let Some(&ExprRes::FieldAccess(owner, field)) = self.c.expr_res.get(&id) else { return None };
                    fields[len] = field;
                    len += 1;
                    match *self.c.types.get(self.c.ty_of(base)) {
                        Ty::Struct(sid) if sid == owner => { id = base; continue; }
                        Ty::Ptr { inner, is_const: false } if matches!(self.c.types.get(inner), Ty::Struct(sid) if *sid == owner) => base,
                        _ => return None,
                    }
                }
                Expr::Deref(base) => base,
                _ => return None,
            };
            if !self.incoming_pointer(root, slot) { return None; }
            let path = fields[..len].iter().rev().fold(0, |path, &field| compose_field(path, field as u64));
            return (path & (1 << 52) == 0).then_some(path);
        }
        None
    }
}
