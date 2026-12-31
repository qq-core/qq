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

#[derive(Clone, Copy)]
struct ZeroBinding { decl: ExprId, init: ExprId }

fn only_expr(arena: &Arena, body: &[StmtId]) -> Option<ExprId> {
    let [sid] = body else { return None };
    if let Stmt::Expr(e) = *arena.get_stmt(*sid).0 { Some(e) } else { None }
}

impl Checker<'_> {
    fn has_zero_rhs_peer(&self, arena: &Arena, ctx: &FnCtx, rhs: ExprId) -> bool {
        let (mut literal, mut typed) = (false, false);
        let mut atom = |id| match arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) => { literal = true; true }
            Expr::Ident(name) if ctx.lookup(name).is_some_and(|t| self.zero_assignment_ty(t)) => {
                typed = true;
                true
            }
            _ if negative_integer_literal(arena, id) => { literal = true; true }
            _ => false,
        };
        let scalar = match arena.get_expr(rhs).0 {
            Expr::Binary { op: BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div, lhs, rhs } => atom(*lhs) && atom(*rhs),
            Expr::IfExpr { cond_bind: None, then_body, elifs, else_body, .. } => {
                only_expr(arena, then_body).is_some_and(&mut atom) && only_expr(arena, else_body).is_some_and(&mut atom)
                    && elifs.iter().all(|(bind, _, body)| bind.is_none() && only_expr(arena, body).is_some_and(&mut atom))
            }
            Expr::MatchExpr { arms, .. } => arms.iter().all(|arm| {
                !super::super::patterns::pat_binds(&arm.pat) && only_expr(arena, &arm.body).is_some_and(&mut atom)
            }),
            _ => false,
        };
        scalar && literal && typed
    }

    fn zero_assignment_ty(&self, ty: TyId) -> bool { self.types.is_signed(ty) || self.types.is_float(ty) }

    pub(super) fn check_zero_rhs(&mut self, arena: &Arena, ctx: &mut FnCtx, prior: &[StmtId], target: ExprId, rhs: ExprId) -> (TyId, TyId) {
        // Let numeric peers choose the type when the target is still an unused zero.
        // Keep the destination hint for expressions that need contextual typing.
        let peer = self.has_zero_rhs_peer(arena, ctx, rhs);
        let binding = if peer { self.zero_binding(arena, ctx, prior, target, Some(rhs)) } else { None };
        let base = self.types.u64_;
        let vt = self.check_expr(arena, ctx, rhs, binding.is_none().then_some(base));
        let binding = if !self.zero_assignment_ty(vt) { None } else if peer { binding }
            else { self.zero_binding(arena, ctx, prior, target, Some(rhs)) };
        if let Some(binding) = binding { self.apply_zero_binding(arena, ctx, target, binding, vt); }
        (vt, if binding.is_some() { vt } else { base })
    }

    pub(super) fn refine_zero(&mut self, arena: &Arena, ctx: &mut FnCtx, prior: &[StmtId], target: ExprId, value: ExprId, goal: TyId) -> bool {
        if !self.zero_assignment_ty(goal) { return false; }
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
        let Some(binding) = self.zero_binding(arena, ctx, prior, target, rhs) else { return false };
        self.apply_zero_binding(arena, ctx, target, binding, goal);
        true
    }

    fn zero_binding(&self, arena: &Arena, ctx: &FnCtx, prior: &[StmtId], target: ExprId, rhs: Option<ExprId>) -> Option<ZeroBinding> {
        let Expr::Ident(name) = arena.get_expr(target).0 else { return None };
        let (_, _, BindingKind::Zero(decl)) = ctx.local(name)? else { return None };
        // A nested statement cannot choose a type for a sibling branch or an outer loop.
        for (i, &sid) in prior.iter().enumerate().rev() {
            let Stmt::Assign { target: id, value: init, .. } = arena.get_stmt(sid).0 else { continue };
            if id != decl { continue; }
            let mut scan = Mentions { arena, name, found: false, locals: Vec::new() };
            scan.block(&prior[i + 1..]);
            // An assignment's right-hand side can observe the original type.
            if let Some(rhs) = rhs { scan.expr(rhs); }
            if scan.found || self.stmts_diverge(arena, prior) { return None; }
            return Some(ZeroBinding { decl: *id, init: *init });
        }
        None
    }

    fn apply_zero_binding(&mut self, arena: &Arena, ctx: &mut FnCtx, target: ExprId, binding: ZeroBinding, goal: TyId) {
        let Expr::Ident(name) = arena.get_expr(target).0 else { unreachable!() };
        self.check_expr(arena, ctx, binding.init, Some(goal));
        self.expr_ty[binding.decl.0 as usize] = goal;
        self.expr_ty[target.0 as usize] = goal;
        ctx.refine_local(name, goal);
    }
}
