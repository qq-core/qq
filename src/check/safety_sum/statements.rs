use super::*;
use crate::check::implicit::Binding;

#[inline]
fn add_env(env: &mut FxMap<String, (u64, u64)>, name: &str, v: (u64, u64)) {
    if v != (0, 0) {
        let e = env.entry(name.to_string()).or_default();
        (e.0, e.1) = (e.0 | v.0, e.1 | v.1);
    }
}

pub(in crate::check) struct Shadow<'a> {
    name: &'a str,
    direct: u64,
    projected: Option<((u64, u64), bool)>,
}

fn replace_direct(fl: &mut FlowCtx<'_>, name: &str, mask: u64) -> u64 {
    if mask == 0 {
        fl.direct.remove(name).unwrap_or(0)
    } else if let Some(slot) = fl.direct.get_mut(name) {
        std::mem::replace(slot, mask)
    } else {
        fl.direct.insert(name.to_owned(), mask);
        0
    }
}

impl Checker<'_> {
    fn shadow<'a>(
        &self,
        arena: &Arena,
        name: &'a str,
        value: Option<ExprId>,
        mask: u64,
        fl: &mut FlowCtx<'_>,
    ) -> Shadow<'a> {
        // An address saved before the declaration can still update the outer slot.
        let projected = if !fl.pts.is_empty() && fl.rb.addressed.borrow().contains(name) {
            None
        } else {
            let field = fl.field_ptrs.contains(name);
            if field && !value.is_some_and(|v| self.field_pointer(arena, v, fl)) {
                fl.field_ptrs.remove(name);
            }
            Some((fl.env.remove(name).unwrap_or_default(), field))
        };
        Shadow { name, direct: replace_direct(fl, name, mask), projected }
    }

    // A successful return checks the function's locals after leaving the branch.
    pub(in crate::check) fn save_binder<'a>(
        &self, arena: &Arena, name: &'a str, fl: &mut FlowCtx<'_>, saved: &mut Vec<Shadow<'a>>,
    ) {
        if fl.rb.post.is_some() && name != "_" {
            saved.push(self.shadow(arena, name, None, 0, fl));
        }
    }

    pub(in crate::check) fn condition_flow<'a>(
        &self, arena: &Arena, name: Option<&'a str>, cond: ExprId, fl: &mut FlowCtx<'_>,
    ) -> Vec<Shadow<'a>> {
        let cm = self.expr_flow(arena, cond, fl);
        let mut saved = Vec::new();
        if let Some(b) = name {
            self.flow_drop(fl, Binding::Cond(cond), cm.0);
            self.save_binder(arena, b, fl, &mut saved);
            self.bind_projection(arena, b, cond, cm, fl, None);
        }
        saved
    }

    pub(in crate::check) fn flow_drop(&self, fl: &mut FlowCtx<'_>, site: Binding, mask: u64) {
        let plan = &self.drops.implicit;
        if mask == 0 || plan.by_site.is_empty() {
            return;
        }
        let idx = plan.by_site.get(&site).copied().or_else(|| plan.writes.get(&site).map(|w| w.0));
        if let Some(f) = idx.and_then(|i| plan.owners[i].method) {
            fl.cleanup_input(f, mask);
        }
    }

    // Evaluate the address once, including calls and branches that select a destination.
    fn write_mask(&self, arena: &Arena, target: ExprId, fl: &mut FlowCtx<'_>) -> u64 {
        let (b, a) = self.addr_flow(arena, target, fl, false);
        let full = b | a;
        if full == 0 || self.inline_local(arena, target) {
            return 0;
        }
        self.dst_slot_mask(arena, target, full)
    }

    // A pointer bound from a tuple, optional, enum or collection may select a borrowed field.
    pub(in crate::check) fn bind_projection(
        &self,
        arena: &Arena,
        name: &str,
        val: ExprId,
        m: (u64, u64),
        fl: &mut FlowCtx<'_>,
        slot: Option<usize>,
    ) {
        add_env(&mut fl.env, name, m);
        if m.0 != 0
            && slot
                .and_then(|i| self.forwarded_arg(arena, val, Some(i)))
                .is_none_or(|a| self.field_pointer(arena, a, fl) || self.direct_mask(arena, a, fl) != 0)
        {
            fl.field_ptrs.insert(name.to_owned());
        }
        self.track_flow_bind(arena, name, val, fl);
    }

    // An implicit array view borrows the same place as value[..]. A fixed-array
    // destination still copies the elements. Evaluate the source exactly once.
    pub(super) fn binding_flow(
        &self,
        arena: &Arena,
        id: ExprId,
        ty: TyId,
        local: bool,
        fl: &mut FlowCtx<'_>,
    ) -> (u64, u64) {
        if self.borrow_view(id, ty) {
            return self.addr_flow(arena, id, fl, true);
        }
        let v = self.expr_flow(arena, id, fl);
        // A copied implicit scalar, like a named field read, does not borrow its receiver.
        if local
            && self.numeric_element(self.expr_ty[id.0 as usize], false)
            && matches!(self.expr_res.get(&id), Some(ExprRes::WithField(..) | ExprRes::SelfField(..)))
        {
            return (0, 0);
        }
        if local || self.is_escape_expr_ty(id) { v } else { (0, 0) }
    }

    fn result_flow(
        &self, arena: &Arena, value: Option<ExprId>, fl: &mut FlowCtx<'_>, tail: bool,
    ) -> (u64, u64) {
        let v = value.map_or((0, 0), |id| {
            if fl.ret_ty != NO_TY && self.borrow_view(id, fl.ret_ty) {
                self.addr_flow(arena, id, fl, true)
            } else {
                self.expr_flow(arena, id, fl)
            }
        });
        let m = promote_arena(fl, v);
        fl.ret |= m.0;
        fl.ret_a |= m.1;
        if !fl.in_lambda && let Some(post) = fl.rb.post
            && (!tail || post.implicit) && value.is_none_or(|id| !self.return_operand_exits(arena, id))
        {
            post.success.set(true);
            // Capture the operand before its block restores shadowed names.
            if let Some(id) = value {
                let direct = self.direct_mask(arena, id, fl);
                if direct != 0 { *post.returned.borrow_mut().entry("ret".to_owned()).or_default() |= direct; }
                add_env(&mut fl.env, "ret", m);
                self.track_flow_bind(arena, "ret", id, fl);
            }
        }
        v
    }

    pub(in crate::check) fn stmts_flow(
        &self, arena: &Arena, stmts: &[StmtId], fl: &mut FlowCtx<'_>, tail: bool,
    ) -> (u64, u64) {
        self.body_flow(arena, stmts, fl, tail, &[], Vec::new())
    }

    pub(in crate::check) fn body_flow<'a>(
        &'a self,
        arena: &'a Arena,
        stmts: &[StmtId],
        fl: &mut FlowCtx<'_>,
        tail: bool,
        ens: &[ExprId],
        mut shadowed: Vec<Shadow<'a>>,
    ) -> (u64, u64) {
        let entry = (fl.clause_paths() && self.return_block_exits(arena, stmts)).then(|| {
            let mut saved = fl.direct.clone();
            for b in shadowed.iter().rev() {
                if b.direct == 0 { saved.remove(b.name); } else { saved.insert(b.name.to_owned(), b.direct); }
            }
            (saved, fl.rb.post.is_some_and(|p| p.success.replace(false)))
        });
        let mut last = (0, 0);
        let mut record = None;
        // Save absent entries too. An assignment can introduce an alias later in this block.
        for (i, &sid) in stmts.iter().enumerate() {
            fl.record = record.filter(|_| self.immediate_record_use(arena, sid));
            // Plain scalar bindings and discards cannot rebind pointers or run cleanup.
            record = fl.record.filter(|_| {
                let ty = match arena.get_stmt(sid).0 {
                    Stmt::DeclVar { .. } => self.stmt_var_ty.get(&sid).copied().unwrap_or(NO_TY),
                    Stmt::Assign { target, op: AssignOp::Set, .. } if self.is_local_expr(*target) =>
                        self.expr_ty[target.0 as usize],
                    Stmt::Assign { target, op: AssignOp::Set, value }
                        if matches!(arena.get_expr(*target).0, Expr::Ident(n) if n == "_") => {
                        self.expr_ty[value.0 as usize]
                    }
                    _ => NO_TY,
                };
                self.numeric_element(ty, false)
            });
            let is_t = tail && i + 1 == stmts.len();
            last = match arena.get_stmt(sid).0 {
                Stmt::Expr(e) if is_t => self.result_flow(arena, Some(*e), fl, true),
                Stmt::Expr(e) => self.expr_flow(arena, *e, fl),
                Stmt::DeclVar { name, value, .. } => {
                    // Resolve the initializer while the outer binding is still visible.
                    if let Some(v) = value {
                        if matches!(arena.get_expr(*v).0, Expr::StructLit { .. }) {
                            record = Some(sid);
                        }
                        let ty = self.stmt_var_ty.get(&sid).copied().unwrap_or(NO_TY);
                        let m = self.binding_flow(arena, *v, ty, true, fl);
                        self.flow_drop(fl, Binding::Local(sid, 0), m.0);
                        let mask = self.direct_mask(arena, *v, fl);
                        shadowed.push(self.shadow(arena, name, *value, mask, fl));
                        add_env(&mut fl.env, name, m);
                        self.track_flow_bind(arena, name, *v, fl);
                    } else {
                        shadowed.push(self.shadow(arena, name, None, 0, fl));
                    }
                    (0, 0)
                }
                Stmt::UseBind { name, value: v } => {
                    let m = self.expr_flow(arena, *v, fl);
                    let dm = self.direct_mask(arena, *v, fl);
                    shadowed.push(self.shadow(arena, name, Some(*v), dm, fl));
                    add_env(&mut fl.env, name, m);
                    self.track_flow_bind(arena, name, *v, fl);
                    if let Some(&method) = self.stmt_close.get(&sid) {
                        fl.cleanup_input(method, m.0);
                    }
                    if self.stmt_close.contains_key(&sid) && self.is_ty(*v, |t| matches!(t, Ty::Ptr { .. })) {
                        fl.close |= dm;
                        fl.mut_p |= m.0 | m.1;
                        if !fl.in_arena_trust && self.is_ar_bi(arena, fl.is_ar, fl.has_ar, *v) {
                            fl.ar_m |= m.0;
                        }
                    }
                    (0, 0)
                }
                Stmt::Unpack { names, value: v, shadow } => {
                    let m = self.expr_flow(arena, *v, fl);
                    let dm = self.direct_mask(arena, *v, fl);
                    for (j, nm) in names.iter().enumerate() {
                        self.flow_drop(fl, Binding::Local(sid, j), m.0);
                        if nm == "_" {
                            continue;
                        }
                        if *shadow {
                            shadowed.push(self.shadow(arena, nm, Some(*v), dm, fl));
                        }
                        self.bind_projection(arena, nm, *v, m, fl, Some(j));
                        if !*shadow && dm != 0 {
                            *fl.direct.entry(nm.clone()).or_default() |= dm;
                        }
                    }
                    (0, 0)
                }
                Stmt::With(e) => {
                    let m = self.addr_flow(arena, *e, fl, false);
                    if let Some((key, _)) = self.stmt_with_key.get(&sid) {
                        add_env(&mut fl.env, key, m);
                        self.track_flow_bind(arena, key, *e, fl);
                        let dm = self.with_direct_mask(arena, *e, fl);
                        if dm != 0 {
                            *fl.direct.entry(key.clone()).or_default() |= dm;
                        }
                    }
                    (0, 0)
                }
                Stmt::Assign { target, op, value } => {
                    let dest = self.expr_res.get(target);
                    let first = target_first(arena, indirect_target(arena, *target));
                    let early = first.then(|| self.write_mask(arena, *target, fl));
                    let v = self.binding_flow(
                        arena,
                        *value,
                        self.expr_ty[target.0 as usize],
                        matches!(dest, Some(ExprRes::Local(_))),
                        fl,
                    );
                    self.flow_drop(fl, Binding::Local(sid, 0), v.0);
                    if let Some(ExprRes::Local(n)) = dest {
                        if *op == AssignOp::Set && matches!(arena.get_expr(*value).0, Expr::StructLit { .. }) {
                            record = Some(sid);
                        }
                        // Only the first assignment declares a local. Updates still merge across branches.
                        if self.stmt_var_ty.contains_key(&sid) {
                            shadowed.push(self.shadow(arena, n, Some(*value), 0, fl));
                        }
                        self.track_flow_bind(arena, n, *value, fl);
                        if v != (0, 0) {
                            add_env(&mut fl.env, n, v);
                            let dm = self.direct_mask(arena, *value, fl);
                            if dm != 0 {
                                *fl.direct.entry(n.clone()).or_default() |= dm;
                            }
                        }
                    } else if fl.in_lambda
                        && let Some(ExprRes::Capture(ci, _)) = dest
                    {
                        self.assign_cap_flow(arena, *ci, *value, v, fl);
                    } else {
                        let dpm = early.unwrap_or_else(|| self.write_mask(arena, *target, fl));
                        if !self.is_interior_target(arena, *target, fl) {
                            fl.mut_p |= dpm;
                        }
                        if !fl.in_arena_trust
                            && (self.in_ar_place(arena, fl.is_ar, *target) || self.ty_has_ar_expr(fl.has_ar, *target))
                        {
                            fl.ar_m |= dpm;
                        }
                        if *op == AssignOp::Set
                            && let Expr::Deref(inner) = arena.get_expr(*target).0
                        {
                            let dm = self.direct_mask(arena, *inner, fl);
                            if dm.is_power_of_two() {
                                fl.close &= !dm;
                            }
                        }
                        self.propagate_indirect_flow(arena, *target, *value, v, fl);
                        if v != (0, 0) {
                            if self.is_global_flow(arena, *target, fl) {
                                fl.glob |= v.0 | v.1;
                            }
                            expand_store(&mut fl.store, dpm, v.0);
                            expand_store(&mut fl.store_a, dpm, v.1);
                        }
                    }
                    (0, 0)
                }
                Stmt::IncDec { target, .. } => {
                    if !matches!(self.expr_res.get(target), Some(ExprRes::Local(_))) {
                        let dpm = self.write_mask(arena, *target, fl);
                        if !self.is_interior_target(arena, *target, fl) {
                            fl.mut_p |= dpm;
                        }
                        if !fl.in_arena_trust && self.in_ar_place(arena, fl.is_ar, *target) {
                            fl.ar_m |= dpm;
                        }
                    }
                    (0, 0)
                }
                Stmt::Return(val) => {
                    self.result_flow(arena, *val, fl, false);
                    fl.ret_close |= fl.close;
                    fl.close = 0;
                    (0, 0)
                }
                Stmt::Fail(_) | Stmt::Break | Stmt::Continue => {
                    fl.ret_close |= fl.close;
                    fl.close = 0;
                    (0, 0)
                }
                Stmt::Guard { cond, action } => {
                    let _ = self.expr_flow(arena, *cond, fl);
                    let cg = fl.close;
                    if let GuardAction::Return(value) = action {
                        self.result_flow(arena, *value, fl, false);
                    }
                    fl.ret_close |= fl.close;
                    fl.close = cg;
                    (0, 0)
                }
                Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                    self.if_flow(arena, cond_bind.as_deref(), *cond, then_body, elifs, else_body, fl, is_t)
                }
                Stmt::Match { scrut, arms } => self.match_flow(arena, *scrut, arms, fl, is_t),
                Stmt::While { bind, cond, invs, body } => {
                    self.loop_flow(fl, |f| {
                        let saved = self.condition_flow(arena, bind.as_deref(), *cond, f);
                        for &iv in invs {
                            let _ = self.expr_flow(arena, iv, f);
                        }
                        let _ = self.body_flow(arena, body, f, false, &[], saved);
                    });
                    (0, 0)
                }
                Stmt::ForRange { var, start, end, filter, invs, body, .. } => {
                    let _ = self.expr_flow(arena, *start, fl);
                    let _ = self.expr_flow(arena, *end, fl);
                    self.loop_flow(fl, |f| {
                        let mut saved = Vec::new();
                        self.save_binder(arena, var, f, &mut saved);
                        for &e in filter.iter().chain(invs) {
                            let _ = self.expr_flow(arena, e, f);
                        }
                        let _ = self.body_flow(arena, body, f, false, &[], saved);
                    });
                    (0, 0)
                }
                Stmt::ForIter { idx_var, var, iter, filter, invs, body } => {
                    let im = self.expr_flow(arena, *iter, fl);
                    let borrows = self
                        .stmt_var_ty
                        .get(&sid)
                        .is_none_or(|&t| t == NO_TY || is_escape_ty(&self.types, t, &mut Vec::new()));
                    self.loop_flow(fl, |f| {
                        let mut saved = Vec::new();
                        if let Some(idx) = idx_var {
                            self.save_binder(arena, idx, f, &mut saved);
                        }
                        self.save_binder(arena, var, f, &mut saved);
                        if borrows {
                            self.bind_projection(arena, var, *iter, im, f, None);
                        }
                        if let Some(fe) = filter {
                            let _ = self.expr_flow(arena, *fe, f);
                        }
                        for &iv in invs {
                            let _ = self.expr_flow(arena, iv, f);
                        }
                        let _ = self.body_flow(arena, body, f, false, &[], saved);
                    });
                    (0, 0)
                }
                Stmt::Defer(body) => {
                    let _ = self.stmts_flow(arena, body, fl, false);
                    (0, 0)
                }
                Stmt::Trust { is_arena, body } => {
                    let (pt, pa) = (fl.in_trust, fl.in_arena_trust);
                    (fl.in_trust, fl.in_arena_trust) = (true, pa || *is_arena);
                    let r = self.stmts_flow(arena, body, fl, is_t);
                    let v = promote_arena(fl, r);
                    (fl.in_trust, fl.in_arena_trust) = (pt, pa);
                    v
                }
            };
        }
        // Only the outer block has clauses. Its locals are still in scope here.
        if !ens.is_empty() && fl.rb.post.is_some_and(|p| p.implicit || p.success.get()) {
            fl.record = None;
            self.contract_flow(arena, ens, fl, false);
        }
        if !shadowed.is_empty() {
            // A value block can return the inner binding after its name goes out of scope.
            if let Some(&sid) = stmts.last()
                && let Stmt::Expr(e) = arena.get_stmt(sid).0
                && self.expr_ty[e.0 as usize] != self.types.void
            {
                let masks = [self.direct_mask(arena, *e, fl), self.direct_mask_ext(arena, *e, fl, true, 0)];
                let field = self.field_pointer(arena, *e, fl);
                fl.rb.tails.borrow_mut().insert(*e, (masks, field));
            }
            for Shadow { name, direct, projected } in shadowed.into_iter().rev() {
                replace_direct(fl, name, direct);
                if let Some((outer, field)) = projected {
                    fl.env.remove(name);
                    add_env(&mut fl.env, name, outer);
                    if field {
                        fl.field_ptrs.insert(name.to_owned());
                    } else {
                        fl.field_ptrs.remove(name);
                    }
                }
            }
        }
        if let Some((direct, prior)) = entry {
            // Explicit successes still reach the postconditions, even from a terminal block.
            if let Some(post) = fl.rb.post {
                if post.success.get() { contract::merge(&mut post.returned.borrow_mut(), &fl.direct); }
                if prior { post.success.set(true); }
            }
            fl.direct = direct;
        }
        fl.record = None;
        last
    }
}
