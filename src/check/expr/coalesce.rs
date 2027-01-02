use super::*;
use crate::check::safety_util::std_short_name;

impl Checker<'_> {
    pub(super) fn check_coalesce(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId,
        (lhs, rhs): (ExprId, ExprId), expected: Option<TyId>,
        (mode, peer, result): (u8, u8, ResultUse<'_>)) -> TyId {
        let fallback_mode = mode | MODE_BRACED_FALLBACK;
        let literal_none = matches!(arena.get_expr(lhs).0, Expr::None);
        let ty = if literal_none && expected.is_none() {
            let fallback = self.check_expr_inner(arena, ctx, rhs, None, fallback_mode);
            let optional = self.checked_opt(fallback, arena.get_expr(lhs).1, ctx.report);
            self.check_expr(arena, ctx, lhs, Some(optional));
            fallback
        } else {
            let expected_payload = expected.and_then(|ty| self.types.unwrap_opt(ty));
            let mut hint = expected.map(|ty| if expected_payload.is_some() { ty } else { self.types.opt(ty) });
            let fallback = if literal_none && let (Some(opt), Some(payload)) = (expected, expected_payload) {
                // Keep the payload context for generic calls and nested optional literals.
                let rhs_hint = if matches!(arena.get_expr(rhs).0, Expr::None) && !self.types.is_opt(payload) { opt } else { payload };
                let fallback = self.check_expr_inner(arena, ctx, rhs, Some(rhs_hint), fallback_mode);
                if fallback == opt { hint = Some(self.types.opt(opt)); }
                Some(fallback)
            } else { None };
            let usage = ResultUse::Coalesce(expected, arena.get_expr(rhs).0, &result);
            let left = self.check_operand(arena, ctx, lhs, hint, peer, usage);
            let inner = self.types.unwrap_opt(left);
            // A hint only needs a layout if the left operand actually uses it.
            if inner.is_some() && hint == Some(left) {
                self.checked_inline(left, arena.get_expr(lhs).1, ctx.report);
            }
            let ty = inner.unwrap_or(left);
            let rhs_mode = if inner.is_some() { fallback_mode } else { mode };
            let fallback = fallback.unwrap_or_else(|| self.check_expr_inner(arena, ctx, rhs, Some(ty), rhs_mode));
            if ctx.report && inner.is_none() {
                if left != self.types.error && left != NO_TY {
                    let hint = self.vec_get_hint(arena, lhs, left);
                    self.diags.error("E116", arena.get_expr(lhs).1, format!("left operand of '??' must be optional, got '{}'{hint}", self.types.display(left)));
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

    fn vec_get_hint(&self, arena: &Arena, id: ExprId, ty: TyId) -> &'static str {
        if !matches!(arena.get_expr(id).0, Expr::Call { .. }) { return ""; }
        let Some(ExprRes::MethodCall { recv, func }) = self.expr_res.get(&id) else { return ""; };
        let f = &self.fns[func.0 as usize];
        if f.name != "get" || std_short_name(self.mod_meta(), f.module) != Some("vec") { return ""; }
        let origin = f.recv.and_then(|sid| self.types.structs[sid.0 as usize].generic_origin.as_ref());
        if !origin.is_some_and(|(module, name, _)| *module == f.module && name == "Vec") { return ""; }
        // Copy advice needs types that can be read even from a const Vec.
        if !matches!(self.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. } | Ty::Str
            | Ty::Ptr { is_const: true, .. } | Ty::Slice { is_const: true, .. } | Ty::FnPtr { .. }) {
            return ". Vec.get traps out of bounds. Use 'if p=v.at(i):' to borrow the element. Bind a temporary Vec to a local first";
        }
        if matches!(arena.get_expr(*recv).0, Expr::Try(_)) {
            ". Vec.get traps out of bounds. Use '(v?)?[i]' for an optional copy"
        } else {
            ". Vec.get traps out of bounds. Use 'v?[i]' for an optional copy"
        }
    }
}
