use super::*;
use crate::check::safety_util::{covers, match_is_exhaustive};

#[derive(Clone, Copy, PartialEq, Eq)]
enum ExitContext { Coalesce, ReturnOperand, FunctionResult }

impl Checker<'_> {
    pub(in crate::check) fn return_operand_exits(&self, arena: &Arena, id: ExprId) -> bool {
        self.operand_exits(arena, id, ExitContext::ReturnOperand)
    }

    pub(in crate::check) fn return_block_exits(&self, arena: &Arena, body: &[StmtId]) -> bool {
        self.operand_block_exits(arena, body, ExitContext::ReturnOperand)
    }

    pub(in crate::check) fn coalesce_operand_exits(&self, arena: &Arena, id: ExprId) -> bool {
        // Match lowering can leave a result join even when all arms terminate.
        matches!(arena.get_expr(id).0, Expr::Call { .. } | Expr::IfExpr { .. })
            && self.operand_exits(arena, id, ExitContext::Coalesce)
    }

    pub(super) fn check_result_paths(
        &mut self, arena: &Arena, fid: FnId, body: &[StmtId], has_tail: bool,
    ) {
        let fi = fid.0 as usize;
        let sig = &self.fns[fi];
        let ret = sig.ret;
        // A partial match may default to zero only if that will not fabricate an owner.
        // A void tail must always transfer control instead of falling through.
        let missing = ret != self.types.void && ret != self.types.error
            && !self.block_exits(arena, body, has_tail)
            && (!has_tail || self.requires_value(ret, true) || self.zero_closes(ret, &mut Vec::new()));
        if missing && (sig.ret_inferred || !self.function_result_exits(arena, body)) {
            self.missing_result(arena, fi, sig.span, body, has_tail);
        }
    }

    pub(super) fn function_result_exits(&self, arena: &Arena, body: &[StmtId]) -> bool {
        self.operand_block_exits(arena, body, ExitContext::FunctionResult)
    }

    pub(super) fn check_return_val(&mut self, arena: &Arena, ctx: &mut FnCtx, val: Option<ExprId>, span: Span) {
        if self.post_return(ctx, span, "'return' cannot exit an 'ens' postcondition. Use a boolean expression") { return; }
        ctx.value_return |= val.is_some();
        if ctx.in_defer && ctx.report { self.diags.error("E116", span, "'return' is not allowed inside a 'defer' block"); }
        let Some(fid) = ctx.fn_id else { return };
        let (ret, ret_inferred) = (self.fns[fid.0 as usize].ret, self.fns[fid.0 as usize].ret_inferred);
        match val {
            Some(v) => {
                if let Some(&i) = self.closure_bounds.bad_returns.get(&fid) { self.bind_callback_value(arena, v, i); }
                let vt = self.check_expr(arena, ctx, v, (!ret_inferred).then_some(ret));
                self.closure_return(arena, ctx, vt, &[], Some(v));
                let exits = vt == self.types.void && self.return_operand_exits(arena, v);
                if !exits { ctx.note_return(); }
                if ret_inferred {
                    if ctx.report && vt == self.types.void && !self.expr_exits(arena, v, false) { ctx.empty_return.get_or_insert(span); }
                    if vt != self.types.error { self.merge_inferred_ret_expr(arena, ctx, vt, Some(v), arena.get_expr(v).1); }
                } else if ret == vt || !exits {
                    self.check_compat_site(arena, ctx, v, (vt, ret), arena.get_expr(v).1, CompatSite::FunctionResult);
                }
            }
            None => self.check_empty_return(ctx, span, ret, ret_inferred),
        }
    }

    // Revisit callers through the same worklist as inferred result types.
    // Successful returns can occur inside arguments and failure payloads.
    pub(super) fn update_no_success(&mut self, arena: &Arena, ctx: &FnCtx, fid: FnId, body: &[StmtId]) -> bool {
        if !ctx.may_return && self.fns[fid.0 as usize].ret == self.types.void
            && self.function_result_exits(arena, body)
        {
            self.no_success.insert(fid)
        } else {
            self.no_success.remove(&fid)
        }
    }

    // Failure transfers control out of the caller only when propagated.
    pub(in crate::check) fn helper_exits(&self, arena: &Arena, id: ExprId) -> bool {
        let (call, propagate) = match arena.get_expr(id).0 {
            Expr::Try(inner) if self.expr_has_err[inner.0 as usize] => (*inner, true),
            Expr::Call { .. } => (id, false),
            _ => return false,
        };
        // Inference keeps only resolved exits for this body. Full call targets
        // are recorded later, when the checker reports diagnostics.
        if self.body_exits.get(&call) == Some(&BodyExit::Helper) {
            return self.expr_has_err[call.0 as usize] == propagate;
        }
        let Some(ExprRes::Fn(fid) | ExprRes::MethodCall { func: fid, .. }) = self.expr_res.get(&call) else { return false };
        self.fns[fid.0 as usize].fallible == propagate && self.no_success.contains(fid)
    }

    fn operand_exits(&self, arena: &Arena, id: ExprId, context: ExitContext) -> bool {
        match arena.get_expr(id).0 {
            Expr::Call { .. } | Expr::Try(_) => self.is_div_call(arena, id)
                || (context != ExitContext::Coalesce && self.helper_exits(arena, id)),
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                self.operand_if_exits(arena, then_body, elifs, else_body, context)
            }
            Expr::MatchExpr { scrut, arms } if context != ExitContext::Coalesce => {
                self.operand_match_exits(arena, *scrut, arms, context)
            }
            Expr::Trust { body, .. } => self.operand_block_exits(arena, body, context),
            _ => false,
        }
    }

    fn operand_block_exits(&self, arena: &Arena, body: &[StmtId], context: ExitContext) -> bool {
        let can_return = context != ExitContext::Coalesce;
        body.iter().any(|&id| match arena.get_stmt(id).0 {
            Stmt::Return(_) | Stmt::Fail(_) | Stmt::Break | Stmt::Continue if can_return => true,
            Stmt::While { .. } if can_return => self.forever_loops.contains(&id),
            Stmt::Expr(e) => self.operand_exits(arena, *e, context),
            Stmt::Assign { target, op: AssignOp::Set, value }
                if can_return && matches!(arena.get_expr(*target).0, Expr::Ident(name) if name == "_") =>
                self.operand_exits(arena, *value, context),
            Stmt::If { then_body, elifs, else_body, .. } => {
                self.operand_if_exits(arena, then_body, elifs, else_body, context)
            }
            Stmt::Match { scrut, arms } if can_return => self.operand_match_exits(arena, *scrut, arms, context),
            Stmt::DeclVar { ty: Some(_), value: Some(v), .. } if context == ExitContext::FunctionResult => {
                self.body_exits.get(v) == Some(&BodyExit::ScalarInitializer)
            }
            Stmt::Trust { body, .. } => self.operand_block_exits(arena, body, context),
            _ => false,
        })
    }

    fn operand_if_exits(
        &self,
        arena: &Arena,
        then_body: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
        else_body: &[StmtId],
        context: ExitContext,
    ) -> bool {
        !else_body.is_empty()
            && self.operand_block_exits(arena, then_body, context)
            && elifs.iter().all(|(_, _, body)| self.operand_block_exits(arena, body, context))
            && self.operand_block_exits(arena, else_body, context)
    }

    fn operand_match_exits(&self, arena: &Arena, scrut: ExprId, arms: &[MatchArm], context: ExitContext) -> bool {
        let ty = self.expr_ty[scrut.0 as usize];
        self.result_match_exhaustive(ty, arms, false)
            && arms.iter().all(|arm| self.operand_block_exits(arena, &arm.body, context))
    }

    pub(in crate::check) fn result_match_exhaustive(&self, ty: TyId, arms: &[MatchArm], value: bool) -> bool {
        if ty == NO_TY || ty == self.types.error || arms.is_empty() { return false; }
        // A numeric cast can miss all named variants. A value match can use its default,
        // but a control transfer needs an explicit fallback.
        let needs_wild = !value && self.types.enum_id_of(ty).is_some_and(|(id, _)| {
            !self.types.enums[id.0 as usize].is_tagged
        });
        if needs_wild {
            arms.iter().any(|arm| covers(&arm.pat, None))
        } else {
            match_is_exhaustive(&self.types, ty, arms)
        }
    }

    // The initializer has a scalar destination. Keep the arm calls typed void.
    pub(in crate::check) fn scalar_if_exits(&self, arena: &Arena, id: ExprId, to: TyId) -> bool {
        if to == NO_TY || (to != self.types.bool_ && !self.types.is_int(to)) { return false; }
        let Expr::IfExpr { cond_bind: None, then_body, elifs, else_body, .. } = arena.get_expr(id).0 else { return false };
        let exits = |body: &[StmtId]| {
            let Some(&sid) = body.last() else { return false };
            let Stmt::Expr(call) = *arena.get_stmt(sid).0 else { return false };
            self.expr_ty[call.0 as usize] == self.types.void
                && matches!(arena.get_expr(call).0, Expr::Call { .. })
                && self.operand_exits(arena, call, ExitContext::Coalesce)
        };
        exits(then_body) && exits(else_body) && elifs.iter().all(|(bind, _, body)| bind.is_none() && exits(body))
    }
}
