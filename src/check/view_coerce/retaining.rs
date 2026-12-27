//! Check whether a call can retain a view of a temporary owner.
use super::*;

impl Checker<'_> {
    fn report_temp_owner_view(&mut self, arena: &Arena, arg: ExprId, global: Option<Span>, sc: &mut SCtx) -> bool {
        let span = arena.get_expr(arg).1;
        if let Some(call) = global {
            let origin = crate::span::EffectOrigin { span: call, reason: "this call may store the view in a global".into(), chain: Vec::new() };
            self.emit_e122_origin(sc, span, "this argument borrows a temporary owner. Pass data with global lifetime or have the callee make an owned copy".into(), Some(origin));
            true
        } else { self.emit_e122(sc, span, TEMP_VIEW.into()); false }
    }

    /// Report an argument's temporary view and return whether it already has the global-retention hint.
    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn check_call_temp_owner_view(
        &mut self,
        arena: &Arena,
        func: FnId,
        slot: usize,
        arg: ExprId,
        pt: TyId,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        global: Option<Span>,
    ) -> bool {
        if sc.in_trust || sc.fn_has_mem { return false; }
        let source = self.slice_source(arena, arg);
        let writable = self.writable_slice(source, arg, pt);
        let direct = (writable || self.owner_view(source, pt)) && self.temporary_owner(arena, source, sum).is_some();
        if (direct || self.has_temp_view(arena, arg, sum, sc.auto.cloop > 0, 0))
            && self.may_keep_call_view(sum, func, slot, writable)
        {
            return self.report_temp_owner_view(arena, arg, global, sc);
        }
        false
    }

    /// True iff an indirect call (`iface`, `fnptr`, or `closure`) may retain a view passed at `slot`.
    pub(super) fn indirect_may_keep_view(&self, call: ExprId, slot: usize, limit: usize, gm: u64, stores: &[u64]) -> bool {
        self.is_escape_expr_ty(call)
            || slot >= limit
            || gm & (1u64 << slot) != 0
            || stores.iter().any(|&row| row & (1u64 << slot) != 0)
    }

    /// Reject indirect calls retaining an implicit or sliced view of a temporary owner (E122).
    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn check_indirect_temp_owner_view(
        &mut self, arena: &Arena, call: ExprId, arg: ExprId, pi: usize,
        limit: usize, gm: u64, stores: &[u64], sum: &SafetySummaries, sc: &mut SCtx, global: Option<Span>,
    ) -> bool {
        if sc.in_trust || sc.fn_has_mem { return false; }
        let Expr::Call { callee, .. } = *arena.get_expr(call).0 else { return false };
        let Some(pt) = self.call_param_type(callee, self.expr_res.get(&call), pi) else { return false };
        let source = self.slice_source(arena, arg);
        let direct = (self.owner_view(source, pt) || self.writable_slice(source, arg, pt))
            && self.temporary_owner(arena, source, sum).is_some();
        if (direct || self.has_temp_view(arena, arg, sum, sc.auto.cloop > 0, 0))
            && self.indirect_may_keep_view(call, pi + 1, limit, gm, stores)
        {
            return self.report_temp_owner_view(arena, arg, global, sc);
        }
        false
    }
}
