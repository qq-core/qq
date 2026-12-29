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

    fn pin_writes(&mut self, start: usize, marker: usize, place: u32, operand: ExprId) {
        let Some(&slot) = self.cfg.places.get(place as usize) else { return };
        if slot.root_kind == SC_ROOT_TEMP { return; }
        let Some(end) = self.pinned_prefix(slot, operand) else { return };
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

    // Read the binding recorded inside the deferred body, before its locals went out of scope.
    fn argument_place(&mut self, id: ExprId) -> Option<u32> {
        if let Some(&p) = self.cfg.expr_places.get(&id.0) { return Some(p); }
        let Expr::Index { base, idx, .. } = *self.expr(id) else { return None };
        let p = self.argument_place(base)?;
        Some(self.project(p, SC_PROJ_INDEX, idx.0, id))
    }

    pub(super) fn defer_writes(&mut self, start: usize, marker: usize) {
        if self.cfg.failed { return; }
        // The marker's aux is the exclusive end of this cleanup on this exit edge.
        self.cfg.ops[marker].aux = self.cfg.ops.len() as u32;
        if start == marker { return; }
        for i in marker + 1..self.cfg.ops.len() {
            let op = self.cfg.ops[i];
            if !matches!(op.kind, SC_CLOSE | SC_CALL) || op.origin_expr == SC_NO { continue; }
            let Expr::Call { callee, ref args, .. } = *self.expr(ExprId(op.origin_expr)) else { continue };
            let receiver = match *self.expr(callee) { Expr::Field { base, .. } => Some(base), _ => None };
            if op.kind == SC_CLOSE {
                if let Some(id) = receiver.or_else(|| args.first().map(|a| a.value)) {
                    self.pin_writes(start, marker, op.place, id);
                }
                continue;
            }
            let Some(sum) = self.defer_sum else { continue };
            let Some(fid) = summary::direct_call_id(self.c, op.origin_expr) else { continue };
            if let Some(id) = receiver && sum.must_close(fid, 0) { self.pin_writes(start, marker, op.place, id); }
            for arg in args::actual_args(self.c, op.origin_expr) {
                let Some(pi) = arg.param else { continue };
                if !sum.must_close(fid, pi as u32 + 1) { continue; }
                let mut id = arg.expr;
                while let Expr::Cast { inner, .. } | Expr::AddrOf(inner) = *self.expr(id) { id = inner; }
                if let Some(place) = self.argument_place(id) { self.pin_writes(start, marker, place, id); }
            }
        }
    }
}
