use super::{Arena, Checker, Expr, ExprId, FnCtx, Rank, Stmt, StmtId, Ty, TyId};

const FIT_SEED: u8 = 1;
const FIT_INT: u8 = 2;
const FIT_UINT: u8 = 4;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Peer {
    Array,
    RankedArm,
    Arm,
}

impl Checker<'_> {
    // Only exact leaves carry a width through a conditional. An arithmetic
    // expression can change value when evaluated at a different width.
    fn nested_int_fits(
        &self, arena: &Arena, ctx: &FnCtx, id: ExprId, (bits, signed): (u8, bool), depth: u8,
    ) -> Option<u8> {
        if depth > 32 { return None; }
        if let Expr::IfExpr { cond_bind, then_body, elifs, else_body, .. } = arena.get_expr(id).0 {
            if cond_bind.is_some() || elifs.iter().any(|(bind, _, _)| bind.is_some()) { return None; }
            let mut fits = FIT_SEED | FIT_INT | FIT_UINT;
            for body in [then_body.as_slice(), else_body.as_slice()].into_iter().chain(elifs.iter().map(|(_, _, b)| b.as_slice())) {
                let [sid] = body else { return None };
                let Stmt::Expr(e) = arena.get_stmt(*sid).0 else { return None };
                fits &= self.nested_int_fits(arena, ctx, *e, (bits, signed), depth + 1)?;
            }
            return Some(fits);
        }
        let n = self.comparison_int(arena, ctx, id)?;
        let mut fits = 0;
        if n.fits(bits, signed) { fits |= FIT_SEED; }
        if n.fits(64, true) { fits |= FIT_INT; }
        if n.fits(64, false) { fits |= FIT_UINT; }
        Some(fits)
    }

    fn peer_hint(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, seed: TyId, peer: Peer) -> Option<TyId> {
        if self.types.is_float(seed) { return Some(seed); }
        let expr = arena.get_expr(id).0;
        let compound = matches!(expr, Expr::IfExpr { .. } | Expr::Binary { .. } | Expr::Unary { .. });
        if peer != Peer::Arm || compound && self.types.is_int(seed) {
            let rank = self.rank(arena, ctx, id);
            if rank == Rank::IntExpr {
                if peer == Peer::Array || !matches!(expr, Expr::IfExpr { .. }) { return None; }
                let Ty::Int { bits, signed } = *self.types.get(seed) else { return None };
                let fits = self.nested_int_fits(arena, ctx, id, (bits, signed), 0)?;
                if fits & FIT_SEED != 0 { return Some(seed); }
                for (bit, wide) in [(FIT_UINT, self.types.u64_), (FIT_INT, self.types.i64_)] {
                    if fits & bit != 0 && self.types.can_widen(seed, wide) { return Some(wide); }
                }
                return Some(seed);
            }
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
        if !has_bind && let [sid] = body && let Stmt::Expr(e) = arena.get_stmt(*sid).0 {
            let peer = if ranked { Peer::RankedArm } else { Peer::Arm };
            self.peer_hint(arena, ctx, *e, seed, peer)
        } else { Some(seed) }
    }
}
