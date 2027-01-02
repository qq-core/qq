use super::{Arena, Checker, Expr, ExprId, FnCtx, Span, Stmt, StmtId, TyId};

#[derive(Clone, Copy, PartialEq, Eq)]
enum NoneArms {
    Disabled,
    Track,
    Seen,
    // Keep concrete peers in case they need to displace the default ?uint.
    // A dead none tail can preserve an existing join but cannot force a lift.
    Defaulted { payload: Option<TyId>, live: bool },
    Lift,
}

pub(super) struct Join {
    pub(super) ty: TyId,
    pub(super) div: bool,
    flags: u8,
    none: NoneArms,
    void_tail: Option<StmtId>,
}

// An exit has no result. Any concrete tail settles the nested branch's payload.
// Retag only after a read-only walk confirmed every result is an untyped none.
fn walk_none(arena: &Arena, body: &[StmtId], visit: &mut impl FnMut(ExprId)) -> Option<bool> {
    let stmt = arena.get_stmt(*body.last()?).0;
    let expr = if let Stmt::Expr(id) = stmt { Some((*id, arena.get_expr(*id).0)) } else { None };
    let found = match (stmt, expr) {
        (_, Some((_, Expr::None))) => true,
        (Stmt::Return(_) | Stmt::Fail(_) | Stmt::Break | Stmt::Continue, _) => false,
        (Stmt::Trust { body, .. }, _) | (_, Some((_, Expr::Trust { body, .. }))) =>
            walk_none(arena, body, visit)?,
        (Stmt::If { cond_bind, cond, then_body, elifs, else_body }, _)
        | (_, Some((_, Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body }))) => {
            let parts = super::IfParts { cond_bind, cond: *cond, then_body, elifs, else_body };
            let mut any = false;
            for arm in super::if_bodies(&parts) { any |= walk_none(arena, arm, visit)?; }
            any
        }
        (Stmt::Match { arms, .. }, _) | (_, Some((_, Expr::MatchExpr { arms, .. }))) => {
            let mut any = false;
            for arm in arms { any |= walk_none(arena, &arm.body, visit)?; }
            any
        }
        _ => return None,
    };
    if found && let Some((id, _)) = expr { visit(id); }
    Some(found)
}

fn absent_tail(arena: &Arena, body: &[StmtId]) -> bool {
    walk_none(arena, body, &mut |_| {}) == Some(true)
}

// A trust block passes its result hint to the last statement.
fn fixed_none(arena: &Arena, body: &[StmtId]) -> bool {
    let Some(&last) = body.last() else { return false };
    match arena.get_stmt(last).0 {
        Stmt::Trust { body, .. } => fixed_none(arena, body),
        Stmt::Expr(id) => match arena.get_expr(*id).0 {
            Expr::None => true,
            Expr::Trust { body, .. } => fixed_none(arena, body),
            _ => false,
        },
        _ => false,
    }
}

pub(super) fn can_infer(ctx: &FnCtx, exp: Option<TyId>, required: bool) -> bool {
    // A discarded expression still joins its nested arm values.
    let peer = ctx.tail_mode & super::super::expr::MODE_PEER != 0;
    required && (exp.is_none() || peer) || ctx.discard_tail && peer
}

pub(super) fn check_arm(
    check: &mut Checker<'_>, arena: &Arena, ctx: &mut FnCtx, body: &[StmtId], hint: Option<TyId>, infer: bool,
) -> TyId {
    if let Some(ty) = hint {
        // A fixed payload hint can still feed '?' or an optional fallback.
        if !infer && ![check.types.void, check.types.error].contains(&ty) && !check.types.is_opt(ty)
            && fixed_none(arena, body)
        {
            let opt = check.types.opt(ty);
            let result = check.check_block(arena, ctx, body, Some(opt));
            return if check.stmts_diverge(arena, body) { check.types.void } else { result };
        }
        if infer && check.types.is_iface(ty) && absent_tail(arena, body) {
            return check.check_block(arena, ctx, body, None);
        }
    }
    check.check_block(arena, ctx, body, hint)
}

impl Checker<'_> {
    pub(in crate::check) fn inferred_optional_tail(
        &self, arena: &Arena, id: ExprId, mode: u8, hint: TyId, ty: TyId,
    ) -> bool {
        if !self.types.is_opt(ty) || !self.types.can_widen(hint, ty) { return false; }
        if mode & super::super::expr::MODE_PEER != 0
            && matches!(arena.get_expr(id).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. })
        {
            return true;
        }
        // Let the outer branch join before trying to box the interface payload.
        self.types.unwrap_opt(ty) == Some(hint) && self.none_expr(arena, id, false).is_some()
    }
}

impl Join {
    pub(super) fn new(check: &Checker<'_>, arena: &Arena, ty: TyId, body: &[StmtId], infer: bool) -> Self {
        let bare = infer && (ty == check.types.error || check.types.is_opt(ty)) && absent_tail(arena, body);
        let div = ty == check.types.void && check.stmts_diverge(arena, body);
        let none = if !infer { NoneArms::Disabled }
            else if bare { NoneArms::Defaulted { payload: None, live: live_tail(check, arena, body) } }
            else { NoneArms::Track };
        let void_tail = if ty == check.types.void && !div { body.last().copied() } else { None };
        Self { ty, div, flags: check.block_arr_flags(arena, body), none, void_tail }
    }

    pub(super) fn seed(&self, seed: Option<TyId>) -> Option<TyId> {
        if self.none == NoneArms::Lift { Some(self.ty) } else { seed }
    }

    pub(super) fn check_block(
        &self, check: &mut Checker<'_>, arena: &Arena, ctx: &mut FnCtx, body: &[StmtId], hint: Option<TyId>,
    ) -> TyId {
        check_arm(check, arena, ctx, body, hint, self.none != NoneArms::Disabled)
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn include(
        mut self, check: &mut Checker<'_>, arena: &Arena, ctx: &FnCtx, ty: TyId, body: &[StmtId],
        (required, strict): (bool, bool), span: Span,
    ) -> Self {
        if self.none != NoneArms::Disabled {
            let (void, error) = (check.types.void, check.types.error);
            if (ty == error || check.types.is_opt(ty)) && absent_tail(arena, body) {
                if self.none == NoneArms::Lift { return self; }
                let live = live_tail(check, arena, body);
                if self.none == NoneArms::Track { self.none = NoneArms::Seen; }
                if self.ty == error || self.ty == void && self.div {
                    self.none = NoneArms::Defaulted { payload: None, live };
                } else if self.ty != void {
                    if !compatible(check, self.ty, ty) {
                        if live { self.none = NoneArms::Lift; }
                        return self;
                    }
                    if !check.types.is_opt(self.ty) {
                        self.none = NoneArms::Defaulted { payload: Some(self.ty), live };
                    } else if let NoneArms::Defaulted { payload, live: prior } = self.none {
                        self.none = NoneArms::Defaulted { payload, live: prior || live };
                    }
                }
            } else if let NoneArms::Defaulted { payload, live } = self.none {
                if ty == void && !check.stmts_diverge(arena, body) {
                    self.none = NoneArms::Seen;
                } else if ty != void && ty != error {
                    if !compatible(check, self.ty, ty) {
                        self.none = if live { NoneArms::Lift } else { NoneArms::Seen };
                        self.ty = payload.unwrap_or(error);
                    } else if check.types.is_opt(ty) {
                        self.none = NoneArms::Seen;
                    } else {
                        let payload = Some(payload.map_or(ty, |p| check.unify_ty(p, ty)));
                        self.none = NoneArms::Defaulted { payload, live };
                    }
                }
            }
        }
        let void = check.types.void;
        let prior_void = self.ty == void && !self.div;
        let tail = if ty == void { body.last().copied() } else { None };
        let span = if ctx.report && required {
            let site = if ty == void { tail } else if prior_void { self.void_tail } else { None };
            site.map_or(span, |s| arena.get_stmt(s).1)
        } else { span };
        (self.ty, self.flags, self.div) =
            check.unify_arm(arena, ctx, (self.ty, self.flags, self.div), ty, body, required, strict, span);
        if !prior_void && self.ty == void && !self.div { self.void_tail = tail; }
        self
    }

    pub(super) fn finish<'a>(
        self, check: &mut Checker<'_>, arena: &Arena, ctx: &FnCtx, at: ExprId,
        bodies: impl Iterator<Item = &'a [StmtId]>,
    ) -> TyId {
        if matches!(self.none, NoneArms::Disabled | NoneArms::Track)
            || [check.types.void, check.types.error].contains(&self.ty)
        {
            return self.ty;
        }
        let ty = if check.types.is_opt(self.ty) { self.ty }
            else if self.none == NoneArms::Lift { check.checked_opt(self.ty, arena.get_expr(at).1, ctx.report) }
            else { return self.ty };
        if ty == check.types.error { return ty; }
        // A nested none means the outer option is absent.
        for body in bodies.filter(|body| absent_tail(arena, body)) {
            walk_none(arena, body, &mut |id| check.expr_ty[id.0 as usize] = ty);
        }
        ty
    }
}

fn compatible(check: &Checker<'_>, a: TyId, b: TyId) -> bool {
    check.types.can_widen(a, b) || check.types.can_widen(b, a)
}

fn live_tail(check: &Checker<'_>, arena: &Arena, body: &[StmtId]) -> bool {
    body.len() <= 1 || !check.stmts_diverge(arena, &body[..body.len() - 1])
}

impl Checker<'_> {
    // Only a conversion to a required value rules out a bare none.
    pub(in crate::check) fn report_none_arm(
        &mut self, arena: &Arena, body: &[StmtId], expr: Option<ExprId>, from: TyId, to: TyId,
    ) -> bool {
        if self.types.unwrap_opt(from) != Some(to) || self.types.is_opt(to) { return false; }
        let found = match expr {
            Some(id) => self.none_expr(arena, id, false),
            None => self.none_tail(arena, body, false),
        };
        let Some(id) = found else { return false };
        let want = self.diagnostic_type(to);
        self.diags.error("E116", arena.get_expr(id).1, format!("type mismatch: expected '{want}', got 'none'"));
        true
    }

    fn none_tail(&self, arena: &Arena, body: &[StmtId], arm: bool) -> Option<ExprId> {
        if !live_tail(self, arena, body) { return None; }
        match arena.get_stmt(*body.last()?).0 {
            Stmt::Expr(id) => self.none_expr(arena, *id, arm),
            Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                let parts = super::IfParts { cond_bind, cond: *cond, then_body, elifs, else_body };
                super::if_bodies(&parts).find_map(|arm| self.none_tail(arena, arm, true))
            }
            Stmt::Match { arms, .. } => arms.iter().find_map(|arm| self.none_tail(arena, &arm.body, true)),
            Stmt::Trust { body, .. } => self.none_tail(arena, body, arm),
            _ => None,
        }
    }

    fn none_expr(&self, arena: &Arena, id: ExprId, arm: bool) -> Option<ExprId> {
        match &arena.exprs.get(id.0 as usize)?.0 {
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } => {
                let parts = super::IfParts { cond_bind, cond: *cond, then_body, elifs, else_body };
                super::if_bodies(&parts).find_map(|arm| self.none_tail(arena, arm, true))
            }
            Expr::MatchExpr { arms, .. } => arms.iter().find_map(|arm| self.none_tail(arena, &arm.body, true)),
            Expr::Trust { body, .. } => self.none_tail(arena, body, arm),
            Expr::None if arm => Some(id),
            _ => None,
        }
    }
}
