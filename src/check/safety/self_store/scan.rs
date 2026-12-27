use super::*;

impl Checker<'_> {
    pub(in crate::check) fn compute_self_store_summaries(
        &self,
        arena: &Arena,
        sum: &SafetySummaries,
    ) -> SelfStoreSummaries {
        let mut out = SelfStoreSummaries::default();
        let mut cands: Vec<(FnId, usize, Option<&str>)> = Vec::new();
        for (fid, _, _, _, _) in &self.fn_bodies {
            let sig = &self.fns[fid.0 as usize];
            if (sig.recv.is_some() || sig.recv_enum.is_some()) && sum.stores_into(*fid, 0, 0) {
                cands.push((*fid, 0, None));
            }
            for (pi, (pn, _, _)) in sig.params.iter().enumerate() {
                if pi < 63 && sum.stores_into(*fid, pi + 1, pi + 1) {
                    cands.push((*fid, pi + 1, Some(pn.as_str())));
                }
            }
        }
        if cands.is_empty() {
            return out;
        }
        let empty = SelfStoreSummary::default();
        for _ in 0..16 {
            let mut ch = false;
            for &(fid, slot, param) in &cands {
                let before = out.fn_slot.get(&(fid, slot)).unwrap_or(&empty);
                let mut cur = before.clone();
                let mut lf = LocalFlow::default();
                self.scan_self_store_stmts(
                    arena,
                    &self.fn_bodies[fid.0 as usize].4,
                    slot,
                    param,
                    sum,
                    &out.fn_slot,
                    &mut lf,
                    &mut cur,
                );
                if &cur != before {
                    out.fn_slot.insert((fid, slot), cur);
                    ch = true;
                }
            }
            if !ch {
                break;
            }
        }
        let mut add_iface = |iid: IfaceId, fns: &[FnId]| {
            for (mi, &fid) in fns.iter().enumerate() {
                for slot in 0..=self.fns[fid.0 as usize].params.len().min(63) {
                    if let Some(ss) = out.fn_slot.get(&(fid, slot))
                        && !ss.is_empty()
                    {
                        out.iface_slot.entry((iid, mi, slot)).or_default().merge_from(ss);
                    }
                }
            }
        };
        for (iid, _, fns) in &self.vtables {
            add_iface(*iid, fns);
        }
        for i in 0..self.types.ifaces.len() {
            let iid = IfaceId(i as u32);
            for s in 0..self.types.structs.len() {
                if !self.vtable_map.contains_key(&(iid, StructId(s as u32)))
                    && let Some(fns) = self.struct_impls_iface(StructId(s as u32), iid)
                {
                    add_iface(iid, &fns);
                }
            }
        }
        drop(add_iface);
        let _ = self.compute_fnptr_glob(&sum.fn_stores_global, |ty, fid, shift| {
            for pi in shift..self.fns[fid.0 as usize].params.len().min(63) {
                if let Some(ss) = out.fn_slot.get(&(fid, pi + 1))
                    && !ss.is_empty()
                {
                    out.fnptr_slot.entry((ty, pi + 1 - shift)).or_default().merge_from(ss);
                }
            }
        });
        out
    }

    fn record_local_bind(
        &self,
        arena: &Arena,
        name: &str,
        value: ExprId,
        sp: (usize, Option<&str>),
        sum: &SafetySummaries,
        lf: &mut LocalFlow,
    ) {
        if self.is_ptr_or_slice(self.expr_ty[value.0 as usize])
            && let Some((fo, _)) = self.slot_field_access(arena, value, sp.0, sp.1, lf)
        {
            LocalFlow::push_ptr(&mut lf.ptr_fields, name, fo);
        }
        let mut srcs = Vec::new();
        self.collect_self_srcs(arena, value, sp.0, sp.1, sum, lf, &mut srcs, 0);
        lf.add_val(name, &srcs);
    }

    fn record_self_store(dst_off: usize, ao: bool, srcs: &[SelfSrc], out: &mut SelfStoreSummary) {
        for &s in srcs {
            let m = to_arena(s, ao);
            if m != SelfSrc::Field(dst_off) && m != SelfSrc::FieldArena(dst_off) {
                out.push(dst_off, m);
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn scan_self_store_stmts(
        &self,
        arena: &Arena,
        stmts: &[StmtId],
        slot: usize,
        param: Option<&str>,
        sum: &SafetySummaries,
        known: &FxMap<(FnId, usize), SelfStoreSummary>,
        lf: &mut LocalFlow,
        out: &mut SelfStoreSummary,
    ) {
        for &sid in stmts {
            match arena.get_stmt(sid).0 {
                Stmt::DeclVar { name, value: Some(e), .. } | Stmt::UseBind { name, value: e, .. } => {
                    self.scan_self_store_expr(arena, *e, slot, param, sum, known, lf, out);
                    self.record_local_bind(arena, name, *e, (slot, param), sum, lf);
                }
                Stmt::With(e) => {
                    self.scan_self_store_expr(arena, *e, slot, param, sum, known, lf, out);
                    if let Some((fo, _)) = self.slot_field_access(arena, *e, slot, param, lf)
                        && self.is_ptr_or_slice(self.expr_ty[e.0 as usize])
                    {
                        if let Some(ExprRes::Local(n)) = self.expr_res.get(e) {
                            LocalFlow::push_ptr(&mut lf.with_ptrs, n, fo);
                        } else if let Expr::Field { name, .. } | Expr::Ident(name) = arena.get_expr(*e).0 {
                            LocalFlow::push_ptr(&mut lf.with_ptrs, name, fo);
                        }
                    }
                }
                Stmt::Assign { target, op: AssignOp::Set, value } => {
                    self.scan_self_store_expr(arena, *target, slot, param, sum, known, lf, out);
                    self.scan_self_store_expr(arena, *value, slot, param, sum, known, lf, out);
                    if let Some(ExprRes::Local(n)) = self.expr_res.get(target) {
                        self.record_local_bind(arena, n, *value, (slot, param), sum, lf);
                    } else if let Some((dst_off, via_ptr)) = self.slot_field_access(arena, *target, slot, param, lf) {
                        let mut srcs = Vec::new();
                        self.collect_self_srcs(arena, *value, slot, param, sum, lf, &mut srcs, 0);
                        if via_ptr {
                            Self::record_self_store(dst_off, false, &srcs, out);
                        } else {
                            lf.add_field(dst_off, &srcs);
                        }
                    }
                }
                Stmt::Assign { target, value, .. } => {
                    self.scan_self_store_expr(arena, *target, slot, param, sum, known, lf, out);
                    self.scan_self_store_expr(arena, *value, slot, param, sum, known, lf, out);
                }
                Stmt::Expr(e)
                | Stmt::Unpack { value: e, .. }
                | Stmt::Return(Some(e))
                | Stmt::IncDec { target: e, .. } => {
                    self.scan_self_store_expr(arena, *e, slot, param, sum, known, lf, out)
                }
                Stmt::Guard { cond, action } => {
                    self.scan_self_store_expr(arena, *cond, slot, param, sum, known, lf, out);
                    if let GuardAction::Return(Some(e)) = action {
                        self.scan_self_store_expr(arena, *e, slot, param, sum, known, lf, out);
                    }
                }
                Stmt::If { cond, then_body, elifs, else_body, .. } => {
                    self.scan_self_store_expr(arena, *cond, slot, param, sum, known, lf, out);
                    self.scan_self_store_stmts(arena, then_body, slot, param, sum, known, lf, out);
                    for (_, c, b) in elifs {
                        self.scan_self_store_expr(arena, *c, slot, param, sum, known, lf, out);
                        self.scan_self_store_stmts(arena, b, slot, param, sum, known, lf, out);
                    }
                    self.scan_self_store_stmts(arena, else_body, slot, param, sum, known, lf, out);
                }
                Stmt::Match { scrut, arms } => {
                    self.scan_self_store_expr(arena, *scrut, slot, param, sum, known, lf, out);
                    for a in arms {
                        self.scan_self_store_stmts(arena, &a.body, slot, param, sum, known, lf, out);
                    }
                }
                Stmt::While { cond, body, .. } => {
                    self.scan_self_store_expr(arena, *cond, slot, param, sum, known, lf, out);
                    self.scan_self_store_stmts(arena, body, slot, param, sum, known, lf, out);
                }
                Stmt::ForRange { start, end, filter, body, .. } => {
                    for e in [*start, *end].into_iter().chain(*filter) {
                        self.scan_self_store_expr(arena, e, slot, param, sum, known, lf, out);
                    }
                    self.scan_self_store_stmts(arena, body, slot, param, sum, known, lf, out);
                }
                Stmt::ForIter { iter, filter, body, .. } => {
                    for e in std::iter::once(*iter).chain(*filter) {
                        self.scan_self_store_expr(arena, e, slot, param, sum, known, lf, out);
                    }
                    self.scan_self_store_stmts(arena, body, slot, param, sum, known, lf, out);
                }
                Stmt::Defer(b) | Stmt::Trust { body: b, .. } => {
                    self.scan_self_store_stmts(arena, b, slot, param, sum, known, lf, out)
                }
                _ => {}
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn scan_self_store_expr(
        &self,
        arena: &Arena,
        id: ExprId,
        slot: usize,
        param: Option<&str>,
        sum: &SafetySummaries,
        known: &FxMap<(FnId, usize), SelfStoreSummary>,
        lf: &mut LocalFlow,
        out: &mut SelfStoreSummary,
    ) {
        match arena.get_expr(id).0 {
            Expr::Call { callee, args, .. } => {
                self.scan_self_store_expr(arena, *callee, slot, param, sum, known, lf, out);
                for a in args {
                    self.scan_self_store_expr(arena, a.value, slot, param, sum, known, lf, out);
                }
                let (func, recv) = match self.expr_res.get(&id) {
                    Some(&ExprRes::Fn(f)) => (f, None),
                    Some(&ExprRes::MethodCall { recv, func }) => (func, Some(recv)),
                    _ => return,
                };
                if recv.is_none()
                    && slot == 0
                    && (self.fns[func.0 as usize].recv.is_some() || self.fns[func.0 as usize].recv_enum.is_some())
                    && let Some(ss) = known.get(&(func, 0))
                {
                    out.merge_from(ss);
                }
                let mut fwd = |e: ExprId, s: usize| {
                    let b = if let Expr::AddrOf(p) = *arena.get_expr(peel_casts(arena, e)).0 { p } else { e };
                    if self.is_slot_root(b, slot, param)
                        && let Some(ss) = known.get(&(func, s))
                    {
                        out.merge_from(ss);
                    }
                };
                if let Some(rv) = recv {
                    fwd(rv, 0);
                }
                for (ai, a) in args.iter().enumerate() {
                    fwd(a.value, self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai) + 1);
                }
                let mut edge = |dst_e: ExprId, d_slot: usize, src_e: ExprId, s_slot: usize| {
                    if d_slot == s_slot || !sum.stores_into(func, d_slot, s_slot) {
                        return;
                    }
                    let Some((dst_off, dst_deref)) = self.slot_field_access(arena, dst_e, slot, param, lf) else {
                        return;
                    };
                    let ao = s_slot < 64
                        && sum.fn_stores_arena[func.0 as usize].get(d_slot).is_some_and(|r| r & (1u64 << s_slot) != 0);
                    let mut srcs = Vec::new();
                    self.collect_self_srcs(arena, src_e, slot, param, sum, lf, &mut srcs, 0);
                    let dst_is_ptr = dst_deref
                        || (!matches!(arena.get_expr(peel_casts(arena, dst_e)).0, Expr::AddrOf(_))
                            && self.is_ty(dst_e, |t| matches!(t, Ty::Ptr { .. })));
                    if dst_is_ptr {
                        Self::record_self_store(dst_off, ao, &srcs, out);
                    } else {
                        lf.add_field(dst_off, &srcs);
                    }
                };
                if let Some(rv) = recv {
                    for (ai, a) in args.iter().enumerate() {
                        let pi = self.call_arg_order.get(&id).and_then(|o| o.get(ai).copied()).unwrap_or(ai);
                        edge(rv, 0, a.value, pi + 1);
                        edge(a.value, pi + 1, rv, 0);
                    }
                }
                for (di, da) in args.iter().enumerate() {
                    let pd = self.call_arg_order.get(&id).and_then(|o| o.get(di).copied()).unwrap_or(di);
                    for (si, sa) in args.iter().enumerate() {
                        edge(
                            da.value,
                            pd + 1,
                            sa.value,
                            self.call_arg_order.get(&id).and_then(|o| o.get(si).copied()).unwrap_or(si) + 1,
                        );
                    }
                }
            }
            Expr::IfExpr { cond, then_body, elifs, else_body, .. } => {
                self.scan_self_store_expr(arena, *cond, slot, param, sum, known, lf, out);
                self.scan_self_store_stmts(arena, then_body, slot, param, sum, known, lf, out);
                for (_, c, b) in elifs {
                    self.scan_self_store_expr(arena, *c, slot, param, sum, known, lf, out);
                    self.scan_self_store_stmts(arena, b, slot, param, sum, known, lf, out);
                }
                self.scan_self_store_stmts(arena, else_body, slot, param, sum, known, lf, out);
            }
            Expr::MatchExpr { scrut, arms } => {
                self.scan_self_store_expr(arena, *scrut, slot, param, sum, known, lf, out);
                for a in arms {
                    self.scan_self_store_stmts(arena, &a.body, slot, param, sum, known, lf, out);
                }
            }
            Expr::Catch { inner, arms, .. } => {
                self.scan_self_store_expr(arena, *inner, slot, param, sum, known, lf, out);
                for a in arms {
                    self.scan_self_store_stmts(arena, &a.body, slot, param, sum, known, lf, out);
                }
            }
            Expr::Trust { body, .. } => self.scan_self_store_stmts(arena, body, slot, param, sum, known, lf, out),
            Expr::Field { base, .. }
            | Expr::Deref(base)
            | Expr::AddrOf(base)
            | Expr::Try(base)
            | Expr::Cast { inner: base, .. }
            | Expr::Unary { inner: base, .. } => {
                self.scan_self_store_expr(arena, *base, slot, param, sum, known, lf, out)
            }
            Expr::Index { base, idx, .. } => {
                self.scan_self_store_expr(arena, *base, slot, param, sum, known, lf, out);
                self.scan_self_store_expr(arena, *idx, slot, param, sum, known, lf, out);
            }
            Expr::Slice { base, start, end } => {
                for e in std::iter::once(*base).chain(*start).chain(*end) {
                    self.scan_self_store_expr(arena, e, slot, param, sum, known, lf, out);
                }
            }
            Expr::Binary { lhs, rhs, .. } | Expr::Coalesce { lhs, rhs } => {
                self.scan_self_store_expr(arena, *lhs, slot, param, sum, known, lf, out);
                self.scan_self_store_expr(arena, *rhs, slot, param, sum, known, lf, out);
            }
            Expr::StructLit { fields, .. } => {
                for f in fields {
                    self.scan_self_store_expr(arena, f.value, slot, param, sum, known, lf, out);
                }
            }
            Expr::ArrayLit(es) | Expr::ChainedCmp { vals: es, .. } => {
                for &e in es {
                    self.scan_self_store_expr(arena, e, slot, param, sum, known, lf, out);
                }
            }
            Expr::InList { val, items } => {
                self.scan_self_store_expr(arena, *val, slot, param, sum, known, lf, out);
                for &e in items {
                    self.scan_self_store_expr(arena, e, slot, param, sum, known, lf, out);
                }
            }
            Expr::FStr(ps) => {
                for p in ps {
                    if let FPart::Expr(e, _) = p {
                        self.scan_self_store_expr(arena, *e, slot, param, sum, known, lf, out);
                    }
                }
            }
            _ => {}
        }
    }
}
