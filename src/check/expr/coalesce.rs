use super::*;

impl Checker<'_> {
    pub(super) fn check_coalesce(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, (lhs, rhs): (ExprId, ExprId), expected: Option<TyId>, (mode, peer): (u8, u8)) -> TyId {
        let ty = if matches!(arena.get_expr(lhs).0, Expr::None) && expected.is_none() {
            let fallback = self.check_expr_inner(arena, ctx, rhs, None, mode);
            let optional = self.types.opt(fallback);
            self.check_expr(arena, ctx, lhs, Some(optional));
            fallback
        } else {
            let hint = expected.map(|t| if self.types.is_opt(t) { t } else { self.types.opt(t) });
            let left = self.check_expr_inner(arena, ctx, lhs, hint, peer);
            let inner = self.types.unwrap_opt(left);
            let ty = inner.unwrap_or(left);
            let fallback = self.check_expr_inner(arena, ctx, rhs, Some(ty), mode);
            if ctx.report && inner.is_none() {
                if left != self.types.error && left != NO_TY {
                    self.diags.error("E116", arena.get_expr(lhs).1, "left operand of '??' must be optional");
                }
                self.types.error
            } else {
                let exits = fallback == self.types.void && inner.is_some() && self.coalesce_operand_exits(arena, rhs);
                if !exits { self.check_compat_expr(arena, ctx, rhs, fallback, ty, arena.get_expr(rhs).1); }
                ty
            }
        };
        if self.const_arr_exprs.contains(&lhs) || self.const_arr_exprs.contains(&rhs) { self.const_arr_exprs.insert(id); }
        if self.packed_arr_exprs.contains(&lhs) || self.packed_arr_exprs.contains(&rhs) { self.packed_arr_exprs.insert(id); }
        ty
    }
}
