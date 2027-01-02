use super::{Arena, Checker, Expr, ExprId, FnCtx, FnSig, Pattern, Rank, Stmt, StmtId, Ty, TyId, any_binding};

const FIT_SEED: u8 = 1;
const FIT_INT: u8 = 2;
const FIT_UINT: u8 = 4;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Peer {
    Array,
    RankedArm,
    Arm,
}

fn single_expr(arena: &Arena, body: &[StmtId]) -> Option<ExprId> {
    let [sid] = body else { return None };
    let Stmt::Expr(e) = arena.get_stmt(*sid).0 else { return None };
    Some(*e)
}

// A callback may use the outer lookup unless this arm binds its name or module.
#[derive(Clone, Copy)]
pub(super) enum Scope<'a> {
    Root,
    If(&'a Self, &'a str),
    Match(&'a Self, &'a Pattern),
}

impl<'a> Scope<'a> {
    pub(super) fn if_arm(&'a self, bind: Option<&'a str>) -> Self {
        bind.map_or(*self, |name| Self::If(self, name))
    }

    fn binds(&self, name: Option<&str>) -> bool {
        match self {
            Self::Root => false,
            Self::If(parent, bind) => name.is_none_or(|key| *bind == key) || parent.binds(name),
            Self::Match(parent, pat) => {
                any_binding(pat, |n| n != "_" && name.is_none_or(|key| n == key)) || parent.binds(name)
            }
        }
    }
}

fn visit_leaves(
    arena: &Arena, id: ExprId, scope: &Scope<'_>, depth: u8,
    visit: &mut impl FnMut(ExprId, &Scope<'_>) -> Option<()>,
) -> Option<()> {
    if depth > 32 { return None; }
    let mut include = |body: &[StmtId], local: &Scope<'_>| {
        visit_leaves(arena, single_expr(arena, body)?, local, depth + 1, visit)
    };
    match arena.get_expr(id).0 {
        Expr::IfExpr { cond_bind, then_body, elifs, else_body, .. } => {
            include(then_body, &scope.if_arm(cond_bind.as_deref()))?;
            for (bind, _, body) in elifs {
                include(body, &scope.if_arm(bind.as_deref()))?;
            }
            include(else_body, scope)?;
        }
        Expr::MatchExpr { arms, .. } => {
            if arms.is_empty() { return None; }
            for arm in arms {
                include(&arm.body, &Scope::Match(scope, &arm.pat))?;
            }
        }
        _ => return visit(id, scope),
    }
    Some(())
}

impl Checker<'_> {
    fn named_function(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, scope: &Scope<'_>) -> Option<&FnSig> {
        let (mi, name) = match arena.get_expr(id).0 {
            Expr::Ident(name) if !scope.binds(Some(name)) && !self.is_value_ident(ctx, name) => {
                let mi = if self.has_value(ctx.module, name) { ctx.module }
                    else { self.find_imported_mod_ro(ctx.module, name, Self::has_value).ok()?? };
                (mi, name)
            }
            Expr::Field { base, name } => {
                let (mi, prefix) = self.as_mod_prefix(arena, ctx, *base, name)?;
                if scope.binds(Some(prefix)) { return None; }
                (mi, name)
            }
            _ => return None,
        };
        let fid = self.fn_map[mi].get(name)?;
        Some(&self.fns[fid.0 as usize])
    }

    pub(super) fn callback_branch<'a>(
        &self, arena: &Arena, ctx: &FnCtx, bodies: impl Iterator<Item = (Scope<'a>, &'a [StmtId])> + Clone,
    ) -> usize {
        let exprs = bodies.map(|(scope, body)| (scope, single_expr(arena, body)));
        self.callback_seed(arena, ctx, exprs)
    }

    // Check the widest declared callback first so narrower functions get the right adapter.
    pub(super) fn callback_seed<'a>(
        &self, arena: &Arena, ctx: &FnCtx, exprs: impl Iterator<Item = (Scope<'a>, Option<ExprId>)> + Clone,
    ) -> usize {
        // Ordinary lambdas take their signature from a named peer. The lambda checker
        // still validates parameters, captures, the result and the error set.
        let deferred = |id| matches!(arena.get_expr(id).0, Expr::Lambda { move_captures: false, .. });
        let mut seed: Option<&FnSig> = None;
        let mut best = 0;
        for (i, (scope, id)) in exprs.clone().enumerate() {
            let Some(id) = id else { return 0 };
            let found = visit_leaves(arena, id, &scope, 0, &mut |leaf, local| {
                if deferred(leaf) { return Some(()); }
                let f = self.named_function(arena, ctx, leaf, local)?;
                if seed.is_none_or(|s| f.errs.iter().len() > s.errs.iter().len()) {
                    seed = Some(f);
                    best = i;
                }
                Some(())
            });
            if found.is_none() { return 0; }
        }
        if best == 0 { return 0; }
        let Some(seed) = seed else { return 0 };
        for (scope, id) in exprs {
            let Some(id) = id else { return 0 };
            let fits = visit_leaves(arena, id, &scope, 0, &mut |leaf, local| {
                if deferred(leaf) { return Some(()); }
                let f = self.named_function(arena, ctx, leaf, local)?;
                if f.ret != seed.ret || f.params.len() != seed.params.len()
                    || f.params.iter().zip(&seed.params).any(|(a, b)| a.1 != b.1)
                    || !f.errs.fits(&seed.errs) { return None; }
                Some(())
            });
            if fits.is_none() { return 0; }
        }
        best
    }

    // Only exact leaves carry a width through branches. An arithmetic
    // expression can change value when evaluated at a different width.
    fn nested_int_fits(
        &self, arena: &Arena, ctx: &FnCtx, id: ExprId, (bits, signed): (u8, bool),
    ) -> Option<u8> {
        let mut fits = FIT_SEED | FIT_INT | FIT_UINT;
        visit_leaves(arena, id, &Scope::Root, 0, &mut |leaf, local| {
            if local.binds(None) { return None; }
            let n = self.comparison_int(arena, ctx, leaf)?;
            if !n.fits(bits, signed) { fits &= !FIT_SEED; }
            if !n.fits(64, true) { fits &= !FIT_INT; }
            if !n.fits(64, false) { fits &= !FIT_UINT; }
            Some(())
        })?;
        Some(fits)
    }

    pub(super) fn arm_rank(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> Rank {
        let rank = self.rank(arena, ctx, id);
        if rank == Rank::Fixed && matches!(arena.get_expr(id).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. })
            && self.nested_int_fits(arena, ctx, id, (64, false)).is_some()
        {
            return Rank::IntExpr;
        }
        rank
    }

    fn peer_hint(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, seed: TyId, peer: Peer) -> Option<TyId> {
        if self.types.is_float(seed) { return Some(seed); }
        let expr = arena.get_expr(id).0;
        if peer != Peer::Array && matches!(expr, Expr::IfExpr { .. } | Expr::MatchExpr { .. })
            && let Ty::Int { bits, signed } = *self.types.get(seed)
            && let Some(fits) = self.nested_int_fits(arena, ctx, id, (bits, signed))
        {
            if fits & FIT_SEED != 0 { return Some(seed); }
            for (bit, wide) in [(FIT_UINT, self.types.u64_), (FIT_INT, self.types.i64_)] {
                if fits & bit != 0 && self.types.can_widen(seed, wide) { return Some(wide); }
            }
            return Some(seed);
        }
        let compound = matches!(expr, Expr::IfExpr { .. } | Expr::Binary { .. } | Expr::Unary { .. });
        if peer != Peer::Arm || compound && self.types.is_int(seed) {
            let rank = self.rank(arena, ctx, id);
            if rank == Rank::IntExpr { return None; }
            if peer != Peer::Arm && rank > Rank::Negative { return Some(seed); }
        }
        if let Ty::Int { bits, signed } = *self.types.get(seed)
            && let Some(exact) = self.comparison_int(arena, ctx, id) && !exact.fits(bits, signed)
        {
            let signed_wide = exact.neg || signed && exact.fits(64, true);
            let wide = if signed_wide { self.types.i64_ } else { self.types.u64_ };
            if self.types.can_widen(seed, wide) {
                if peer == Peer::Array { return None; }
                // A positive atom must get an int hint to join with a signed peer.
                if exact.fits(64, signed_wide) { return Some(wide); }
            }
        }
        Some(seed)
    }

    pub(in crate::check) fn peer_exp(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, seed: TyId) -> Option<TyId> {
        self.peer_hint(arena, ctx, id, seed, Peer::Array)
    }

    pub(super) fn arm_exp_block(
        &self, arena: &Arena, ctx: &FnCtx, body: &[StmtId], has_bind: bool, seed: TyId, ranked: bool,
    ) -> Option<TyId> {
        if !has_bind && let Some(e) = single_expr(arena, body) {
            let peer = if ranked { Peer::RankedArm } else { Peer::Arm };
            self.peer_hint(arena, ctx, e, seed, peer)
        } else { Some(seed) }
    }
}
