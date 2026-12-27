use super::*;
use crate::check::safety_util::{covers, match_is_exhaustive};

impl Checker<'_> {
    pub(super) fn return_operand_exits(&self, arena: &Arena, id: ExprId) -> bool {
        self.operand_exits(arena, id, true)
    }

    pub(in crate::check) fn coalesce_operand_exits(&self, arena: &Arena, id: ExprId) -> bool {
        // Match lowering can leave a result join even when all arms terminate.
        matches!(arena.get_expr(id).0, Expr::Call { .. } | Expr::IfExpr { .. })
            && self.operand_exits(arena, id, false)
    }

    fn operand_exits(&self, arena: &Arena, id: ExprId, allow_match: bool) -> bool {
        match arena.get_expr(id).0 {
            Expr::Call { .. } => matches!(self.expr_res.get(&id), Some(ExprRes::Builtin(_)))
                && self.is_div_call(arena, id),
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                self.operand_if_exits(arena, then_body, elifs, else_body, allow_match)
            }
            Expr::MatchExpr { scrut, arms } if allow_match => self.return_match_exits(arena, *scrut, arms),
            Expr::Trust { body, .. } => self.operand_block_exits(arena, body, allow_match),
            _ => false,
        }
    }

    fn operand_block_exits(&self, arena: &Arena, body: &[StmtId], allow_match: bool) -> bool {
        body.iter().any(|&id| match arena.get_stmt(id).0 {
            Stmt::Expr(e) => self.operand_exits(arena, *e, allow_match),
            Stmt::If { then_body, elifs, else_body, .. } => {
                self.operand_if_exits(arena, then_body, elifs, else_body, allow_match)
            }
            Stmt::Match { scrut, arms } if allow_match => self.return_match_exits(arena, *scrut, arms),
            Stmt::Trust { body, .. } => self.operand_block_exits(arena, body, allow_match),
            _ => false,
        })
    }

    fn operand_if_exits(
        &self,
        arena: &Arena,
        then_body: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
        else_body: &[StmtId],
        allow_match: bool,
    ) -> bool {
        !else_body.is_empty()
            && self.operand_block_exits(arena, then_body, allow_match)
            && elifs.iter().all(|(_, _, body)| self.operand_block_exits(arena, body, allow_match))
            && self.operand_block_exits(arena, else_body, allow_match)
    }

    fn return_match_exits(&self, arena: &Arena, scrut: ExprId, arms: &[MatchArm]) -> bool {
        let ty = self.expr_ty[scrut.0 as usize];
        if ty == NO_TY || ty == self.types.error || arms.is_empty()
            || !arms.iter().all(|arm| self.operand_block_exits(arena, &arm.body, true))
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
}
