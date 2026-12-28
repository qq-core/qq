use super::*;

impl Checker<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn invalidate_mut_ptr_args(
        &mut self,
        arena: &Arena,
        id: ExprId,
        func: FnId,
        args: &[CallArg],
        ord: Option<&[usize]>,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
        key: u32,
    ) {
        for (ai, a) in args.iter().enumerate() {
            let pi = ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let Some(&(_, pt, _)) = self.fns[func.0 as usize].params.get(pi) else {
                continue;
            };
            let (is_ptr, ms) = (
                matches!(
                    self.types.get(pt),
                    Ty::Ptr {
                        is_const: false,
                        ..
                    }
                ),
                sum.mutates_slot(func, pi + 1),
            );
            if is_ptr
                && !ms
                && sum.fn_ret_borrows[func.0 as usize] & (1 << (pi + 1)) != 0
                && !sum.closes_slot(func, pi + 1)
                && !sum.arena_mutates_slot(func, pi + 1)
                && sc.index_roots.is_empty()
                && sc.iter_owners.is_empty()
                && sc.match_owners.is_empty()
                && self.packs_record(arena, sum, func, &mut 64)
            {
                continue;
            }
            if !is_ptr && !(ms && contains_mut_ptr(&self.types, pt, &mut Vec::new())) {
                continue;
            }
            let pl = if let Expr::AddrOf(p) = arena.get_expr(a.value).0 {
                *p
            } else {
                a.value
            };
            if ms && !sum.closes_slot(func, pi + 1) {
                self.arm_call(arena, pl, id, sc, st);
            }
            if !is_ptr {
                self.mutate_wrapper(arena, pl, func, pi, key, span, sum, sc, st);
            }
            let views = (is_ptr
                && (self.writes_view_record(sum, st, a.value)
                    || self.writes_view_storage(sum, st, a.value)))
                || self.shared_view_slice(sum, pt);
            self.invalidate_via(arena, sum, sc, st, (pl, Some(pt), views), key, span);
            if ms
                && !st.retained.is_empty()
                && (pi >= 63 || sum.fn_backing_mut[func.0 as usize] & (1 << (pi + 1)) != 0)
            {
                self.invalidate_incoming(pl, key, span, sc, st, sum);
            }
            if sum.arena_mutates_slot(func, pi + 1)
                || (ms && self.in_ar_place(arena, &sum.is_ar, pl))
            {
                self.invalidate_target_arena(arena, sum, sc, st, pl, span);
            } else if ms && (pi >= 63 || sum.fn_backing_mut[func.0 as usize] & (1 << (pi + 1)) != 0)
            {
                self.invalidate_storage(arena, sum, sc, st, pl, span);
            }
        }
    }
}
