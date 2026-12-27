//! Refine an unused zero from a typed local initializer or an arithmetic peer.
use super::*;
use crate::ast::visit::Visit;

// Even a shadow or tuple destination pins the original type. A name-only
// walk never rechecks a statement or registers a capture.
struct Mentions<'a> {
    arena: &'a Arena,
    name: &'a str,
    found: bool,
    locals: Vec<&'a str>,
}

impl<'a> Visit<'a> for Mentions<'a> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, name: &'a str) { self.found |= name == self.name; }
    fn bind_typed(&mut self, name: &'a str, _: Option<&'a TypeExpr>) { self.assign(name); }
    fn expr(&mut self, id: ExprId) {
        if self.found { return; }
        match self.arena.get_expr(id).0 {
            Expr::Ident(n) => self.assign(n),
            e => self.children(e),
        }
    }
}

pub(super) fn negative_integer_literal(arena: &Arena, value: ExprId) -> bool {
    let Expr::Unary { op: UnOp::Neg, inner } = arena.get_expr(value).0 else { return false };
    matches!(arena.get_expr(*inner).0, Expr::Int(mag) if (1..=(1_u64 << 63)).contains(mag))
}

impl Checker<'_> {
    pub(super) fn refine_zero(&mut self, arena: &Arena, ctx: &mut FnCtx, prior: &[StmtId], target: ExprId, value: ExprId, goal: TyId) -> bool {
        if !self.types.is_signed(goal) && !self.types.is_float(goal) { return false; }
        self.refine_zero_binding(arena, ctx, prior, target, Some(value), goal)
    }

    pub(in crate::check) fn refine_zero_local(&mut self, arena: &Arena, ctx: &mut FnCtx, prior: &[StmtId], init: ExprId, goal: TyId) {
        if !prior.is_empty() && goal != self.types.u64_ && (self.types.is_int(goal) || self.types.is_float(goal)) {
            self.refine_zero_binding(arena, ctx, prior, init, None, goal);
        }
    }

    fn refine_zero_binding(
        &mut self, arena: &Arena, ctx: &mut FnCtx, prior: &[StmtId],
        target: ExprId, rhs: Option<ExprId>, goal: TyId,
    ) -> bool {
        let Expr::Ident(name) = arena.get_expr(target).0 else { return false };
        let Some((_, _, BindingKind::Zero(decl))) = ctx.local(name) else { return false };
        // A nested statement cannot choose a type for a sibling branch or an outer loop.
        for (i, &sid) in prior.iter().enumerate().rev() {
            let Stmt::Assign { target: id, value: init, .. } = arena.get_stmt(sid).0 else { continue };
            if id != decl { continue; }
            let mut scan = Mentions { arena, name, found: false, locals: Vec::new() };
            scan.block(&prior[i + 1..]);
            // An assignment's right-hand side can observe the original type.
            if let Some(rhs) = rhs { scan.expr(rhs); }
            if scan.found || self.stmts_diverge(arena, prior) { return false; }
            self.check_expr(arena, ctx, *init, Some(goal));
            self.expr_ty[id.0 as usize] = goal;
            self.expr_ty[target.0 as usize] = goal;
            ctx.define(name, goal);
            return true;
        }
        false
    }
}
