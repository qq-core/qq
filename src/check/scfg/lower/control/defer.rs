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

    // Cleanup resolves the original lexical bindings, including locals declared inside the defer.
    pub(super) fn defer_writes(&mut self, start: usize, marker: usize) {
        if start == marker || self.cfg.failed { return; }
        for i in marker + 1..self.cfg.ops.len() {
            let close = self.cfg.ops[i];
            if close.kind != SC_CLOSE { continue; }
            let Some(&slot) = self.cfg.places.get(close.place as usize) else { continue };
            let first = slot.projection_start as usize;
            let Some(pin) = (first..first + slot.projection_len as usize).rev().find(|&j| {
                let id = self.cfg.projections[j].origin_expr;
                id != SC_NO && matches!(self.c.types.get(self.c.ty_of(ExprId(id))), Ty::Ptr { .. } | Ty::Iface(_))
            }) else { continue };
            for j in start..marker {
                let op = self.cfg.ops[j];
                if !matches!(op.kind, SC_ASSIGN | SC_MOVE) || op.dst != op.place || op.target2 != 0 { continue; }
                if let Some(&write) = self.cfg.places.get(op.dst as usize)
                    && self.replaces_slot(write, slot, pin + 1) {
                    // A store's second target is the one-based cleanup marker for the diagnostic.
                    self.cfg.ops[j].target2 = marker as u32 + 1;
                }
            }
        }
    }
}
