use super::*;
use crate::check::safety_util::{covers, match_is_exhaustive};

#[derive(Clone, Copy, PartialEq, Eq)]
enum ExitContext { Coalesce, ReturnOperand, FunctionResult }

impl Checker<'_> {
    pub(in crate::check) fn return_operand_exits(&self, arena: &Arena, id: ExprId) -> bool {
        self.operand_exits(arena, id, ExitContext::ReturnOperand)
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

    fn operand_exits(&self, arena: &Arena, id: ExprId, context: ExitContext) -> bool {
        match arena.get_expr(id).0 {
            Expr::Call { .. } => matches!(self.expr_res.get(&id), Some(ExprRes::Builtin(_)))
                && self.is_div_call(arena, id),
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
                let to = self.expr_ty[v.0 as usize];
                self.stmt_var_ty.get(&id) == Some(&to) && self.scalar_if_exits(arena, *v, to)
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
        if ty == NO_TY || ty == self.types.error || arms.is_empty()
            || !arms.iter().all(|arm| self.operand_block_exits(arena, &arm.body, context))
        {
            return false;
        }
        // A numeric cast can produce a fieldless enum with no matching variant.
        let needs_wild = self.types.enum_id_of(ty).is_some_and(|(id, _)| {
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
