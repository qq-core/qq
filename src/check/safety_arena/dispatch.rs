use super::*;

impl Checker<'_> {
    pub(in crate::check) fn struct_impls_iface(&self, sid: StructId, iid: IfaceId) -> Option<Vec<FnId>> {
        let methods = &self.types.ifaces[iid.0 as usize].methods;
        let mut fns = Vec::with_capacity(methods.len());
        for m in methods {
            let &fid = self.method_map[sid.0 as usize].get(&m.name)?;
            let sig = &self.fns[fid.0 as usize];
            if sig.fallible
                || !sig.errs.is_empty()
                || sig.params.len() != m.params.len()
                || sig.ret != m.ret
                || sig.params.iter().zip(&m.params).any(|((_, pt, _), (_, mt))| pt != mt)
                || !Effects(sig.effective_effects().0 & Effects::ENFORCED.0).diff(m.effects).is_empty()
            {
                return None;
            }
            fns.push(fid);
        }
        Some(fns)
    }

    /// Closed-world union of closes and stores across all concrete implementations.
    pub(in crate::check) fn compute_iface_summaries(
        &self,
        cl: &[u64],
        sg: &[u64],
        stores: &[Box<[u64]>],
    ) -> FxMap<(IfaceId, usize), IfaceSummary> {
        let mut out = FxMap::<_, IfaceSummary>::default();
        let mut count = FxMap::<IfaceId, usize>::default();
        let mut add = |iid: IfaceId, fns: &[FnId]| {
            *count.entry(iid).or_default() += 1;
            for (mi, &fid) in fns.iter().enumerate() {
                let e = out.entry((iid, mi)).or_default();
                e.closes |= cl[fid.0 as usize];
                e.global |= sg[fid.0 as usize];
                merge_stores(&mut e.stores, &stores[fid.0 as usize], 0);
            }
        };
        for (iid, _, fns) in &self.vtables {
            add(*iid, fns);
        }
        for i in 0..self.types.ifaces.len() {
            let iid = IfaceId(i as u32);
            for s in 0..self.types.structs.len() {
                let sid = StructId(s as u32);
                if self.vtable_map.contains_key(&(iid, sid)) {
                    continue;
                }
                if let Some(fns) = self.struct_impls_iface(sid, iid) {
                    add(iid, &fns);
                }
            }
        }
        drop(add);
        for (i, ii) in self.types.ifaces.iter().enumerate() {
            let iid = IfaceId(i as u32);
            if count.get(&iid).copied().unwrap_or(0) == 0 {
                for (mi, m) in ii.methods.iter().enumerate() {
                    let gm = if m.effects.0 & (Effects::MEM.0 | Effects::STATE.0) != 0 { u64::MAX } else { 0 };
                    out.insert(
                        (iid, mi),
                        IfaceSummary {
                            closes: u64::MAX,
                            global: gm,
                            stores: vec![u64::MAX; (m.params.len() + 1).min(64)],
                        },
                    );
                }
            }
        }
        out
    }

    /// Combine global stores of all address-taken functions and closures with this signature.
    pub(in crate::check) fn compute_fnptr_glob(
        &self,
        sg: &[u64],
        mut matched: impl FnMut(TyId, FnId, usize),
    ) -> FxMap<TyId, u64> {
        let (mut taken, mut closures) = (Vec::<FnId>::new(), Vec::<FnId>::new());
        for r in self.expr_res.values() {
            match *r {
                ExprRes::FnVal(f) => taken.push(f),
                ExprRes::Closure { thunk, .. } => closures.push(thunk),
                _ => {}
            }
        }
        taken.sort_by_key(|f| f.0);
        taken.dedup();
        closures.sort_by_key(|f| f.0);
        closures.dedup();
        let mut out = FxMap::default();
        for (ti, t) in self.types.tys.iter().enumerate() {
            let (Ty::FnPtr { params, ret, .. } | Ty::Closure { params, ret, .. }) = t else { continue };
            let ty = TyId(ti as u32);
            let mut mask = None;
            for (shift, fns) in [(0, &taken), (1, &closures)] {
                if shift == 1 && !matches!(t, Ty::Closure { .. }) {
                    continue;
                }
                for &fid in fns {
                    let s = &self.fns[fid.0 as usize];
                    if !s.fits_callback_errors(t)
                        || s.recv.is_some()
                        || s.ret != *ret
                        || s.params.len() != params.len() + shift
                    {
                        continue;
                    }
                    if !s.params[shift..].iter().zip(params).all(|((_, pt, _), p)| match t {
                        Ty::FnPtr { .. } => self.types.fn_param_accepts(*pt, *p),
                        _ => pt == p,
                    }) {
                        continue;
                    }
                    let m = sg[fid.0 as usize];
                    *mask.get_or_insert(0) |= if m == u64::MAX { m } else { m >> shift };
                    matched(ty, fid, shift);
                }
            }
            // A private marker with no known pack site still accepts caller-supplied values.
            out.insert(ty, mask.unwrap_or(u64::MAX));
        }
        out
    }

    pub(in crate::check) fn writes_receiver(&self, sum: &SafetySummaries, func: FnId) -> bool {
        let safe_swap = self
            .cell_method_elem(func, "Cell", "swap")
            .is_some_and(|et| !contains_mut_ptr(&self.types, et, &mut Vec::new()));
        sum.mutates_slot(func, 0)
            || sum.closes_slot(func, 0)
            || sum.stores_to_global(func, 0)
            || (!safe_swap && sum.fn_stores_arg[func.0 as usize].iter().skip(1).any(|row| row & 1 != 0))
    }

    // Resolve this rare const dispatch over the same implementations as compute_iface_summaries.
    pub(in crate::check) fn iface_receiver(
        &self,
        sum: &SafetySummaries,
        iface: IfaceId,
        method: usize,
        returns: bool,
    ) -> bool {
        let mut known = false;
        let mut affects = |f: FnId| {
            known = true;
            let i = f.0 as usize;
            if returns { (sum.fn_ret_borrows[i] | sum.fn_ret_arena[i]) & 1 != 0 } else { self.writes_receiver(sum, f) }
        };
        for (iid, _, fns) in &self.vtables {
            if *iid == iface && affects(fns[method]) {
                return true;
            }
        }
        for i in 0..self.types.structs.len() {
            if let Some(fns) = self.struct_impls_iface(StructId(i as u32), iface)
                && affects(fns[method])
            {
                return true;
            }
        }
        !known
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn safety_iface_call(
        &mut self,
        arena: &Arena,
        id: ExprId,
        recv: ExprId,
        iface: IfaceId,
        method: usize,
        args: &[CallArg],
        ord: Option<&[usize]>,
        arg_escs: &[bool],
        arg_owns: &[OwnerPair],
        any_esc: bool,
        recv_esc: bool,
        key: u32,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) -> bool {
        let (cm, gm, stores) = sum
            .iface_summary
            .get(&(iface, method))
            .map_or((u64::MAX, u64::MAX, &[u64::MAX; 64][..]), |e| (e.closes, e.global, e.stores.as_slice()));
        let r_esc = self.local_root_vid(arena, recv, sc).is_some_and(|v| st.alias.contains(&v));
        if (recv_esc || r_esc) && gm & 1 != 0 {
            self.emit_e122(
                sc,
                span,
                "interface method may store a reference to the local receiver in a global \
                    (use a global receiver or copy the data)"
                    .into(),
            );
        }
        if cm & 1 != 0 {
            self.close_target(arena, id, recv, span, sum, sc, st, "close");
        } else {
            self.invalidate_target(arena, sum, sc, st, recv, key, span);
            self.invalidate_target_arena(arena, sum, sc, st, recv, span);
        }
        let first = self.diags.items.len();
        if any_esc { self.taint_escape_target(arena, recv, span, sum, sc, st); }
        let receiver = first..self.diags.items.len();
        for (ai, a) in args.iter().enumerate() {
            let pi = ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let av = if let Expr::AddrOf(p) = arena.get_expr(a.value).0 { *p } else { a.value };
            let at = self.expr_ty[a.value.0 as usize];
            if at != NO_TY
                && !sum.is_owning_ty(&self.types, at)
                && (pi >= 63 || cm & (1u64 << (pi + 1)) != 0)
                && contains_mut_ptr(&self.types, at, &mut Vec::new())
            {
                self.close_target(arena, id, a.value, span, sum, sc, st, "close");
            } else if at != NO_TY && contains_mut_ptr(&self.types, at, &mut Vec::new()) {
                self.invalidate_target(arena, sum, sc, st, av, key, span);
                self.invalidate_target_arena(arena, sum, sc, st, av, span);
            }
            let global = arg_escs[ai] && (pi >= 63 || gm & (1u64 << (pi + 1)) != 0);
            let temp_global = self.check_indirect_temp_owner_view(
                arena,
                id,
                a.value,
                pi,
                64,
                gm,
                stores,
                sum,
                sc,
                (pi < 63 && global).then_some(span),
            );
            if (any_esc || (recv_esc || r_esc) && (pi >= 63 || stores.get(pi + 1).is_some_and(|r| r & 1 != 0)))
                && at != NO_TY
                && self.can_receive_escape(at)
            {
                self.taint_escape_arg(arena, a.value, span, sum, sc, st);
            }
            if global && !temp_global {
                // An unknown name can fall back to its position. Only the first binding owns the slot.
                let params = &self.types.ifaces[iface.0 as usize].methods[method].params;
                let reports = if pi < 63 && params.get(pi).is_some_and(|(n, _)| {
                    args.iter().enumerate().position(|(i, a)| a.name.as_ref().map_or(i == pi, |s| s == n)) == Some(ai)
                }) { receiver.clone() } else { 0..0 };
                self.global_escape(sc, span, arena.get_expr(a.value).1, ai, "interface method", reports);
            }
        }
        self.invalidate_globals(sc, st, sum.globals.iface_mut_mask(iface, method), None, key, span);
        self.indirect_stores(arena, id, Some(recv), args, ord, arg_owns, stores, sum, sc, st);
        self.apply_iface_self_stores(arena, iface, method, recv, args, ord, span, sum, sc, st);
        self.apply_iface_intra(arena, id, iface, method, recv, args, ord, span, sum, sc, st);
        (any_esc || recv_esc || r_esc) && !self.is_send_expr_ty(id)
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn safety_fnptr_call(
        &mut self,
        arena: &Arena,
        id: ExprId,
        callee: ExprId,
        ct: TyId,
        args: &[CallArg],
        arg_escs: &[bool],
        arg_owns: &[OwnerPair],
        any_esc: bool,
        recv_esc: bool,
        key: u32,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) -> bool {
        let is_clos = matches!(self.types.get(ct), Ty::Closure { .. });
        if is_clos {
            self.invalidate_closure_call(arena, callee, sum, sc, st, key, span);
        }
        let (gm, stores) = (
            sum.fnptr_glob.get(&ct).copied().unwrap_or(u64::MAX),
            sum.fnptr_stores.get(&ct).map_or(&[u64::MAX; 64][..], Vec::as_slice),
        );
        let env_row = if is_clos { stores.first().copied().unwrap_or(0) } else { 0 };
        for (ai, a) in args.iter().enumerate() {
            let at = self.expr_ty[a.value.0 as usize];
            let esc_arg =
                arg_escs[ai] && (self.is_escape_expr_ty(a.value) || self.named_array_arg(a.value, callee, None, ai));
            let global = esc_arg && (ai >= 63 || gm & (1u64 << (ai + 1)) != 0);
            let temp_global = self.check_indirect_temp_owner_view(
                arena,
                id,
                a.value,
                ai,
                if is_clos { 63 } else { 64 },
                gm,
                stores,
                sum,
                sc,
                (ai < 63 && global).then_some(span),
            );
            if at != NO_TY
                && !sum.is_owning_ty(&self.types, at)
                && ty_has_mut_owning_ptr(&self.types, sum, at, &mut Vec::new())
            {
                // Passing &owner to a const parameter neither closes nor mutates it.
                if self.call_arg_is_mut(callee, None, ai) {
                    self.close_target(arena, id, a.value, span, sum, sc, st, "close");
                }
            } else if at != NO_TY && contains_mut_ptr(&self.types, at, &mut Vec::new()) {
                let av = if let Expr::AddrOf(p) = arena.get_expr(a.value).0 { *p } else { a.value };
                self.invalidate_target(arena, sum, sc, st, av, key, span);
                self.invalidate_target_arena(arena, sum, sc, st, av, span);
            }
            if (any_esc || (is_clos && recv_esc && (ai >= 63 || stores.get(ai + 1).is_some_and(|r| r & 1 != 0))))
                && at != NO_TY
                && self.can_receive_escape(at)
            {
                self.taint_escape_arg(arena, a.value, span, sum, sc, st);
            }
            if global && !temp_global {
                self.global_escape(sc, span, arena.get_expr(a.value).1, ai, "function pointer call", 0..0);
            }
            if is_clos && (ai >= 63 || env_row & (1u64 << (ai + 1)) != 0) {
                if esc_arg {
                    self.taint_escape_arg(arena, callee, span, sum, sc, st);
                }
                self.check_temporary_view(arena, a.value, sum, sc);
                if let Some(own) = arg_owns.get(ai) {
                    self.retain_wrapper(arena, callee, own, sum, sc, st);
                }
            }
        }
        self.invalidate_globals(sc, st, sum.globals.fnptr_mut_mask(self, callee, ct), None, key, span);
        self.indirect_stores(arena, id, None, args, None, arg_owns, stores, sum, sc, st);
        self.apply_fnptr_self_stores(arena, ct, args, span, sum, sc, st);
        self.apply_fnptr_intra(arena, id, args, span, sc, st);
        (any_esc || recv_esc) && self.is_escape_expr_ty(id) && !self.is_send_expr_ty(id)
    }
}
