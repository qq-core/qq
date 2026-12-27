use super::{Arena, Checker, ExprId, FnCtx, Rank, Stmt, StmtId, Ty, TyId};

#[derive(Clone, Copy, PartialEq, Eq)]
enum Peer {
    Array,
    RankedArm,
    Arm,
}

impl Checker<'_> {
    fn peer_hint(&self, arena: &Arena, ctx: &FnCtx, id: ExprId, seed: TyId, peer: Peer) -> Option<TyId> {
        if self.types.is_float(seed) { return Some(seed); }
        if peer != Peer::Arm {
            let rank = self.rank(arena, ctx, id);
            if rank == Rank::IntExpr { return None; }
            if rank > Rank::Negative { return Some(seed); }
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
