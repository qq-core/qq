//! Plan the lifetime and cleanup of borrowed call arguments.
use super::*;

impl Checker<'_> {
    // A slice borrows the successful producer, including any try. The slice
    // itself needs no implicit coercion and still evaluates its own bounds.
    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn plan_call_view(&mut self, arena: &Arena, sc: &mut SCtx, sum: &SafetySummaries,
                                 call: ExprId, callee: ExprId, ai: usize, pi: usize, arg: ExprId) -> (TyId, ExprId) {
        if let Expr::AddrOf(place) = *arena.get_expr(arg).0 {
            self.plan_arg_address(arena, sc, sum, call, pi, place);
        }
        let planned_owner = self.plan_arg_view(arena, sc, sum, call, ai, arg);
        let (source, owner) = self.view_parts(arena, arg);
        let pt = self.view_param_type(source, callee, self.expr_res.get(&call), pi);
        self.plan_owner_view(arena, sc, sum, call, ai, (source, owner), pt, self.writable_slice(source, arg, pt));
        (if source == arg { pt } else { NO_TY }, planned_owner.unwrap_or(owner))
    }

    // A later argument can exit through this cleanup. On success its
    // mutations take effect after the callee has written any outputs.
    pub(in crate::check) fn pending_view(&self, sc: &mut SCtx, sum: &SafetySummaries, owner: ExprId, later: bool) -> u64 {
        let Some(&(method, implicit::Temp::Pending)) = self.drops.implicit.temps.get(&owner) else { return 0 };
        let mask = self.close_globals_mask(sum, method);
        if later && mask != 0 { self.pending_receiver(sc, owner, sum); }
        mask
    }

    fn collect_coalesce_view_owners(&self, arena: &Arena, id: ExprId, writable: bool, sum: &SafetySummaries, out: &mut Vec<ExprId>) {
        let Expr::Coalesce { lhs, rhs } = *arena.get_expr(id).0 else { return };
        let cty = self.expr_ty[id.0 as usize];
        if cty == NO_TY { return; }
        for side in [lhs, rhs] {
            let (s, o) = self.view_parts(arena, side);
            // A nested owner is coerced at this join. Descend only for a view.
            if self.fresh_owner_view(arena, (s, o), cty, writable, sum) {
                out.push(o);
            } else if matches!(arena.get_expr(s).0, Expr::Coalesce { .. }) {
                self.collect_coalesce_view_owners(arena, s, writable, sum, out);
            }
        }
    }

    /// Keep the temporary owner of an implicit view or explicit slice until dispatch.
    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn plan_owner_view(
        &mut self, arena: &Arena, sc: &mut SCtx, sum: &SafetySummaries,
        call: ExprId, ai: usize, (source, arg): (ExprId, ExprId), pt: TyId, writable: bool,
    ) {
        if sc.auto.caller.is_none() { return; }
        let mut owners = Vec::new();
        if self.fresh_owner_view(arena, (source, arg), pt, writable, sum) {
            owners.push(arg);
        } else if matches!(arena.get_expr(source).0, Expr::Coalesce { .. }) {
            self.collect_coalesce_view_owners(arena, source, writable, sum, &mut owners);
        }
        match self.expr_res.get(&call) {
            Some(&ExprRes::Fn(f) | &ExprRes::MethodCall { func: f, .. }) => {
                let slot = 1 + self.call_arg_order.get(&call).and_then(|ord| ord.get(ai)).copied().unwrap_or(ai);
                if !self.accepts_format_views(f) || self.may_keep_call_view(sum, f, slot, writable) {
                    return;
                }
            }
            Some(ExprRes::IfaceCall { iface, method, .. }) => {
                let slot = 1 + self.call_arg_order.get(&call).and_then(|ord| ord.get(ai)).copied().unwrap_or(ai);
                let (gm, stores) = sum.iface_summary.get(&(*iface, *method))
                    .map_or((u64::MAX, &[u64::MAX; 64][..]), |e| (e.global, e.stores.as_slice()));
                if self.indirect_may_keep_view(call, slot, 64, gm, stores) { return; }
            }
            Some(ExprRes::EnumConstruct(..)) => {}
            Some(ExprRes::Builtin(b)) if Self::is_str_builtin_arg(*b, ai) => {}
            None if matches!(arena.get_expr(call).0, Expr::Binary { op: BinOp::Eq | BinOp::Ne, .. } | Expr::InList { .. }) => {}
            None if matches!(arena.get_expr(call).0, Expr::Call { callee, .. } if self.is_ty(*callee, |t| matches!(t, Ty::FnPtr { .. } | Ty::Closure { .. }))) => {
                let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else { return };
                let slot = 1 + self.call_arg_order.get(&call).and_then(|ord| ord.get(ai)).copied().unwrap_or(ai);
                if let Some(f) = self.known_fn(*callee, args.len()) {
                    if !self.accepts_format_views(f) || self.may_keep_call_view(sum, f, slot, writable) { return; }
                } else {
                    let ct = self.expr_ty[callee.0 as usize];
                    let limit = if matches!(self.types.get(ct), Ty::Closure { .. }) { 63 } else { 64 };
                    let gm = sum.fnptr_glob.get(&ct).copied().unwrap_or(u64::MAX);
                    let stores = sum.fnptr_stores.get(&ct).map_or(&[u64::MAX; 64][..], Vec::as_slice);
                    if self.indirect_may_keep_view(call, slot, limit, gm, stores) { return; }
                }
            }
            Some(ExprRes::FStr { parts, .. }) => {
                let push = &self.fns[parts[ai].0 as usize];
                if push.name != "push" || !push.recv.is_some_and(|sid| self.is_str_buf(sid)) {
                    return;
                }
            }
            None if self.expr_ty[call.0 as usize] == self.types.void && matches!(arena.get_expr(call).0, Expr::FStr(_)) => {}
            _ => return,
        }
        if owners.is_empty() {
            if !writable && self.warn_leaks && self.owner_view(source, pt) {
                self.warn_projection(arena, sc, sum, arg);
            }
            return;
        }
        for owner in owners {
            if let Expr::Binary { lhs, .. } = *arena.get_expr(call).0 {
                self.drop_scoped_temp(arena, sc, owner, implicit::Temp::Pending, (ai == 1).then_some(lhs));
            } else { self.drop_temp(arena, sc, owner, sc.in_trust, implicit::Temp::Pending); }
        }
    }
}
