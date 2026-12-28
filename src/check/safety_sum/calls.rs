use super::*;

impl Checker<'_> {
    pub(super) fn call_flow(
        &self,
        arena: &Arena,
        id: ExprId,
        recv: Option<ExprId>,
        func: FnId,
        args: &[CallArg],
        fl: &mut FlowCtx<'_>,
    ) -> (u64, u64) {
        let has_r = self.fns[func.0 as usize].recv.is_some() || self.fns[func.0 as usize].recv_enum.is_some();
        let fi = func.0 as usize;
        let (fm, fa, fg, fc, fcp, fmp, fam) =
            (fl.rb.return_mask(fi), fl.ra[fi], fl.sg[fi], fl.cl[fi], fl.clp[fi], fl.mp[fi], fl.am[fi]);
        let rm = recv.map_or_else(|| (u64::from(has_r), 0), |r| self.addr_flow(arena, r, fl, (fm | fa) & 1 != 0));
        let (mut slots, mut dst_slots, mut spairs, mut sexprs, mut glob_dst) = (
            [0u64; 64],
            [0u64; 64],
            [(0u64, 0u64); 64],
            [None; 64],
            u64::from(recv.is_some_and(|r| self.is_global_flow(arena, r, fl))),
        );
        let mut rd = recv.map_or(rm.0 | rm.1, |r| self.dst_slot_mask(arena, r, rm.0 | rm.1));
        (slots[0], dst_slots[0], spairs[0], sexprs[0]) = (rm.0 | rm.1, rd, rm, recv);
        let mut record = None;
        if let Some(r) = recv
            && (!fl.sm[fi].is_empty() || !fl.sm_a[fi].is_empty())
            && (fl.record.is_some() || matches!(arena.get_expr(r).0, Expr::StructLit { .. }))
            && let Some((dst, src)) = self.setter_args(arena, r, func, args.len(), fl)
        {
            rd = self.place_mask(arena, dst, fl);
            dst_slots[0] = rd;
            // A named record retains the write, and its pointer can refer to a local.
            if self.is_local_expr(r) {
                record = Some(r);
            }
            sexprs[0] = Some(dst);
            if let Some(s) = src {
                spairs[0] = self.expr_flow(arena, s, fl);
            }
        }
        let (mut out, mut out_a, mut hi_all) = (0u64, 0u64, 0u64);
        if fm & 1 != 0 {
            out |= rm.0;
            out_a |= rm.1;
        }
        if fa & 1 != 0 {
            out_a |= rm.0 | rm.1;
        }
        if fg & 1 != 0 {
            fl.glob |= rm.0 | rm.1;
        }
        if fmp & 1 != 0 && (fc & 1 != 0 || !recv.is_some_and(|r| self.is_interior_target(arena, r, fl))) {
            fl.mut_p |= rd;
            if fl.bm[fi] & 1 != 0 || recv.is_some_and(|r| self.mutates_storage(arena, r)) {
                fl.backing_m |= rd;
            } else if rd & fl.record_vec != 0 && recv.is_some_and(|r| !self.record_vector(self.expr_ty[r.0 as usize])) {
                fl.backing_m |= rd & fl.record_vec;
            }
        }
        if !fl.in_arena_trust
            && (fam & 1 != 0 || (fmp & 1 != 0 && recv.is_some_and(|r| self.in_ar_place(arena, fl.is_ar, r))))
        {
            fl.ar_m |= rm.0 & rd;
        }
        if fc & 1 != 0 {
            if let Some(r) = recv {
                self.close_receiver(arena, id, r, fl, fcp & 1 != 0);
            } else if has_r {
                fl.close |= 1;
                fl.close_p |= fcp & 1;
            }
        }
        for (ai, a) in args.iter().enumerate() {
            let pi = self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let pt = self.fns[fi].params.get(pi).map_or(NO_TY, |p| p.1);
            let am = if self.borrow_view(a.value, pt) {
                self.addr_flow(arena, a.value, fl, true)
            } else {
                self.expr_flow(arena, a.value, fl)
            };
            let au = am.0 | am.1;
            let ad = self.dst_slot_mask(arena, a.value, au);
            let slot = pi.min(62) + 1;
            let bit = 1u64 << slot;
            if pi >= 63 {
                hi_all |= au;
            }
            slots[slot] |= au;
            dst_slots[slot] |= ad;
            spairs[slot] = or_pair(spairs[slot], am);
            sexprs[slot] = Some(a.value);
            if self.is_global_flow(arena, a.value, fl) {
                glob_dst |= bit;
            }
            if fm & bit != 0 {
                out |= am.0;
                out_a |= am.1;
            }
            if fa & bit != 0 {
                out_a |= au;
            }
            if fg & bit != 0 {
                fl.glob |= au;
            }
            if fmp & bit != 0 && (fc & bit != 0 || !self.is_interior_ptr(arena, a.value, fl)) {
                fl.mut_p |= ad;
                if fl.bm[fi] & bit != 0 && self.transfers_storage(arena, a.value) {
                    fl.backing_m |= ad;
                } else if ad & fl.record_vec != 0 && !self.record_vector(self.expr_ty[a.value.0 as usize]) {
                    fl.backing_m |= ad & fl.record_vec;
                }
            }
            if !fl.in_arena_trust && (fam & bit != 0 || (fmp & bit != 0 && self.in_ar_place(arena, fl.is_ar, a.value)))
            {
                fl.ar_m |= am.0 & ad;
            }
            if fc & bit != 0 {
                self.flow_close_arg(arena, id, a.value, fl, fcp & bit != 0);
            }
        }
        fl.rb.forward(fi, &slots);
        for d in 0..fl.sm[fi].len().max(fl.sm_a[fi].len()) {
            let (mut r0, mut ra) = (fl.sm[fi].get(d).copied().unwrap_or(0), fl.sm_a[fi].get(d).copied().unwrap_or(0));
            let (is_gd, mut sv) = (glob_dst & (1u64 << d) != 0, (0u64, 0u64));
            while r0 != 0 {
                let s = r0.trailing_zeros() as usize;
                r0 &= r0 - 1;
                expand_store(&mut fl.store, dst_slots[d], spairs[s].0);
                expand_store(&mut fl.store_a, dst_slots[d], spairs[s].1);
                if is_gd {
                    fl.glob |= slots[s];
                }
                sv = or_pair(sv, spairs[s]);
            }
            while ra != 0 {
                let s = ra.trailing_zeros() as usize;
                ra &= ra - 1;
                expand_store(&mut fl.store_a, dst_slots[d], slots[s]);
                if is_gd {
                    fl.glob |= slots[s];
                }
                sv.1 |= slots[s];
            }
            if sv != (0, 0)
                && let Some(de) = sexprs[d]
            {
                self.propagate_call_store_flow(arena, de, sv, fl);
            }
            if d == 0
                && let Some(r) = record
            {
                self.propagate_call_store_flow(arena, r, sv, fl);
            }
        }
        if hi_all != 0 {
            let any_slot = slots.iter().fold(0u64, |x, &y| x | y) | hi_all;
            expand_store(&mut fl.store, any_slot, any_slot);
            fl.glob |= hi_all;
            fl.mut_p |= hi_all;
            fl.backing_m |= hi_all;
            if !fl.in_arena_trust {
                fl.ar_m |= hi_all;
            }
        }
        (out, out_a)
    }
}
