use super::*;
use crate::span::Level;

impl Checker<'_> {
    pub(super) fn check_ens(&mut self, arena: &Arena, ctx: &mut FnCtx, ens: &[ExprId], ret: TyId) {
        if ens.is_empty() { return; }
        if ret != self.types.void { ctx.define("ret", ret); }
        ctx.in_ens = true;
        for &e in ens { self.check_cond(arena, ctx, e, None, None); }
        ctx.in_ens = false;
    }

    // Successful returns evaluate postconditions. Error exits skip them.
    pub(in crate::check) fn post_return(&mut self, ctx: &FnCtx, span: Span, message: &str) -> bool {
        if !ctx.in_ens || ctx.in_defer { return false; }
        if ctx.report { self.diags.error("E116", span, message); }
        true
    }

    pub(in crate::check) fn check_extern_contracts(&mut self, arena: &mut Arena, ctx: &mut FnCtx, report: bool) {
        for ei in 0..self.externs.len() {
            if self.externs[ei].reqs.is_empty() && self.externs[ei].ens.is_empty() { continue; }
            let (reqs, ens) = (std::mem::take(&mut self.externs[ei].reqs), std::mem::take(&mut self.externs[ei].ens));
            let (mi, ret) = (self.externs[ei].module, self.externs[ei].ret);
            ctx.reset(None, mi, None, report);
            for (pn, pt) in &self.externs[ei].params { ctx.define(pn, *pt); }
            for &r in &reqs { self.check_cond(arena, ctx, r, None, None); }
            self.check_ens(arena, ctx, &ens, ret);
            (self.externs[ei].reqs, self.externs[ei].ens) = (reqs, ens);
            self.flush_pending_mono(arena);
        }
    }

    pub(in crate::check) fn check_cond(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, bind: Option<&str>, exp: Option<TyId>) -> TyId {
        let before = self.diags.items.len();
        let hint = if bind == Some("$v") { exp.map(|t| self.types.opt(t)) } else { None };
        let t = if bind == Some("$v") {
            self.check_expr_inner(arena, ctx, id, hint, MODE_ALLOW_ERR)
        } else {
            self.check_expr(arena, ctx, id, hint)
        };
        if !ctx.report || t == self.types.error { return t; }
        if bind == Some("$v") && self.types.is_opt(t) && self.expr_has_err[id.0 as usize] {
            let (e, span) = arena.get_expr(id);
            self.emit_e112(e, span, id, ctx, false);
        }
        let msg = match bind {
            None if t != self.types.bool_ => self.condition_type_message(t),
            Some("$v") if !self.types.is_opt(t) => if self.expr_has_err[id.0 as usize] {
                "cannot use 'else' on a fallible expression (use '!_: ...' or 'catch { _: ... }' for errors, 'else' is for '?T' optionals)".into()
            } else if matches!(arena.get_expr(id).0, Expr::Catch { .. }) {
                if self.diags.items.len() != before { return t; }
                format!("catch yields '{}'. 'else' requires an optional. Remove 'else' or use an optional result", self.types.display(t))
            } else {
                "binding with 'else' requires an optional".into()
            },
            Some(_) if !self.types.is_opt(t) && (!self.types.is_scalar(t) || self.types.is_float(t) || t == self.types.void) => {
                if self.catch_none_condition(arena, id, t, before) { return t; }
                if t != self.types.void && !self.expr_has_err[id.0 as usize]
                    && !self.diags.items[before..].iter().any(|d| d.level == Level::Error)
                    && matches!(arena.get_expr(id).0, Expr::Catch { arms, .. }
                        if !arms.is_empty() && arms.iter().all(|a| self.stmts_diverge(arena, &a.body)))
                {
                    format!("catch yields '{}'. Use a plain assignment for the result", self.types.display(t))
                } else {
                    "condition binding requires an optional or non-floating scalar".into()
                }
            }
            _ => return t,
        };
        self.diags.error("E116", arena.get_expr(id).1, msg);
        t
    }
}
