//! Keep the pointer selected by a deferred close stable until cleanup.
use super::*;

impl Walker<'_> {
    fn replaces_slot(&self, write: ScfgPlace, slot: ScfgPlace, end: usize) -> bool {
        if write.root_kind != slot.root_kind || write.root != slot.root { return false; }
        let mut path = self.cfg.projections[slot.projection_start as usize..end].iter();
        let start = write.projection_start as usize;
        let mut depth = 0;
        for p in &self.cfg.projections[start..start + write.projection_len as usize] {
            if p.kind == SC_PROJ_DEREF { depth += 1; continue; }
            depth = 0;
            let Some(q) = path.find(|q| q.kind != SC_PROJ_DEREF) else { return false };
            if p.kind != q.kind { return false; }
            if p.kind == SC_PROJ_INDEX {
                if let (Expr::Int(a), Expr::Int(b)) = (self.expr(ExprId(p.value)), self.expr(ExprId(q.value)))
                    && a != b { return false; }
            } else if p.value != q.value { return false; }
        }
        // Autoderef can precede a field. At the leaf each dereference selects another slot.
        depth <= path.len() || path.any(|p| p.kind != SC_PROJ_DEREF)
    }

    fn pinned_prefix(&self, slot: ScfgPlace, mut operand: ExprId) -> Option<usize> {
        let first = slot.projection_start as usize;
        let pointer = |id| matches!(self.c.types.get(self.c.ty_of(id)), Ty::Ptr { .. } | Ty::Iface(_));
        for i in (first..first + slot.projection_len as usize).rev() {
            let id = self.cfg.projections[i].origin_expr;
            if id != SC_NO && pointer(ExprId(id)) { return Some(i + 1); }
        }
        // The root has no projection. In (*p).close() the final expression is already the owner.
        while let Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Deref(base)
            = *self.expr(operand) {
            operand = base;
        }
        (matches!(self.expr(operand), Expr::Ident(_)) && pointer(operand)).then_some(first)
    }

    // Cleanup resolves the original lexical bindings, including locals declared inside the defer.
    pub(super) fn defer_writes(&mut self, start: usize, marker: usize) {
        if start == marker || self.cfg.failed { return; }
        for i in marker + 1..self.cfg.ops.len() {
            let close = self.cfg.ops[i];
            if close.kind != SC_CLOSE || close.origin_expr == SC_NO { continue; }
            let Some(&slot) = self.cfg.places.get(close.place as usize) else { continue };
            if slot.root_kind == SC_ROOT_TEMP { continue; }
            let Expr::Call { callee, ref args, .. } = *self.expr(ExprId(close.origin_expr)) else { continue };
            let operand = match *self.expr(callee) {
                Expr::Field { base, .. } => base,
                _ => match args.first() { Some(arg) => arg.value, None => continue },
            };
            let Some(end) = self.pinned_prefix(slot, operand) else { continue };
            for j in start..marker {
                let op = self.cfg.ops[j];
                if !matches!(op.kind, SC_ASSIGN | SC_MOVE) || op.dst != op.place || op.target2 != 0 { continue; }
                if let Some(&write) = self.cfg.places.get(op.dst as usize)
                    && self.replaces_slot(write, slot, end) {
                    // A store's second target is the one-based cleanup marker for the diagnostic.
                    self.cfg.ops[j].target2 = marker as u32 + 1;
                }
            }
        }
    }
}
