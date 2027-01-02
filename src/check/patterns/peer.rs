use super::{Arena, Checker, Expr, ExprId, FnCtx, FnSig, Rank, Stmt, StmtId, Ty, TyId, pat_binds};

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

impl Checker<'_> {
    fn named_function(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> Option<&FnSig> {
        let (mi, name) = match arena.get_expr(id).0 {
            Expr::Ident(name) if !self.is_value_ident(ctx, name) => {
                let mi = if self.has_value(ctx.module, name) { ctx.module }
                    else { self.find_imported_mod_ro(ctx.module, name, Self::has_value).ok()?? };
                (mi, name)
            }
            Expr::Field { base, name } => (self.as_mod_prefix(arena, ctx, *base, name)?.0, name),
            _ => return None,
        };
        let fid = self.fn_map[mi].get(name)?;
        Some(&self.fns[fid.0 as usize])
    }

    pub(super) fn callback_branch<'a>(
        &self, arena: &Arena, ctx: &FnCtx, bodies: impl Iterator<Item = (bool, &'a [StmtId])> + Clone,
    ) -> usize {
        let exprs = bodies.map(|(bound, body)| if bound { None } else { single_expr(arena, body) });
        self.callback_seed(arena, ctx, exprs)
    }

    // Check the widest declared callback first so narrower functions get the right adapter.
    pub(super) fn callback_seed(
        &self, arena: &Arena, ctx: &FnCtx, exprs: impl Iterator<Item = Option<ExprId>> + Clone,
    ) -> usize {
        let functions = exprs.map(|id| self.named_function(arena, ctx, id?));
        let mut candidates = functions.clone().enumerate();
        let Some((_, Some(mut seed))) = candidates.next() else { return 0 };
        let mut best = 0;
        for (i, f) in candidates {
            let Some(f) = f else { return 0 };
            if f.errs.iter().len() > seed.errs.iter().len() { best = i; seed = f; }
        }
        if best == 0 { return 0; }
        for (i, f) in functions.enumerate() {
            if i == best { continue; }
            let Some(f) = f else { return 0 };
            if f.ret != seed.ret || f.params.len() != seed.params.len()
                || f.params.iter().zip(&seed.params).any(|(a, b)| a.1 != b.1)
                || !f.errs.fits(&seed.errs) { return 0; }
        }
        best
    }

    // Only exact leaves carry a width through branches. An arithmetic
    // expression can change value when evaluated at a different width.
    fn nested_int_fits(
        &self, arena: &Arena, ctx: &FnCtx, id: ExprId, (bits, signed): (u8, bool), depth: u8,
    ) -> Option<u8> {
        if depth > 32 { return None; }
        let mut fits = FIT_SEED | FIT_INT | FIT_UINT;
        let mut include = |body: &[StmtId]| {
            fits &= self.nested_int_fits(arena, ctx, single_expr(arena, body)?, (bits, signed), depth + 1)?;
            Some(())
        };
        match arena.get_expr(id).0 {
            Expr::IfExpr { cond_bind, then_body, elifs, else_body, .. } => {
                if cond_bind.is_some() { return None; }
                include(then_body)?;
                for (bind, _, body) in elifs {
                    if bind.is_some() { return None; }
                    include(body)?;
                }
                include(else_body)?;
            }
            Expr::MatchExpr { arms, .. } => {
                if arms.is_empty() { return None; }
                for arm in arms {
                    if pat_binds(&arm.pat) { return None; }
                    include(&arm.body)?;
                }
            }
            _ => {
                let n = self.comparison_int(arena, ctx, id)?;
                fits = 0;
                if n.fits(bits, signed) { fits |= FIT_SEED; }
                if n.fits(64, true) { fits |= FIT_INT; }
                if n.fits(64, false) { fits |= FIT_UINT; }
            }
        }
        Some(fits)
    }

    pub(super) fn arm_rank(&self, arena: &Arena, ctx: &FnCtx, id: ExprId) -> Rank {
        let rank = self.rank(arena, ctx, id);
        if rank == Rank::Fixed && matches!(arena.get_expr(id).0, Expr::IfExpr { .. } | Expr::MatchExpr { .. })
            && self.nested_int_fits(arena, ctx, id, (64, false), 0).is_some()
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
            && let Some(fits) = self.nested_int_fits(arena, ctx, id, (bits, signed), 0)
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
