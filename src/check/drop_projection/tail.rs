//! Follow temporary owners to reachable branch results for cleanup and leak warnings.
use super::*;
use crate::check::fx::FxSet;

impl Checker<'_> {
    pub(in crate::check) fn warn_projection(&mut self, arena: &Arena, sc: &mut SCtx, sum: &SafetySummaries, id: ExprId) {
        self.warn_projection_once(arena, &mut sc.seen_e131, sum, id);
    }

    pub(in crate::check) fn warn_projection_once(&mut self, arena: &Arena, seen: &mut FxSet<ExprId>, sum: &impl FreshOwnerFacts, id: ExprId) {
        if !self.warn_leaks || self.drops.implicit.temps.contains_key(&id) { return; }
        let root = self.field_root(arena, id);
        if root != id && self.drops.implicit.temps.contains_key(&root)
            || self.indexed_array_root(arena, root).is_some_and(|array| self.drops.implicit.temps.contains_key(&array)) { return; }
        let Some(id) = self.temporary_owner(arena, id, sum) else { return };
        if self.drops.implicit.temps.contains_key(&id) || seen.contains(&id) { return; }
        if matches!(arena.get_expr(id).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. }) {
            self.projection_values(arena, &Stmt::Expr(id), &mut |this, tail| this.warn_projection_once(arena, seen, sum, tail));
        } else if seen.insert(id) {
            self.diags.warn("E131", arena.get_expr(id).1, "projecting from a temporary owner may leak, bind it for automatic cleanup");
        }
    }

    // Follow only reachable result tails, never the condition or earlier statements.
    pub(in crate::check) fn projection_values(&mut self, arena: &Arena, stmt: &Stmt, visit: &mut impl FnMut(&mut Self, ExprId)) {
        let expr = if let Stmt::Expr(v) = stmt { Some(arena.get_expr(*v).0) } else { None };
        let mut tail = |body: &[StmtId]| {
            if let Some((&last, prefix)) = body.split_last() && !self.stmts_diverge(arena, prefix) {
                self.projection_values(arena, arena.get_stmt(last).0, visit);
            }
        };
        match (stmt, expr) {
            (Stmt::If { then_body, elifs, else_body, .. }, _)
            | (_, Some(Expr::IfExpr { then_body, elifs, else_body, .. })) => {
                tail(then_body);
                for (_, _, b) in elifs { tail(b); }
                tail(else_body);
            }
            (Stmt::Match { arms, .. }, _) | (_, Some(Expr::MatchExpr { arms, .. })) =>
                for a in arms { tail(&a.body); },
            (Stmt::Expr(id), _) => visit(self, *id),
            _ => {}
        }
    }
}
