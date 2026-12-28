//! Interprocedural flow helpers for local points-to tracking, global/capture aliases, and closures.
use super::super::implicit::Binding;
use super::*;

mod places;

impl FlowCtx<'_> {
    fn add_reference(&mut self, name: &str, target: String) {
        if name != target {
            self.rb.addressed.borrow_mut().insert(target.clone());
            self.pts.entry(name.to_owned()).or_default().insert(target);
        }
    }
}

pub(in super::super) fn merge_store_mats(st_m: &mut [Box<[u64]>], st_ma: &[Box<[u64]>]) {
    for (m, ma) in st_m.iter_mut().zip(st_ma) {
        if ma.is_empty() {
            continue;
        }
        let mut merged = vec![0u64; m.len().max(ma.len())];
        for (i, &v) in m.iter().enumerate() {
            merged[i] |= v;
        }
        for (i, &v) in ma.iter().enumerate() {
            merged[i] |= v;
        }
        *m = merged.into_boxed_slice();
    }
}

impl Checker<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn if_flow(
        &self,
        arena: &Arena,
        bind: Option<&str>,
        cond: ExprId,
        tb: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
        eb: &[StmtId],
        fl: &mut FlowCtx<'_>,
        tail: bool,
    ) -> (u64, u64) {
        let cm = self.expr_flow(arena, cond, fl);
        if let Some(b) = bind {
            self.flow_drop(fl, Binding::Cond(cond), cm.0);
            self.bind_projection(arena, b, cond, cm, fl, None);
        }
        let (mut c0, mut c_acc) = (fl.close, 0u64);
        let mut m = self.stmts_flow(arena, tb, fl, tail);
        c_acc |= fl.close;
        for (ebn, ec, b) in elifs {
            fl.close = c0;
            let ecm = self.expr_flow(arena, *ec, fl);
            c0 = fl.close;
            if let Some(bn) = ebn {
                self.flow_drop(fl, Binding::Cond(*ec), ecm.0);
                self.bind_projection(arena, bn, *ec, ecm, fl, None);
            }
            let bm = self.stmts_flow(arena, b, fl, tail);
            m = (m.0 | bm.0, m.1 | bm.1);
            c_acc |= fl.close;
        }
        fl.close = c0;
        if eb.is_empty() {
            c_acc |= c0;
        } else {
            let bm = self.stmts_flow(arena, eb, fl, tail);
            m = (m.0 | bm.0, m.1 | bm.1);
            c_acc |= fl.close;
        }
        fl.close = c_acc;
        m
    }

    pub(in super::super) fn match_flow(
        &self,
        arena: &Arena,
        scrut: ExprId,
        arms: &[MatchArm],
        fl: &mut FlowCtx<'_>,
        tail: bool,
    ) -> (u64, u64) {
        let sm = self.expr_flow(arena, scrut, fl);
        let st = self.expr_ty[scrut.0 as usize];
        let (c0, mut c_acc, mut acc) = (fl.close, 0u64, (0, 0));
        for (ai, arm) in arms.iter().enumerate() {
            let key = (scrut, ai);
            self.flow_drop(fl, Binding::Scrutinee(key), sm.0);
            fl.close = c0;
            if st != NO_TY
                && let Some((eid, _)) = self.types.enum_id_of(st)
            {
                let en = &self.types.enums[eid.0 as usize];
                if sm.0 != 0 && !self.drops.implicit.by_site.is_empty() {
                    super::super::patterns::ignored(&arm.pat, en, |j, i, _| {
                        self.flow_drop(fl, Binding::Ignored(key, j, i), sm.0);
                    });
                }
                super::super::patterns::bindings(&arm.pat, en, &mut |i, b, ty| {
                    self.flow_drop(fl, Binding::Payload(key, i), sm.0);
                    if super::super::safety_util::is_escape_ty(&self.types, ty, &mut Vec::new()) {
                        self.bind_projection(arena, b, scrut, sm, fl, None);
                        if sm.0 != 0 && matches!(self.types.get(ty), Ty::Ptr { .. }) {
                            *fl.direct.entry(b.into()).or_default() |= sm.0;
                        }
                    }
                });
            }
            let am = self.stmts_flow(arena, &arm.body, fl, tail);
            acc = (acc.0 | am.0, acc.1 | am.1);
            c_acc |= fl.close;
        }
        if st == NO_TY || !match_is_exhaustive(&self.types, st, arms) {
            c_acc |= c0;
        }
        fl.close = c_acc;
        acc
    }

    pub(in super::super) fn loop_flow(&self, fl: &mut FlowCtx<'_>, mut step: impl FnMut(&mut FlowCtx<'_>)) {
        let entry = fl.close;
        for _ in 0..8 {
            let fields = (fl.field_ptrs.len(), fl.interior_ptrs.len(), fl.non_interior_ptrs.len());
            let (env, direct, pts, gl) = (fl.env.clone(), fl.direct.clone(), fl.pts.clone(), fl.glob_locals.clone());
            let caps = (
                fl.cap_env.clone(),
                fl.cap_dir.clone(),
                fl.cap_glob.clone(),
                fl.cap_write_b.clone(),
                fl.cap_write_a.clone(),
                fl.addr_caps,
                fl.cap_mut,
            );
            let values = |f: &FlowCtx<'_>| {
                (
                    f.ret,
                    f.ret_a,
                    f.store,
                    f.store_a,
                    f.mut_slots,
                    f.glob,
                    f.close,
                    f.close_p,
                    f.ret_close,
                    f.mut_p,
                    f.ar_m,
                    f.backing_m,
                )
            };
            let before = values(fl);
            step(fl);
            fl.close |= entry; // A loop may skip the restoring write.
            if before == values(fl)
                && env == fl.env
                && direct == fl.direct
                && pts == fl.pts
                && gl == fl.glob_locals
                && fields == (fl.field_ptrs.len(), fl.interior_ptrs.len(), fl.non_interior_ptrs.len())
                && caps
                    == (
                        fl.cap_env.clone(),
                        fl.cap_dir.clone(),
                        fl.cap_glob.clone(),
                        fl.cap_write_b.clone(),
                        fl.cap_write_a.clone(),
                        fl.addr_caps,
                        fl.cap_mut,
                    )
            {
                return;
            }
        }
        for v in fl.env.values_mut() {
            *v = (fl.all_params, 0);
        }
        fl.ret |= fl.all_params;
        fl.ret_a = 0;
        fl.mut_slots = u64::MAX;
        fl.store_a = [0; 64];
        fl.cap_mut = u64::MAX;
        (fl.store, fl.glob, fl.close, fl.close_p, fl.ret_close, fl.mut_p, fl.ar_m, fl.backing_m) =
            ([u64::MAX; 64], u64::MAX, u64::MAX, u64::MAX, u64::MAX, u64::MAX, u64::MAX, u64::MAX);
    }

    pub(in super::super) fn assign_cap_flow(
        &self,
        arena: &Arena,
        ci: usize,
        value: ExprId,
        ev: (u64, u64),
        fl: &mut FlowCtx<'_>,
    ) {
        fl.cap_mut |= super::closure_flow::cap_bit(ci);
        if ci < fl.cap_env.len() && ev != (0, 0) {
            let e = &mut fl.cap_env[ci];
            *e = (e.0 | ev.0, e.1 | ev.1);
            if ci < fl.cap_write_b.len() {
                fl.cap_write_b[ci] |= ev.0;
                fl.cap_write_a[ci] |= ev.1;
            }
            let dm = self.direct_mask(arena, value, fl);
            if dm != 0 && ci < fl.cap_dir.len() {
                fl.cap_dir[ci] |= dm;
            }
            if ci < fl.cap_glob.len() && fl.cap_glob[ci] {
                fl.glob |= ev.0 | ev.1;
            }
        }
        if ci < fl.cap_glob.len() && self.is_global_flow(arena, value, fl) {
            fl.cap_glob[ci] = true;
        }
        let ck = format!("__cap_{ci}");
        self.track_flow_bind(arena, &ck, value, fl);
    }

    fn update_flow_target(fl: &mut FlowCtx<'_>, t: &str, v: (u64, u64), is_g: bool, refs: &[String]) {
        if fl.in_lambda
            && let Some(s) = t.strip_prefix("__cap_")
            && let Ok(ci) = s.parse::<usize>()
        {
            fl.cap_mut |= super::closure_flow::cap_bit(ci);
            if v != (0, 0) && ci < fl.cap_env.len() {
                let e = &mut fl.cap_env[ci];
                *e = (e.0 | v.0, e.1 | v.1);
                if ci < fl.cap_write_b.len() {
                    fl.cap_write_b[ci] |= v.0;
                    fl.cap_write_a[ci] |= v.1;
                }
                if ci < fl.cap_glob.len() && fl.cap_glob[ci] {
                    fl.glob |= v.0 | v.1;
                }
            }
            if is_g && ci < fl.cap_glob.len() {
                fl.cap_glob[ci] = true;
            }
        } else {
            if v != (0, 0) {
                let e = fl.env.entry(t.to_string()).or_default();
                (e.0, e.1) = (e.0 | v.0, e.1 | v.1);
                fl.field_ptrs.insert(t.to_string());
                if fl.glob_locals.contains(t) {
                    fl.glob |= v.0 | v.1;
                }
            }
            if is_g {
                fl.glob_locals.insert(t.to_string());
            }
        }
        for r in refs {
            fl.add_reference(t, r.clone());
        }
    }

    pub(in super::super) fn propagate_indirect_flow(
        &self,
        arena: &Arena,
        target: ExprId,
        value: ExprId,
        v: (u64, u64),
        fl: &mut FlowCtx<'_>,
    ) {
        let targets = self.flow_store_targets(arena, target, fl);
        let mut refs = Vec::new();
        self.collect_flow_refs(arena, value, fl, &mut refs, 0);
        let is_g = self.is_global_flow(arena, value, fl);
        for t in targets {
            Self::update_flow_target(fl, &t, v, is_g, &refs);
        }
    }

    pub(in super::super) fn propagate_call_store_flow(
        &self,
        arena: &Arena,
        dst_expr: ExprId,
        val: (u64, u64),
        fl: &mut FlowCtx<'_>,
    ) {
        if val == (0, 0) {
            return;
        }
        let mut targets = Vec::new();
        let is_clos = self.is_ty(dst_expr, |t| matches!(t, Ty::Closure { .. }));
        if is_clos || self.is_ty(dst_expr, |t| matches!(t, Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)) {
            self.collect_flow_refs(arena, dst_expr, fl, &mut targets, 0);
        } else {
            self.flow_place_locals(arena, dst_expr, fl, &mut targets);
        }
        for t in targets {
            if is_clos && let Some(&(tb, ta)) = fl.env.get(&t) {
                let mut d = tb | ta;
                while d != 0 {
                    let i = d.trailing_zeros() as usize;
                    d &= d - 1;
                    fl.store[i] |= val.0;
                    fl.store_a[i] |= val.1;
                }
            }
            Self::update_flow_target(fl, &t, val, false, &[]);
        }
    }

    pub(in super::super) fn lambda_flow(
        &self,
        arena: &Arena,
        id: ExprId,
        body: &[StmtId],
        fl: &mut FlowCtx<'_>,
    ) -> (u64, u64) {
        let Some(ExprRes::Closure { thunk, captures }) = self.expr_res.get(&id) else { return (0, 0) };
        fl.rb.observe(thunk.0 as usize);
        let cn = captures.len();
        let (mut cap_env, mut cap_dir, mut cap_glob) =
            (Vec::with_capacity(cn), Vec::with_capacity(cn), Vec::with_capacity(cn));
        let mut cap_out = 0u64;
        for (cn_, oci, is_s) in captures {
            let (ev, dm, gl) = if let Some(ci) = *oci {
                (
                    fl.cap_env.get(ci).copied().unwrap_or((0, 0)),
                    fl.cap_dir.get(ci).copied().unwrap_or(0),
                    fl.cap_glob.get(ci).copied().unwrap_or(false),
                )
            } else if *is_s {
                ((1, 0), 1, false)
            } else {
                (
                    fl.env.get(cn_).copied().unwrap_or((0, 0)),
                    fl.direct.get(cn_).copied().unwrap_or(0),
                    fl.glob_locals.contains(cn_),
                )
            };
            if fl.in_lambda {
                cap_out |= ev.0;
            }
            cap_env.push(ev);
            cap_dir.push(dm);
            cap_glob.push(gl);
        }
        let mut sub = FlowCtx {
            rb: fl.rb,
            ra: fl.ra,
            sm: fl.sm,
            sm_a: fl.sm_a,
            sg: fl.sg,
            cl: fl.cl,
            clp: fl.clp,
            mp: fl.mp,
            am: fl.am,
            bm: fl.bm,
            is_ar: fl.is_ar,
            has_ar: fl.has_ar,
            fg: fl.fg,
            fe: fl.fe,
            env: FxMap::default(),
            direct: FxMap::default(),
            pts: FxMap::default(),
            glob_locals: FxSet::default(),
            field_ptrs: FxSet::default(),
            interior_ptrs: FxSet::default(),
            non_interior_ptrs: FxSet::default(),
            cap_env,
            cap_dir,
            cap_glob,
            cap_write_b: vec![0; cn],
            cap_write_a: vec![0; cn],
            record: None,
            ret_ty: self.fns[thunk.0 as usize].ret,
            addr_caps: 0,
            cap_mut: 0,
            in_lambda: true,
            all_params: fl.all_params,
            mut_slots: fl.mut_slots,
            record_vec: fl.record_vec,
            has_alloc: fl.has_alloc,
            in_trust: fl.in_trust,
            in_arena_trust: fl.in_arena_trust,
            ret: 0,
            ret_a: 0,
            store: [0; 64],
            store_a: [0; 64],
            glob: 0,
            close: 0,
            close_p: 0,
            ret_close: 0,
            mut_p: 0,
            ar_m: 0,
            backing_m: 0,
        };
        self.stmts_flow(arena, body, &mut sub, true);
        fl.mut_slots |= sub.mut_slots;
        fl.mut_p |= sub.mut_p;
        fl.ar_m |= sub.ar_m;
        fl.backing_m |= sub.backing_m;
        fl.close |= sub.close | sub.ret_close;
        fl.close_p |= sub.close_p;
        fl.glob |= sub.glob;
        for i in 0..64 {
            fl.store[i] |= sub.store[i];
            fl.store_a[i] |= sub.store_a[i];
        }
        for (ci, (cn_, oci, is_s)) in captures.iter().enumerate() {
            let (wb, wa, dm, gl) = (sub.cap_write_b[ci], sub.cap_write_a[ci], sub.cap_dir[ci], sub.cap_glob[ci]);
            if let Some(oc) = *oci {
                if oc < fl.cap_env.len() && (wb != 0 || wa != 0) {
                    let e = &mut fl.cap_env[oc];
                    *e = (e.0 | wb, e.1 | wa);
                    if oc < fl.cap_write_b.len() {
                        fl.cap_write_b[oc] |= wb;
                        fl.cap_write_a[oc] |= wa;
                    }
                    if oc < fl.cap_dir.len() {
                        fl.cap_dir[oc] |= dm;
                    }
                    if oc < fl.cap_glob.len() && fl.cap_glob[oc] {
                        fl.glob |= wb | wa;
                    }
                }
                if gl && oc < fl.cap_glob.len() {
                    fl.cap_glob[oc] = true;
                }
                if sub.addr_caps & super::closure_flow::cap_bit(ci) != 0 {
                    fl.addr_caps |= super::closure_flow::cap_bit(oc);
                }
                if sub.cap_mut & super::closure_flow::cap_bit(ci) != 0 {
                    fl.cap_mut |= super::closure_flow::cap_bit(oc);
                }
            } else if !*is_s {
                if wb != 0 || wa != 0 {
                    let e = fl.env.entry(cn_.clone()).or_default();
                    *e = (e.0 | wb, e.1 | wa);
                    if dm != 0 {
                        *fl.direct.entry(cn_.clone()).or_default() |= dm;
                    }
                    fl.field_ptrs.insert(cn_.clone());
                    if fl.glob_locals.contains(cn_) {
                        fl.glob |= wb | wa;
                    }
                }
                if gl {
                    fl.glob_locals.insert(cn_.clone());
                }
            }
            if let Some(ps) = sub.pts.get(&format!("__cap_{ci}")) {
                let dst_k = oci.map(|oc| format!("__cap_{oc}")).unwrap_or_else(|| cn_.clone());
                for r in ps {
                    if let Some(rs) = r.strip_prefix("__cap_")
                        && let Ok(cj) = rs.parse::<usize>()
                        && let Some((rn, roci, false)) = captures.get(cj)
                    {
                        let rk = roci.map(|oc| format!("__cap_{oc}")).unwrap_or_else(|| rn.clone());
                        fl.add_reference(&dst_k, rk);
                    }
                }
            }
        }
        (sub.ret | cap_out, sub.ret_a)
    }
}
