//! Identify owners that need scoped storage during byte comparisons.
use super::*;
use crate::check::drop_fresh::FreshOwnerFacts;

pub(in crate::check) trait ComparisonFacts: FreshOwnerFacts {
    fn receiver_closes_or_stores_global(&self, fid: FnId) -> bool;

    fn formatter_readonly(&self, fid: FnId, sid: StructId) -> bool;
}

impl ComparisonFacts for SafetySummaries {
    fn receiver_closes_or_stores_global(&self, fid: FnId) -> bool {
        self.closes_slot(fid, 0) || self.stores_to_global(fid, 0)
    }

    fn formatter_readonly(&self, fid: FnId, sid: StructId) -> bool {
        let i = fid.0 as usize;
        !self.has_ar[sid.0 as usize] && Checker::slot_readonly(self, fid, 0)
            && (self.fn_arena_mut[i] | self.fn_backing_mut[i]) & 1 == 0
    }
}

pub(in crate::check) struct ComparisonTemp {
    pub owner: ExprId,
    pub saved_left: Option<ExprId>,
}

impl Checker<'_> {
    pub(in crate::check) fn argument_view_receiver(&self, arena: &Arena, arg: ExprId, facts: &impl ComparisonFacts) -> Option<(ExprId, bool)> {
        if self.expr_ty[arg.0 as usize] != self.types.str_
            || !matches!(arena.get_expr(arg).0, Expr::Call { args, .. } if args.is_empty()) { return None; }
        let &ExprRes::MethodCall { func, recv } = self.expr_res.get(&arg)? else { return None };
        if self.fns[func.0 as usize].fallible || !facts.is_owning_expr(&self.types, &self.expr_ty, recv)
            || facts.receiver_closes_or_stores_global(func) { return None; }
        let fresh = self.fresh_base(arena, recv, self.scalar_storage(recv), facts)
            || self.fresh_buf_method(facts, recv);
        Some((recv, fresh))
    }

    pub(in crate::check) fn fresh_owner_view(&self, arena: &Arena, (source, owner): (ExprId, ExprId), pt: TyId,
                                           writable: bool, facts: &impl ComparisonFacts) -> bool {
        if !(writable || self.owner_view(source, pt)) || !facts.is_owning_expr(&self.types, &self.expr_ty, owner) { return false; }
        let ty = self.expr_ty[owner.0 as usize];
        self.fresh_base(arena, owner, self.vec_buf_elem(ty).is_some(), facts) || self.fresh_buf_method(facts, owner)
    }

    pub(in crate::check) fn comparison_temp(&self, arena: &Arena, cmp: ExprId, right: bool, facts: &impl ComparisonFacts) -> Option<ComparisonTemp> {
        let Expr::Binary { op: BinOp::Eq | BinOp::Ne, lhs, rhs } = *arena.get_expr(cmp).0 else { return None };
        if self.expr_res.contains_key(&cmp) { return None; }
        let arg = if right { rhs } else { lhs };
        let owner = self.argument_view_receiver(arena, arg, facts).and_then(|(recv, fresh)| {
            if fresh { return Some(recv); }
            let root = self.indexed_array_root(arena, recv)?;
            (facts.is_owning_expr(&self.types, &self.expr_ty, root) && self.fresh_base(arena, root, false, facts)).then_some(root)
        }).or_else(|| {
            let (lt, rt) = (self.expr_ty[lhs.0 as usize], self.expr_ty[rhs.0 as usize]);
            if lt == NO_TY || rt == NO_TY { return None; }
            let payload = |t| self.types.unwrap_opt(t).unwrap_or(t);
            if !self.is_str_cmp(payload(lt), payload(rt)) { return None; }
            let parts = self.view_parts(arena, arg);
            self.fresh_owner_view(arena, parts, self.types.str_, false, facts).then_some(parts.1)
        })?;
        Some(ComparisonTemp { owner, saved_left: right.then_some(lhs) })
    }
}
