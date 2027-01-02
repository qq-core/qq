//! A literal can borrow fresh buffers until one resolved call returns.
//! Record the consumer during validation, then prove the borrow after effects settle.
use super::*;
use crate::check::{implicit::Temp, scfg::{Facts, summary::{Summary, build_summaries}, temp_view}};

#[derive(Clone, Copy)]
pub(in crate::check) struct Candidate {
    call: ExprId,
    owner: ExprId,
    pub(in crate::check) fid: Option<FnId>,
    pub(in crate::check) slot: usize,
}

impl crate::check::destruction::Destructors {
    pub(crate) fn borrows_elements(&self, id: ExprId) -> bool {
        !self.call_views.is_empty() && self.call_views.contains_key(&id)
    }
}

impl Checker<'_> {
    fn buffer_call(&self, arena: &Arena, item: ExprId) -> bool {
        let ty = self.expr_ty[item.0 as usize];
        if ty == NO_TY || !self.is_str_buf_ty(ty) || !matches!(self.types.get(ty), Ty::Struct(_)) { return false; }
        let call = match *arena.get_expr(item).0 { Expr::Try(e) => e, _ => item };
        matches!(arena.get_expr(call).0, Expr::Call { .. })
    }

    // An array stored on its own or passed indirectly has no proven consumer.
    pub(in crate::check) fn note_array_view(&mut self, arena: &Arena, argument: ExprId, items: &[ExprId], policy: &validate_const::ConstCtx) {
        let Some(&owner) = items.iter().find(|&&e| self.buffer_call(arena, e)) else { return };
        let call = policy.enclosing_call.unwrap_or(argument);
        let slot = if !policy.in_defer && policy.caller.is_some() && let Expr::Call { args, .. } = arena.get_expr(call).0
            && let Some(ai) = args.iter().position(|a| a.value == argument) {
            1 + self.call_arg_order.get(&call).and_then(|o| o.get(ai).copied()).unwrap_or(ai)
        } else { 0 };
        let fid = match self.expr_res.get(&call) {
            Some(&ExprRes::Fn(f) | &ExprRes::MethodCall { func: f, .. }) if slot != 0 => Some(f),
            _ => None,
        };
        self.drops.call_views.entry(argument).and_modify(|v| {
            if v.call != call || v.slot != slot { v.fid = None; }
        }).or_insert(Candidate { call, owner, fid, slot });
    }

    pub(super) fn plan_array_view(&mut self, arena: &Arena, sc: &SCtx, sum: &SafetySummaries, id: ExprId, items: &[ExprId]) -> bool {
        if self.drops.call_views.is_empty() || sc.auto.caller.is_none() || sc.defer_base != 0 { return false; }
        let Some(&Candidate { fid: Some(fid), slot, .. }) = self.drops.call_views.get(&id) else { return false };
        let Some(&(_, pt, _)) = self.fns[fid.0 as usize].params.get(slot - 1) else { return false };
        if pt == NO_TY || !matches!(self.types.get(pt), Ty::Slice { inner, is_const: true } if *inner == self.types.str_)
            || !self.accepts_format_views(fid) || self.may_keep_view(sum, fid, slot) { return false; }
        for &e in items {
            if self.expr_ty[e.0 as usize] == self.types.str_ { continue; }
            if !self.buffer_call(arena, e) || !sum.is_owning_expr(&self.types, &self.expr_ty, e)
                || !(self.fresh_base(arena, e, true, sum) || self.fresh_buf_method(sum, e)) { return false; }
        }
        for &e in items {
            if self.expr_ty[e.0 as usize] == self.types.str_ { continue; }
            if !self.drops.implicit.temps.contains_key(&e) { self.drop_temp(arena, sc, e, sc.in_trust, Temp::Pending); }
            let Some(&(close, Temp::Pending)) = self.drops.implicit.temps.get(&e) else { return false };
            if self.close_globals_mask(sum, close) != 0 { return false; }
        }
        true
    }
}

pub(in crate::check) fn verify(c: &Checked, sum: &Summary, diags: &mut DiagBag,
    mut pending: Option<&mut Vec<(ExprId, ExprId)>>) {
    let cutover = pending.is_some();
    let arena = &c.program.arena;
    for (&argument, &Candidate { call, owner, fid, slot }) in &c.drops.call_views {
        let ok = fid.is_some_and(|f| temp_view::accepts(c, sum, call, argument, f, slot, cutover))
            && matches!(arena.get_expr(argument).0, Expr::ArrayLit(items) if items.iter().all(|&item| {
                if c.ty_of(item) == c.types.str_ { return matches!(arena.get_expr(item).0, Expr::Str(_)); }
                temp_view::producer(c, sum, item, cutover)
                    && (cutover || matches!(c.drops.implicit.temps.get(&item), Some((_, Temp::Pending))))
            }));
        if ok { continue; }
        // A saved array may get a more precise report with its binding at cleanup.
        if slot == 0 && let Some(rows) = &mut pending { rows.push((argument, owner)); }
        else { report(c, diags, owner); }
    }
}

pub(in crate::check) fn report(c: &Checked, diags: &mut DiagBag, owner: ExprId) {
    diags.error("E122", c.program.arena.get_expr(owner).1, view_coerce::TEMP_VIEW);
}

pub(in crate::check) fn finish(c: Checked, sm: &SourceMap, diags: &mut DiagBag, cutover: bool) -> Checked {
    if !cutover && !c.drops.call_views.is_empty() && !diags.has_errors() {
        let sum = build_summaries(&c, sm, &Facts::new(&c));
        verify(&c, &sum, diags, None);
    }
    c
}
