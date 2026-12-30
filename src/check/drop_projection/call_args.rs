//! Plan scoped owners for borrowed call arguments.
use super::*;

impl Checker<'_> {
    // Keep a fresh owner alive through dispatch for a const borrow of it, a field or an element.
    pub(in crate::check) fn plan_arg_address(&mut self, arena: &Arena, sc: &SCtx, sum: &SafetySummaries, call: ExprId, pi: usize, place: ExprId) {
        if sc.auto.caller.is_none() { return; }
        let base = match *arena.get_expr(place).0 {
            Expr::Field { base, .. } if matches!(self.expr_res.get(&place), Some(ExprRes::FieldAccess(..)))
                && self.independent_scalar(self.expr_ty[place.0 as usize]) => base,
            Expr::Index { base, checked: false, .. } if self.scalar_storage(base) => base,
            Expr::StructLit { .. } | Expr::Call { .. } | Expr::Try(_) | Expr::FStr(_) if self.is_ty(place, |t| matches!(t, Ty::Struct(_))) => place,
            _ => return,
        };
        if !sum.is_owning_expr(&self.types, &self.expr_ty, base) || !self.fresh_base(arena, base, self.scalar_storage(base), sum) { return; }
        let f = match self.expr_res.get(&call) {
            Some(&ExprRes::MethodCall { func, .. }) => func,
            _ => if let Some(f) = self.free_call(call) { f } else { return },
        };
        let sig = &self.fns[f.0 as usize];
        if sig.params.len() >= 64 || self.fn_calls_extern.contains(&f) || !self.independent_result(sig)
            || !sig.params.get(pi).is_some_and(|p| p.1 != NO_TY && matches!(self.types.get(p.1), Ty::Ptr { is_const: true, .. }))
            || sig.params.iter().enumerate().any(|(i, p)| i != pi && !self.independent_scalar(p.1)
                && !(p.1 != NO_TY && matches!(self.types.get(p.1), Ty::Ptr { is_const: true, .. })))
            || sum.closes_slot(f, pi + 1) || self.may_keep_view(sum, f, pi + 1) { return; }
        self.drop_temp(arena, sc, base, sc.in_trust, Temp::Pending);
    }

    // A view may borrow a temporary until a synchronous consumer finishes.
    pub(in crate::check) fn plan_arg_view(&mut self, arena: &Arena, sc: &SCtx, sum: &SafetySummaries, call: ExprId, ai: usize, arg: ExprId) -> Option<ExprId> {
        sc.auto.caller?;
        let (recv, fresh) = self.argument_view_receiver(arena, arg, sum)?;
        if !fresh && (matches!(arena.get_expr(call).0, Expr::FStr(_)) || self.indexed_array_root(arena, recv).is_none()) { return None; }
        match self.expr_res.get(&call) {
            Some(&ExprRes::Fn(f) | &ExprRes::MethodCall { func: f, .. }) => {
                let slot = 1 + self.call_arg_order.get(&call).and_then(|ord| ord.get(ai)).copied().unwrap_or(ai);
                if !self.accepts_format_views(f) || self.may_keep_view(sum, f, slot) { return None; }
            }
            Some(ExprRes::Builtin(b)) if Self::is_str_builtin_arg(*b, ai) => {}
            None if matches!(arena.get_expr(call).0, Expr::Binary { op: BinOp::Eq | BinOp::Ne, .. } | Expr::InList { .. }) => {}
            Some(ExprRes::FStr { parts, .. }) => {
                let push = &self.fns[parts[ai].0 as usize];
                if push.name != "push" || !push.recv.is_some_and(|sid| self.is_str_buf(sid)) { return None; }
            }
            // try_push_fstr checks the standard Buf and records the formatters on the outer call.
            None if self.expr_ty[call.0 as usize] == self.types.void && matches!(arena.get_expr(call).0, Expr::FStr(_)) => {}
            _ => return None,
        }
        let cmp_left = match *arena.get_expr(call).0 { Expr::Binary { lhs, .. } => Some(lhs), _ => None };
        let saved_left = cmp_left.filter(|_| ai == 1);
        if !fresh { return self.plan_array_projection(arena, sc, sum, recv, cmp_left.is_some(), saved_left); }
        if cmp_left.is_some() { self.drop_scoped_temp(arena, sc, recv, Temp::Pending, saved_left); }
        else { self.drop_temp(arena, sc, recv, sc.in_trust, Temp::Pending); }
        matches!(self.drops.implicit.temps.get(&recv), Some((_, Temp::Pending))).then_some(recv)
    }
}
