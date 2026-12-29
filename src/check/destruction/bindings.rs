//! Track the guard protecting a view into its payload.
use super::*;
use crate::check::{fx::NO_TY, safety_arena::has_ext_mut_ptr};

impl Checker<'_> {
    fn guard_view_type(&self, ty: TyId) -> bool {
        ty != NO_TY && matches!(self.types.get(ty), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)
    }

    // Follow a single return-borrow input through an accessor. External
    // mutable handles in the payload could lead outside the protected value.
    fn guard_call_source(&self, arena: &Arena, sum: &SafetySummaries, id: ExprId) -> Option<ExprId> {
        let (f, recv) = match *self.expr_res.get(&id)? {
            ExprRes::MethodCall { recv, func } => (func, Some(recv)),
            ExprRes::Fn(f) => (f, None),
            _ => return None,
        };
        let i = f.0 as usize;
        let sig = &self.fns[i];
        let mask = sum.fn_ret_borrows[i];
        let effects = sig.declared_effects.union(sig.inferred_effects);
        if !mask.is_power_of_two() || sum.fn_ret_arena[i] != 0 || sum.globals.fn_ret_mask(f) != 0
            || sig.params.len() >= 64 || sig.has_arena_trust || effects.0 & Effects::MEM.0 != 0
            || sig.has_trust && !self.modules[sig.module].is_std
        { return None; }
        let slot = mask.trailing_zeros() as usize;
        if sum.closes_slot(f, slot) || sum.mutates_slot(f, slot) || sum.arena_mutates_slot(f, slot)
            || sum.stores_to_global(f, slot)
        { return None; }
        let input = if slot == 0 { recv? } else {
            let (name, ty, _) = sig.params.get(slot - 1)?;
            if !self.guard_view_type(*ty) { return None; }
            self.actual(arena, id, f, name)?
        };
        let ty = self.expr_ty[input.0 as usize];
        if ty == NO_TY { return None; }
        let payload = match *self.types.get(ty) { Ty::Ptr { inner, .. } | Ty::Slice { inner, .. } => inner, _ => ty };
        (!has_ext_mut_ptr(&self.types, self.mod_meta(), payload, &mut Vec::new())).then_some(input)
    }

    // Follow addresses and borrowed results without following a loaded pointer
    // field. A named alias still needs its original guard loan.
    pub(in crate::check) fn guard_source(&self, arena: &Arena, sum: &SafetySummaries,
        sc: &mut SCtx, st: &State, mut id: ExprId,
    ) -> Option<VarId> {
        if sc.in_trust || sc.defer_base != 0 { return None; }
        let mut place = false;
        loop {
            if place {
                let base = match *arena.get_expr(id).0 {
                    Expr::Deref(p) => { id = p; place = false; continue; }
                    Expr::Field { base, .. } if matches!(self.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) => base,
                    Expr::Index { base, checked: false, .. } if self.guard_indexable(base) => base,
                    _ => return None,
                };
                id = base;
                place = !self.guard_view_type(self.expr_ty[id.0 as usize]);
                continue;
            }
            match *arena.get_expr(id).0 {
                Expr::Call { .. } => {
                    if let Some(g) = self.guard_receiver(sc, id) { return Some(g); }
                    let ty = self.expr_ty[id.0 as usize];
                    if ty == NO_TY || !self.guard_view_type(self.types.unwrap_opt(ty).unwrap_or(ty)) { return None; }
                    id = self.guard_call_source(arena, sum, id)?;
                    place = !self.guard_view_type(self.expr_ty[id.0 as usize]);
                }
                Expr::Ident(_) if !sc.auto.guard_views.is_empty() => {
                    let ExprRes::Local(name) = self.expr_res.get(&id)? else { return None; };
                    let p = sc.lookup(name)?;
                    return Self::write_guard(sc, st, p);
                }
                Expr::Cast { inner, .. } if self.expr_ty[id.0 as usize] == self.expr_ty[inner.0 as usize] => id = inner,
                Expr::AddrOf(p) => { id = p; place = true; }
                Expr::Slice { base, .. } if self.guard_indexable(base) => {
                    id = base;
                    place = !self.guard_view_type(self.expr_ty[id.0 as usize]);
                }
                Expr::Try(inner) => id = inner,
                _ => return None,
            }
        }
    }

    fn guard_indexable(&self, base: ExprId) -> bool {
        let ty = self.expr_ty[base.0 as usize];
        ty != NO_TY && (matches!(self.types.get(ty), Ty::Array { .. } | Ty::Slice { .. } | Ty::Bytes)
            || self.vec_buf_elem(ty).is_some())
    }

    pub(in crate::check) fn guard_binding(&self, arena: &Arena, sum: &SafetySummaries,
        sc: &mut SCtx, st: &State, id: ExprId, optional: bool,
    ) -> Option<VarId> {
        let ty = self.expr_ty[id.0 as usize];
        if ty == NO_TY { return None; }
        let payload = if optional { self.types.unwrap_opt(ty)? } else { ty };
        if !self.guard_view_type(payload) { return None; }
        let id = if optional { id } else { self.guarded_input(arena, id).unwrap_or(id) };
        self.guard_source(arena, sum, sc, st, id)
    }
}

impl SCtx {
    pub(in crate::check) fn bind_guard(&mut self, v: VarId, guard: Option<VarId>) {
        if !self.auto.guard_views.is_empty() { self.auto.guard_views.retain(|&(p, g)| p != v && g != v); }
        if let Some(g) = guard { self.auto.guard_views.push((v, g)); }
    }
}
