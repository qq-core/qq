//! Follow global aliases through function bodies until the call summaries converge.
use super::*;

mod bindings;
use bindings::Bindings;

struct GlobWalk<'a, 'ctx> {
    ck: &'a Checker<'ctx>,
    arena: &'a Arena,
    sum: &'a SafetySummaries,
    gs: &'a GlobalSummaries,
    loc: FxMap<String, u64>,
    param_slot: FxMap<String, usize>,
    esc_ret: bool,
    post_root: Option<&'a [StmtId]>,
    success: bool,
    optional: bool,
    mut_g: u64,
    ret_g: u64,
    out_slots: u64,
    out_globs: u64,
}

impl GlobWalk<'_, '_> {
    fn add_loc(&mut self, name: &str, g: u64) {
        if g != 0 && name != "_" {
            *self.loc.entry(name.to_string()).or_default() |= g;
        }
    }

    fn ret_expr(&mut self, e: Option<ExprId>) {
        let g = e.map_or(0, |id| self.expr(id));
        if !self.success && e.is_none_or(|id| !self.ck.return_operand_exits(self.arena, id)) {
            self.success = true;
        }
        if self.esc_ret { self.ret_g |= g; }
    }

    fn stmts(&mut self, body: &[StmtId], tail: bool) -> u64 {
        self.block(body, tail, Bindings::new(self, body))
    }

    fn block(&mut self, body: &[StmtId], tail: bool, mut saved: Bindings) -> u64 {
        let mut last = 0;
        for (idx, &sid) in body.iter().enumerate() {
            let is_tail = tail && idx + 1 == body.len();
            last = match self.arena.get_stmt(sid).0 {
                Stmt::Expr(e) => { let g = self.expr(*e); if is_tail && self.esc_ret { self.ret_g |= g; } g }
                Stmt::DeclVar { name, value, .. } => {
                    let g = value.map_or(0, |e| self.expr(e));
                    saved.bind(self, name, g);
                    0
                }
                Stmt::UseBind { name, value, .. } => {
                    let g = self.expr(*value);
                    saved.bind(self, name, g);
                    if let Some(&cf) = self.ck.stmt_close.get(&sid) {
                        self.mut_g |= self.gs.fn_mut_mask(cf);
                        if self.ck.is_ty(*value, |t| matches!(t, Ty::Ptr { .. })) { self.mut_g |= g; }
                    }
                    0
                }
                Stmt::With(e) => { let _ = self.expr(*e); 0 }
                Stmt::Unpack { names, value, shadow } => {
                    let g = self.expr(*value);
                    for v in names {
                        if *shadow { saved.declare(self, v); }
                        self.add_loc(v, g);
                    }
                    0
                }
                Stmt::Assign { target, op, value } => {
                    let vg = self.expr(*value);
                    let _ = self.expr(*target);
                    if saved.nested && self.ck.stmt_var_ty.contains_key(&sid)
                        && let Some(ExprRes::Local(name)) = self.ck.expr_res.get(target)
                    {
                        saved.declare(self, name);
                    }
                    self.write_target(*target, *op == AssignOp::Set, vg);
                    0
                }
                Stmt::IncDec { target, .. } => { let _ = self.expr(*target); self.write_target(*target, false, 0); 0 }
                Stmt::Return(val) => { self.ret_expr(*val); 0 }
                Stmt::Guard { cond, action } => {
                    let _ = self.expr(*cond);
                    if let GuardAction::Return(e) = action { self.ret_expr(*e); }
                    0
                }
                Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                    self.if_flow(cond_bind.as_deref(), *cond, then_body, elifs, else_body, is_tail)
                }
                Stmt::Match { scrut, arms } => self.match_flow(*scrut, arms, is_tail),
                Stmt::While { bind, cond, body, .. } => {
                    for _ in 0..2 {
                        self.branch(bind.as_deref(), *cond, body, false);
                    }
                    0
                }
                Stmt::ForRange { var, start, end, filter, body, .. } => {
                    let _ = self.expr(*start);
                    let _ = self.expr(*end);
                    self.for_body(var, 0, None, *filter, body);
                    0
                }
                Stmt::ForIter { idx_var, var, iter, filter, body, .. } => {
                    let ig = self.expr(*iter);
                    self.for_body(var, ig, idx_var.as_deref(), *filter, body);
                    0
                }
                Stmt::Defer(b) => { let _ = self.stmts(b, false); 0 }
                Stmt::Trust { body: b, .. } => self.stmts(b, is_tail),
                _ => 0,
            };
        }
        saved.restore(self);
        last
    }

    fn if_flow(
        &mut self,
        bind: Option<&str>,
        cond: ExprId,
        then_b: &[StmtId],
        elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
        else_b: &[StmtId],
        tail: bool,
    ) -> u64 {
        let mut g = self.branch(bind, cond, then_b, tail);
        for (b, c, bd) in elifs {
            g |= self.branch(b.as_deref(), *c, bd, tail);
        }
        g | self.stmts(else_b, tail)
    }

    fn write_target(&mut self, mut target: ExprId, is_set: bool, vg: u64) {
        if is_set
            && let Expr::Ident(n) = self.arena.get_expr(target).0
            && self.ck.is_local_expr(target)
        {
            return self.add_loc(n, vg);
        }
        let mut derefed = false;
        loop {
            match self.ck.expr_res.get(&target) {
                Some(ExprRes::Global(gid)) => { self.mut_g |= global_bit(gid.0); return; }
                Some(ExprRes::SelfField(..)) => { if vg != 0 { self.out_slots |= 1; self.out_globs |= vg; } return; }
                Some(ExprRes::Local(n)) => {
                    if derefed
                        || (!is_set
                            && self.ck.is_ty(target, |t| matches!(t, Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)))
                    {
                        if let Some(&g) = self.loc.get(n) { self.mut_g |= g; }
                        if vg != 0
                            && let Some(&s) = self.param_slot.get(n)
                        {
                            self.out_slots |= 1u64 << s.min(63);
                            self.out_globs |= vg;
                        }
                    } else { self.add_loc(n, vg); }
                    return;
                }
                _ => {}
            }
            match *self.arena.get_expr(target).0 {
                Expr::Deref(b) => { derefed = true; target = b; }
                Expr::Field { base, .. } => {
                    if self.ck.is_ty(base, |t| matches!(t, Ty::Ptr { .. })) {
                        derefed = true;
                    }
                    target = base;
                }
                Expr::Index { base, .. } => {
                    let bt = self.ck.expr_ty[base.0 as usize];
                    if !is_set
                        || (bt != NO_TY
                            && (matches!(self.ck.types.get(bt), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)
                                || self.ck.vec_buf_elem(bt).is_some()))
                    {
                        derefed = true;
                    }
                    target = base;
                }
                Expr::Cast { inner, .. } | Expr::AddrOf(inner) | Expr::Try(inner) => target = inner,
                _ => { self.mut_g |= self.expr_val(target); return; }
            }
        }
    }

    fn expr_val(&self, id: ExprId) -> u64 {
        if let Some(ExprRes::Global(gid)) = self.ck.expr_res.get(&id) { return global_bit(gid.0); }
        match self.arena.get_expr(id).0 {
            Expr::Ident(n) if self.ck.is_local_expr(id) => self.loc.get(n).copied().unwrap_or(0),
            Expr::AddrOf(x) | Expr::Deref(x) | Expr::Field { base: x, .. } | Expr::Index { base: x, .. }
            | Expr::Slice { base: x, .. } | Expr::Cast { inner: x, .. } | Expr::Try(x) => self.expr_val(*x),
            _ => 0,
        }
    }

    fn propagate_out(&mut self, arg: ExprId, g: u64) {
        if g == 0 { return; }
        let p = match *self.arena.get_expr(peel_casts(self.arena, arg)).0 {
            Expr::AddrOf(i) => i,
            _ => arg,
        };
        if let Some(ExprRes::Local(n)) = self.ck.expr_res.get(&p) {
            self.add_loc(n, g);
            if let Some(&s) = self.param_slot.get(n) { self.out_slots |= 1u64 << s.min(63); self.out_globs |= g; }
        } else if let Some(ExprRes::SelfField(..)) = self.ck.expr_res.get(&p) {
            self.out_slots |= 1;
            self.out_globs |= g;
        }
    }

    fn expr(&mut self, id: ExprId) -> u64 {
        for &(_, f) in self.ck.drops.implicit.discards(id) { self.mut_g |= self.gs.fn_mut_mask(f); }
        if let Some(ExprRes::Global(gid)) = self.ck.expr_res.get(&id) { return global_bit(gid.0); }
        match self.arena.get_expr(id).0 {
            Expr::Ident(n) if self.ck.is_local_expr(id) => self.loc.get(n).copied().unwrap_or(0),
            Expr::AddrOf(x)
            | Expr::Deref(x)
            | Expr::Cast { inner: x, .. }
            | Expr::Field { base: x, .. } => self.expr(*x),
            Expr::Try(x) => {
                if self.optional && matches!(self.ck.expr_res.get(&id), Some(ExprRes::OptTry)) { self.success = true; }
                self.expr(*x)
            }
            Expr::Index { base, idx, .. } => { let b = self.expr(*base); let _ = self.expr(*idx); b }
            Expr::Slice { base, start, end } => {
                let b = self.expr(*base);
                for x in [*start, *end].into_iter().flatten() { let _ = self.expr(x); }
                b
            }
            Expr::Unary { inner, .. } => { let _ = self.expr(*inner); 0 }
            Expr::Binary { op, lhs, rhs } => {
                let (l, r) = (self.expr(*lhs), self.expr(*rhs));
                if matches!(op, BinOp::Add | BinOp::Sub) { l | r } else { 0 }
            }
            Expr::Coalesce { lhs, rhs } => self.expr(*lhs) | self.expr(*rhs),
            Expr::InList { val, items } => { let _ = self.expr(*val); for &e in items { let _ = self.expr(e); } 0 }
            Expr::ChainedCmp { vals, .. } => { for &e in vals { let _ = self.expr(e); } 0 }
            Expr::FStr(ps) => { for p in ps { if let FPart::Expr(e, _) = p { let _ = self.expr(*e); } } 0 }
            Expr::ArrayLit(es) => es.iter().fold(0, |a, &e| a | self.expr(e)),
            Expr::StructLit { fields, .. } => fields.iter().fold(0, |a, f| a | self.expr(f.value)),
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } => {
                self.if_flow(cond_bind.as_deref(), *cond, then_body, elifs, else_body, false)
            }
            Expr::MatchExpr { scrut, arms } => self.match_flow(*scrut, arms, false),
            Expr::Catch { inner, arms, .. } => {
                arms.iter().fold(self.expr(*inner), |acc, a| acc | self.stmts(&a.body, false))
            }
            Expr::Trust { body, .. } => self.stmts(body, false),
            Expr::Lambda { .. } => {
                if let Some(ExprRes::Closure { captures, .. }) = self.ck.expr_res.get(&id) {
                    captures.iter().fold(0, |a, (cn, _, _)| a | self.loc.get(cn).copied().unwrap_or(0))
                } else {
                    0
                }
            }
            Expr::Call { callee, args, .. } => self.call(id, *callee, args),
            _ => 0,
        }
    }

    fn call(&mut self, id: ExprId, callee: ExprId, args: &[CallArg]) -> u64 {
        let (res, ord) = (self.ck.expr_res.get(&id), self.ck.call_arg_order.get(&id));
        let ags: Vec<u64> = args.iter().map(|a| self.expr(a.value)).collect();
        let known = self.ck.global_call_target(res, callee, args.len());
        match known.as_ref().or(res) {
            Some(ExprRes::MethodCall { recv, func }) => {
                let rg = self.expr(*recv);
                self.direct_call(*func, Some((*recv, rg)), args, ord, &ags)
            }
            Some(ExprRes::Fn(func)) => self.direct_call(*func, None, args, ord, &ags),
            Some(ExprRes::PushFStr { recv, push_fn, .. }) => {
                self.mut_g |= self.gs.fn_mut_mask(*push_fn);
                if let Some(r) = recv {
                    self.mut_g |= self.expr(*r);
                }
                0
            }
            Some(ExprRes::IfaceCall { recv, iface, method }) => {
                let rg = self.expr(*recv);
                self.mut_g |= self.gs.iface_mut_mask(*iface, *method) | rg;
                self.gs.iface_ret_mask(*iface, *method) | rg | self.mut_ptr_args(args, &ags)
            }
            Some(ExprRes::ExternFn(eid)) => {
                if self.ck.externs[eid.0 as usize].effects.0 & Effects::STATE.0 != 0 { self.mut_g |= GLOB_ANY_BIT; }
                let _ = self.mut_ptr_args(args, &ags);
                0
            }
            Some(ExprRes::Builtin(b)) => match b {
                Builtin::DropVal(Some(cf)) => {
                    self.mut_g |= self.gs.fn_mut_mask(*cf) | ags.first().copied().unwrap_or(0);
                    0
                }
                Builtin::Rt(RuntimeFn::Free | RuntimeFn::Realloc | RuntimeFn::Sha256Block)
                | Builtin::Store
                | Builtin::VolatileStore
                | Builtin::MemZero
                | Builtin::MemCopy => {
                    if let Some(&g) = ags.first() { self.mut_g |= g; } 0
                }
                Builtin::Load | Builtin::VolatileLoad | Builtin::Cast(_) => ags.first().copied().unwrap_or(0),
                _ => 0,
            },
            Some(ExprRes::EnumConstruct(..)) => ags.iter().copied().fold(0, |a, b| a | b),
            _ => {
                let (cg, ct) = (self.expr(callee), self.ck.expr_ty[callee.0 as usize]);
                if ct != NO_TY && matches!(self.ck.types.get(ct), Ty::FnPtr { .. } | Ty::Closure { .. }) {
                    self.mut_g |= self.gs.fnptr_mut_mask(self.ck, callee, ct) | cg;
                    self.gs.fnptr_ret_mask(ct) | cg | self.mut_ptr_args(args, &ags)
                } else {
                    0
                }
            }
        }
    }

    fn mut_ptr_args(&mut self, args: &[CallArg], ags: &[u64]) -> u64 {
        let mut all = 0;
        for (a, &g) in args.iter().zip(ags) {
            all |= g;
            let at = self.ck.expr_ty[a.value.0 as usize];
            if at != NO_TY && contains_mut_ptr(&self.ck.types, at, &mut Vec::new()) { self.mut_g |= g; }
        }
        all
    }

    fn direct_call(
        &mut self,
        func: FnId,
        recv: Option<(ExprId, u64)>,
        args: &[CallArg],
        ord: Option<&Vec<usize>>,
        ags: &[u64],
    ) -> u64 {
        let fi = func.0 as usize;
        self.mut_g |= self.gs.fn_mut_mask(func);
        let ((dm, gm), fm) = (self.gs.fn_out_mask(func), self.sum.fn_ret_borrows[fi] | self.sum.fn_ret_arena[fi]);
        let mut ret = self.gs.fn_ret_mask(func);
        if let Some((rv, rg)) = recv {
            if self.sum.mutates_receiver(func) || self.sum.closes_slot(func, 0) { self.mut_g |= rg; }
            if fm & 1 != 0 { ret |= rg; }
            if gm != 0 && dm & 1 != 0 { self.propagate_out(rv, gm); }
        }
        for (ai, a) in args.iter().enumerate() {
            let pi = ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
            let (slot, ag) = (pi + 1, ags[ai]);
            if self.sum.mutates_slot(func, slot) || self.sum.closes_slot(func, slot) { self.mut_g |= ag; }
            if pi < 63 && fm & (1u64 << slot) != 0 { ret |= ag; }
            if gm != 0 && pi < 63 && dm & (1u64 << slot) != 0 { self.propagate_out(a.value, gm); }
            if ag != 0 {
                if let Some((rv, _)) = recv && self.sum.stores_into(func, 0, slot) { self.propagate_out(rv, ag); }
                for (di, da) in args.iter().enumerate() {
                    let pd = ord.and_then(|o| o.get(di).copied()).unwrap_or(di);
                    if di != ai && self.sum.stores_into(func, pd + 1, slot) { self.propagate_out(da.value, ag); }
                }
            }
        }
        ret
    }
}

impl Checker<'_> {
    pub(in super::super::super) fn compute_global_summaries(
        &self,
        arena: &Arena,
        sum: &SafetySummaries,
        esc_ret: &[bool],
    ) -> GlobalSummaries {
        if self.globals.is_empty() { return GlobalSummaries::default(); }
        let nf = self.fns.len();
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
        // Include only actual cleanup sites. Returning an owner transfers it.
        let mut drops = FxMap::<FnId, Vec<FnId>>::default();
        for o in &self.drops.implicit.owners {
            if let Some(method) = o.method { drops.entry(o.caller).or_default().push(method); }
        }
        const MAX_PASSES: usize = 32;
        let solve = |order: &[usize]| {
            let mut gs = GlobalSummaries {
                fn_mut: vec![0; nf],
                fn_ret: vec![0; nf],
                fn_out: vec![(0, 0); nf],
                ..Default::default()
            };
            for _ in 0..MAX_PASSES {
                self.refresh_indirect_globals(&mut gs, &taken, &closures);
                let mut ch = false;
                for (fid, _, req, ens, body) in self.summary_bodies(order) {
                    let fi = fid.0 as usize;
                    let (mut_g, ret_g, out_g) = if self.drops.helpers.contains_key(fid) {
                        (self.eff_callees[fi].iter().fold(0u64, |a, &(c, _, _)| a | gs.fn_mut[c]), 0, (0, 0))
                    } else {
                        let pslot = self.fns[fi].params.iter().enumerate()
                            .map(|(pi, (pn, _, _))| (pn.clone(), pi + 1)).collect();
                        let mut w = GlobWalk {
                            ck: self,
                            arena,
                            sum,
                            gs: &gs,
                            loc: FxMap::default(),
                            param_slot: pslot,
                            esc_ret: esc_ret[fi],
                            post_root: (!ens.is_empty()).then_some(body),
                            success: ens.is_empty(),
                            optional: !self.fns[fi].is_test,
                            mut_g: 0,
                            ret_g: 0,
                            out_slots: 0,
                            out_globs: 0,
                        };
                        if let Some(closes) = drops.get(fid) { for &cf in closes { w.mut_g |= gs.fn_mut_mask(cf); } }
                        let checked = req.iter().all(|&id| { w.expr(id); !self.expr_exits(arena, id, false) });
                        if checked { w.stmts(body, true); }
                        if !ens.is_empty() && (w.success
                            || checked && !self.drops.implicit.postcondition_exits.contains(fid)) {
                            w.add_loc("ret", w.ret_g);
                            for &id in ens { w.expr(id); if self.expr_exits(arena, id, false) { break; } }
                        }
                        if !checked { w.stmts(body, true); }
                        (w.mut_g, if esc_ret[fi] { w.ret_g } else { 0 }, (w.out_slots, w.out_globs))
                    };
                    if mut_g != gs.fn_mut[fi] || ret_g != gs.fn_ret[fi] || out_g != gs.fn_out[fi] {
                        (gs.fn_mut[fi], gs.fn_ret[fi], gs.fn_out[fi], ch) = (mut_g, ret_g, out_g, true);
                    }
                }
                if !ch { return (gs, true); }
            }
            (gs, false)
        };
        // Visit callees first on long chains. Retry in declaration order for
        // cycles that converge faster there and keep its output aliases on exhaustion.
        if let Some(order) = self.summary_order(MAX_PASSES) && let (next, true) = solve(&order) {
            return next;
        }
        let (mut gs, converged) = solve(&[]);
        if converged { return gs; }
        gs.fn_mut.fill(GLOB_ANY_BIT);
        for (fi, &e) in esc_ret.iter().enumerate() { if e { gs.fn_ret[fi] = GLOB_ANY_BIT; } }
        self.refresh_indirect_globals(&mut gs, &taken, &closures);
        gs
    }
}
