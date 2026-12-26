//! Track the guard protecting a newly bound pointer.
use super::*;

impl Checker<'_> {
    // Keep the original borrow edges. Only a write through the new pointer
    // may reuse the guard proof, and only while it still borrows that guard.
    pub(super) fn guard_binding(&self, arena: &Arena, sc: &mut SCtx, st: &State, mut id: ExprId) -> Option<VarId> {
        if sc.in_trust || sc.defer_base != 0 || !self.is_ty(id, |t| matches!(t, Ty::Ptr { .. })) { return None; }
        loop {
            match *arena.get_expr(id).0 {
                Expr::Call { .. } => return self.guard_receiver(sc, id),
                Expr::Ident(_) if !sc.auto.guard_views.is_empty() => {
                    let ExprRes::Local(name) = self.expr_res.get(&id)? else { return None };
                    let ptr = sc.lookup(name)?;
                    return Self::write_guard(sc, st, ptr);
                }
                Expr::Cast { inner, .. } if self.expr_ty[id.0 as usize] == self.expr_ty[inner.0 as usize] => id = inner,
                Expr::AddrOf(mut place) => loop {
                    // Stop at the first pointer. Reading a pointer field can
                    // leave the protected value, even when its address cannot.
                    match *arena.get_expr(place).0 {
                        Expr::Deref(base) => { id = base; break; }
                        Expr::Field { base, .. } if matches!(self.expr_res.get(&place), Some(ExprRes::FieldAccess(..))) => {
                            if self.is_ty(base, |t| matches!(t, Ty::Ptr { .. })) { id = base; break; }
                            place = base;
                        }
                        _ => return None,
                    }
                },
                _ => return None,
            }
        }
    }
}
