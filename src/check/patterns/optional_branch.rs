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

fn bare_none(arena: &Arena, body: &[StmtId]) -> Option<ExprId> {
    let Stmt::Expr(id) = arena.get_stmt(*body.last()?).0 else { return None };
    matches!(arena.get_expr(*id).0, Expr::None).then_some(*id)
}

pub(super) fn can_infer(ctx: &FnCtx, exp: Option<TyId>) -> bool {
    exp.is_none() || ctx.tail_mode & super::super::expr::MODE_PEER != 0
}

pub(super) fn tail_hint(
    check: &Checker<'_>, arena: &Arena, body: &[StmtId], hint: Option<TyId>, infer: bool,
) -> Option<TyId> {
    // A nonoptional hint does not type none, but an interface hint would try to box it.
    hint.filter(|&ty| !infer || !check.types.is_iface(ty) || bare_none(arena, body).is_none())
}

impl Checker<'_> {
    pub(in crate::check) fn inferred_optional_tail(
        &self, arena: &Arena, id: ExprId, mode: u8, hint: TyId, ty: TyId,
    ) -> bool {
        mode & super::super::expr::MODE_PEER != 0 && self.types.is_opt(ty) && self.types.can_widen(hint, ty)
            && matches!(arena.get_expr(id).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. })
    }
}

impl Join {
    pub(super) fn new(check: &Checker<'_>, arena: &Arena, ty: TyId, body: &[StmtId], infer: bool) -> Self {
        let bare = infer && bare_none(arena, body).is_some();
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

    pub(super) fn hint(&self, check: &Checker<'_>, arena: &Arena, body: &[StmtId], hint: Option<TyId>) -> Option<TyId> {
        tail_hint(check, arena, body, hint, self.none != NoneArms::Disabled)
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn include(
        mut self, check: &mut Checker<'_>, arena: &Arena, ctx: &FnCtx, ty: TyId, body: &[StmtId],
        (required, strict): (bool, bool), span: Span,
    ) -> Self {
        if self.none != NoneArms::Disabled {
            let (void, error) = (check.types.void, check.types.error);
            if bare_none(arena, body).is_some() {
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
        self, check: &mut Checker<'_>, arena: &Arena, bodies: impl Iterator<Item = &'a [StmtId]>,
    ) -> TyId {
        if matches!(self.none, NoneArms::Disabled | NoneArms::Track)
            || [check.types.void, check.types.error].contains(&self.ty)
        {
            return self.ty;
        }
        let ty = if check.types.is_opt(self.ty) { self.ty }
            else if self.none == NoneArms::Lift { check.types.opt(self.ty) }
            else { return self.ty };
        // A widened nested option still interprets a bare none as absent at the outer level.
        for id in bodies.filter_map(|body| bare_none(arena, body)) {
            check.expr_ty[id.0 as usize] = ty;
        }
        ty
    }
}

fn compatible(check: &Checker<'_>, a: TyId, b: TyId) -> bool {
    check.types.can_widen(a, b) || check.types.can_widen(b, a)
}

fn live_tail(check: &Checker<'_>, arena: &Arena, body: &[StmtId]) -> bool {
    body.len() <= 1 || !check.stmts_diverge(arena, body)
}
