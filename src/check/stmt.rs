mod receiver_field;
mod return_flow;
mod zero;
use super::{collect::*, compat::CompatSite, fx::*, *};

pub(super) struct IfParts<'b> {
    pub cond_bind: &'b Option<String>,
    pub cond: ExprId,
    pub then_body: &'b [StmtId],
    pub elifs: &'b [(Option<String>, ExprId, Vec<StmtId>)],
    pub else_body: &'b [StmtId],
}

mod contracts;

impl Checker<'_> {
    pub(super) fn check_bodies_report(&mut self, arena: &mut Arena, ctx: &mut FnCtx) {
        let settled = self.fn_bodies.len();
        let mut initializers = Vec::new();
        for gi in 0..self.globals.len() {
            let Some(init) = self.globals[gi].init else { continue };
            loop {
                let mark = self.diags.items.len();
                self.check_global_value(arena, ctx, gi, init, true);
                self.flush_pending_mono(arena);
                if !self.flush_iter_desugars(arena).is_empty() {
                    self.diags.items.truncate(mark);
                    continue;
                }
                initializers.push((gi, init, ctx.used_effects, ctx.called_extern));
                self.payload_initializer(arena, ctx, gi);
                break;
            }
        }
        self.check_extern_contracts(arena, ctx, true);
        self.report_body_range(arena, ctx, 0, settled);
        // A factory can return a local. Resolve that binding before deciding whether
        // a projected scalar owns cleanup, and before the first safety walk.
        for (gi, init, effects, called_extern) in initializers {
            if self.globals[gi].init != Some(init) { continue; } // A typed error wrapper checked the replacement.
            ctx.reset(None, self.globals[gi].module, None, true);
            ctx.used_effects = effects;
            ctx.called_extern = called_extern;
            self.global_init_effects(arena, ctx, gi, init);
        }
        self.infer_close_suffix(arena, ctx, settled);
    }

    pub(super) fn report_body_range(&mut self, arena: &mut Arena, ctx: &mut FnCtx, start: usize, end: usize) {
        for i in start..end {
            loop {
                let mark = self.diags.items.len();
                self.check_fn(arena, ctx, i, true);
                self.flush_pending_mono(arena);
                if self.flush_iter_desugars(arena).is_empty() { break; }
                self.diags.items.truncate(mark);
                while ctx.try_edits.last().is_some_and(|e| e.2 >= mark) { ctx.try_edits.pop(); }
            }
        }
    }

    pub(super) fn check_fn(&mut self, arena: &Arena, ctx: &mut FnCtx, bi: usize, report: bool) -> bool {
        let (fid, mi) = (self.fn_bodies[bi].0, self.fn_bodies[bi].1);
        // Structural cleanup has resolved edges but no source body to re-check.
        if self.drops.helpers.contains_key(&fid) || self.erased.generated.contains(&fid) { return false; }
        if self.owned.retired.contains(&fid) { return false; }
        let reqs = std::mem::take(&mut self.fn_bodies[bi].2);
        let ens = std::mem::take(&mut self.fn_bodies[bi].3);
        let body = std::mem::take(&mut self.fn_bodies[bi].4);
        let fi = fid.0 as usize;
        let (recv, recv_enum, old_ret, ret_inferred, has_exp_errs, decl_eff, sig_span) = {
            let s = &self.fns[fi];
            (s.recv, s.recv_enum, s.ret, s.ret_inferred, s.errs_explicit.is_some(), s.declared_effects, s.span)
        };
        let (prev_mono, prev_inst) = (self.mono_depth, self.cur_inst_span);
        self.mono_depth = u32::from(self.fn_mono_depth.get(&fid).copied().unwrap_or(0));
        self.cur_inst_span = self.fn_inst_span.get(&fid).copied();
        if !report { self.eff_callees[fi].clear(); }
        else if !self.len_sites.is_empty() { self.len_sites.remove(&fi); }
        ctx.reset(Some(fid), mi, recv, report);
        ctx.recv_enum = recv_enum;
        ctx.declares_mem = decl_eff.0 & Effects::MEM.0 != 0;
        if !self.fns[fi].defaults.is_empty() { self.check_fn_defaults(arena, fi, report); }
        if let Some(sid) = recv { let t = self.types.intern(Ty::Struct(sid)); let pt = self.types.ptr(false, t); ctx.bind("self", pt, BindingKind::Receiver); }
        else if let Some(eid) = recv_enum { let t = self.types.intern(Ty::Enum(eid)); let pt = self.types.ptr(false, t); ctx.bind("self", pt, BindingKind::Receiver); }
        let nparams = self.fns[fi].params.len();
        for pi in 0..nparams {
            let (pt, uf) = (self.fns[fi].params[pi].1, self.fns[fi].params[pi].2);
            let param = if report && self.cur_inst_span.is_some() { BindingKind::MonoParam(pi) } else { BindingKind::Local };
            let kind = self.closure_bounds.inferred.get(&(fid, pi)).copied().map_or(param, |src| BindingKind::Closure(src, None));
            ctx.bind(&self.fns[fi].params[pi].0, pt, kind);
            if uf && let Some((s, _)) = self.types.source_record(pt) {
                ctx.withs.push(WithBinding::new(self.fns[fi].params[pi].0.clone(), s, pt, kind));
            }
        }
        // Interface coercion can diagnose the result before the final check.
        ctx.function_result_stmt = body.last().copied();
        if !self.fn_type_subst.is_empty() && let Some(s) = self.fn_type_subst.get(&fid) {
            ctx.type_subst.clone_from(s);
        }
        if !self.fn_captures.is_empty() && let Some(cs) = self.fn_captures.get(&fid) {
            ctx.captures.clone_from(cs);
        }
        ctx.scopes.watch_returns = ctx.report && !ens.is_empty();
        for &r in &reqs { self.check_cond(arena, ctx, r, None, None); }

        let before = self.diags.items.len();
        ctx.in_inf_ret_tail = ret_inferred;
        if !self.closure_bounds.bad_returns.is_empty() { self.bind_callback_tail(arena, fid, &body); }
        let tail_ty = self.check_block(arena, ctx, &body, (!ret_inferred && old_ret != self.types.void).then_some(old_ret));
        ctx.in_inf_ret_tail = false;
        self.closure_return(arena, ctx, tail_ty, &body, None);
        if ret_inferred {
            if !report && !ctx.value_return && tail_ty == self.types.void { self.callbacks.observe_tail(fi, arena, &body); }
            if tail_ty != self.types.void && tail_ty != self.types.error {
                let sp = body.last().map_or(sig_span, |&s| arena.get_stmt(s).1);
                self.merge_inferred_ret(ctx, tail_ty, body.last().copied(), arena, sp);
            }
            if let Some(rt) = ctx.inferred_ret && rt != self.types.error { self.fns[fi].ret = rt; }
        } else if old_ret != self.types.void && tail_ty != self.types.void && let Some(&last) = body.last() {
            let span = arena.get_stmt(last).1;
            self.check_tail_compat_at(arena, ctx, &body, (tail_ty, old_ret), span, CompatSite::FunctionResult);
        }
        let ret = self.fns[fi].ret;
        // Infer before diagnosing an empty return, even if it precedes the first value.
        if let Some(span) = ctx.empty_return && ret != self.types.void && ret != self.types.error && self.diags.items.len() == before {
            self.diags.error("E116", span, format!("missing return value of type '{}'", self.types.display(ret)));
        }
        // A partial match may default to zero only if that will not fabricate an owner.
        // A void tail must always transfer control instead of falling through.
        if report && ret != self.types.void && ret != self.types.error && self.diags.items.len() == before
            && !self.block_exits(arena, &body, tail_ty != self.types.void)
            && (tail_ty == self.types.void || self.requires_value(ret, true) || self.zero_closes(ret, &mut Vec::new()))
            && (ret_inferred || !self.function_result_exits(arena, &body))
        {
            self.missing_result(arena, fi, sig_span, &body, tail_ty != self.types.void);
        }

        self.check_ens(arena, ctx, &ens, ret);

        (self.fn_bodies[bi].2, self.fn_bodies[bi].3, self.fn_bodies[bi].4) = (reqs, ens, body);
        self.mono_depth = prev_mono;
        self.cur_inst_span = prev_inst;
        self.check_entry_drops(arena, ctx, fi);
        self.set_fn_effects(fi, ctx.used_effects, ctx.type_effects);
        (self.fns[fi].has_trust, self.fns[fi].has_arena_trust, self.fns[fi].trust_blocks) = (ctx.trust_blocks > 0, ctx.has_arena_trust, ctx.trust_blocks);
        self.fns[fi].sole_write = ctx.sole_write;
        let mut changed = self.fns[fi].ret != old_ret;
        if !has_exp_errs {
            if !ctx.raised_errs.is_empty() { self.fns[fi].fallible = true; }
            if self.fns[fi].errs != ctx.raised_errs {
                self.fns[fi].errs = std::mem::take(&mut ctx.raised_errs);
                changed = true;
            }
        } else if report {
            self.report_missing_errors(ctx, fid, sig_span);
        }

        changed
    }

    pub(super) fn check_block(&mut self, arena: &Arena, ctx: &mut FnCtx, stmts: &[StmtId], tail_exp: Option<TyId>) -> TyId {
        let (saved_withs, saved_inf, saved_mode) = (ctx.withs.len(), ctx.in_inf_ret_tail, ctx.tail_mode);
        let mut last = self.types.void;
        for (i, &sid) in stmts.iter().enumerate() {
            let is_t = i + 1 == stmts.len();
            ctx.in_inf_ret_tail = saved_inf && is_t;
            ctx.tail_mode = if !is_t { MODE_VAL } else if tail_exp.is_none() { saved_mode | super::expr::MODE_PEER } else { saved_mode };
            let (before, errors) = (ctx.used_effects, self.diags.items.len());
            last = self.check_stmt(arena, ctx, sid, is_t.then_some(tail_exp).flatten(), &stmts[..i]);
            if self.diags.items.len() > errors && self.resolved_comptime_error(arena, sid) { last = self.types.error; break; }
            // A trust block masks mem on exit. Preserve its first resolved requirement for package grants.
            if ctx.in_trust && ctx.report && !ctx.in_probe && ctx.used_effects.diff(before).0 & Effects::MEM.0 != 0
                && !self.modules[ctx.module].is_std
            {
                self.trusted_mem.entry(ctx.module).or_insert_with(|| arena.get_stmt(sid).1);
            }
            if is_t && (saved_inf || tail_exp.is_some() || ctx.discard_tail) && matches!(self.types.get(last), Ty::Closure { .. }) {
                self.closure_tail(arena, ctx, sid, last, tail_exp.is_none());
            }
        }
        ctx.withs.truncate(saved_withs); (ctx.in_inf_ret_tail, ctx.tail_mode) = (saved_inf, saved_mode);
        last
    }

    // Check breaks during the normal walk, including guards and expressions.
    pub(super) fn check_loop_body(&mut self, arena: &Arena, ctx: &mut FnCtx, filter: Option<ExprId>, invs: &[ExprId], body: &[StmtId]) -> bool {
        for &e in filter.iter().chain(invs) { self.check_cond(arena, ctx, e, None, None); }
        let outer = std::mem::take(&mut self.loop_break);
        ctx.loop_depth += 1;
        self.check_block(arena, ctx, body, None);
        ctx.loop_depth -= 1;
        ctx.pop_scope();
        std::mem::replace(&mut self.loop_break, outer)
    }

    fn loop_exit_error(&mut self, ctx: &FnCtx, span: Span, is_break: bool) {
        let kw = if is_break { "break" } else { "continue" };
        if ctx.in_defer {
            self.diags.error("E116", span, format!("'{kw}' cannot exit a 'defer' block (move the exit outside 'defer')"));
        } else {
            self.diags.error("E119", span, format!("'{kw}' requires an enclosing loop"));
        }
    }

    fn check_stmt(&mut self, arena: &Arena, ctx: &mut FnCtx, sid: StmtId, tail_exp: Option<TyId>, prior: &[StmtId]) -> TyId {
        let (st, span) = arena.get_stmt(sid);
        if ctx.tail_mode & MODE_CAUGHT != 0 && !matches!(st, Stmt::Expr(_) | Stmt::If { .. } | Stmt::Match { .. } | Stmt::Trust { .. }) { ctx.tail_mode &= !MODE_CAUGHT; }
        match st {
            Stmt::Expr(e) => {
                let discard = ctx.discard_tail || (tail_exp.is_none() && !ctx.in_inf_ret_tail);
                let m = if discard { MODE_STMT | (ctx.tail_mode & MODE_CAUGHT) } else { ctx.tail_mode };
                ctx.pending_recursive_call = None;
                let t = self.check_expr_inner(arena, ctx, *e, tail_exp, m);
                // Let a concrete peer seed inference without changing the call's type.
                if !discard && t == self.types.void && ctx.pending_recursive_call == Some(*e) { return self.types.error; }
                let Some(exp) = tail_exp.filter(|_| t != self.types.void && t != self.types.error) else { return t };
                let inner = self.types.unwrap_opts(exp);
                if self.types.is_iface(inner) && t != exp && t != inner
                    && !self.inferred_optional_tail(arena, *e, m, exp, t) {
                    let site = if ctx.function_result_stmt == Some(sid) {
                        CompatSite::FunctionResult
                    } else { CompatSite::Expr };
                    self.check_compat_site(arena, ctx, *e, (t, exp), span, site);
                    return inner;
                }
                if !self.types.can_widen(t, exp) && (self.fits_result(arena, *e, t, inner) || self.is_owner_view(t, exp)) { return inner; }
                return t;
            }
            Stmt::DeclVar { name, ty, value } => self.check_local_decl(arena, ctx, (sid, prior), name, ty.as_ref(), *value),
            Stmt::Assign { target, op, value } => self.check_assign(arena, ctx, *target, *op, *value, (sid, span, prior)),
            Stmt::IncDec { target, inc } => {
                let before = self.diags.items.len();
                let tt = self.check_expr(arena, ctx, *target, None);
                self.check_std_assignment(arena, ctx, *target, if *inc { AssignOp::Add } else { AssignOp::Sub }, None);
                if matches!(self.types.get(tt), Ty::Ptr { .. }) { ctx.used_effects = ctx.used_effects.union(Effects::MEM); }
                let atomic_err = ctx.report && self.is_private_atomic_global_place(arena, ctx, *target);
                if atomic_err { self.emit_e114(*target, span, "cannot reassign a private sync.Atomic global directly, use '.store(...)' or '.xchg(...)'".into()); }
                self.check_mutation(arena, ctx, *target, span);
                if ctx.report && !atomic_err && !self.is_const_lvalue(arena, ctx, *target) && !self.is_assignable_place(arena, *target) {
                    self.emit_e114(*target, arena.get_expr(*target).1, "cannot assign to non-place expression".into());
                }
                self.check_operands(ctx, &[tt], span, before, false);
            }
            Stmt::Return(val) => self.check_return_val(arena, ctx, *val, span),
            Stmt::Fail(tag) => self.check_fail(arena, ctx, sid, tag, span),
            Stmt::Guard { cond, action } => {
                self.check_cond(arena, ctx, *cond, None, None);
                match action {
                    GuardAction::Fail(tag) => self.check_fail(arena, ctx, sid, tag, span),
                    GuardAction::Return(v) => self.check_return_val(arena, ctx, *v, span),
                    GuardAction::Break | GuardAction::Continue if ctx.report && ctx.loop_depth == 0 => {
                        self.loop_exit_error(ctx, span, matches!(action, GuardAction::Break));
                    }
                    GuardAction::Break => self.loop_break = true,
                    GuardAction::Continue => {}
                }
            }
            Stmt::Break | Stmt::Continue => {
                let is_break = matches!(st, Stmt::Break);
                if is_break { self.loop_break = true; }
                if ctx.report && ctx.loop_depth == 0 { self.loop_exit_error(ctx, span, is_break); }
            }
            Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                let parts = IfParts { cond_bind, cond: *cond, then_body, elifs, else_body };
                let before = self.diags.items.len();
                let ty = self.check_if(arena, ctx, &parts, tail_exp, Some(sid));
                if ctx.report && let Some(&at) = arena.guard_exits.get(&sid) { self.check_guard_exit(arena, at, else_body, before); }
                return ty;
            }
            Stmt::While { bind, cond, invs, body } => {
                let ct = self.check_cond(arena, ctx, *cond, bind.as_deref(), None);
                ctx.push_scope();
                if let Some(bn) = bind {
                    let bt = self.types.unwrap_opt(ct).unwrap_or(ct);
                    ctx.define(bn, bt);
                    if ctx.report { self.stmt_var_ty.insert(sid, bt); }
                }
                let breaks = self.check_loop_body(arena, ctx, None, invs, body);
                if !breaks && matches!(arena.get_expr(*cond).0, Expr::Bool(true)) { self.forever_loops.insert(sid); }
            }
            Stmt::ForRange { var, start, end, filter, invs, body, .. } => {
                self.bind_range(arena, ctx, var, *start, *end);
                if ctx.report { self.stmt_var_ty.insert(sid, self.types.u64_); }
                self.check_loop_body(arena, ctx, *filter, invs, body);
            }
            Stmt::ForIter { .. } => self.check_for_iter(arena, ctx, sid, span),
            Stmt::Match { scrut, arms } => {
                let before = self.diags.items.len();
                let ty = self.check_match(arena, ctx, *scrut, arms, tail_exp, false);
                if ctx.report && let Some(&at) = arena.guard_exits.get(&sid) && let [arm] = arms.as_slice() {
                    self.check_guard_exit(arena, at, &arm.body, before);
                }
                return ty;
            }
            Stmt::Trust { is_arena, body } => return self.check_trust_block(arena, ctx, *is_arena, body, tail_exp),
            Stmt::Defer(body) => {
                let (saved_l, saved_d) = (ctx.loop_depth, ctx.in_defer);
                (ctx.loop_depth, ctx.in_defer) = (0, true);
                ctx.push_scope();
                self.check_block(arena, ctx, body, None);
                ctx.pop_scope();
                (ctx.loop_depth, ctx.in_defer) = (saved_l, saved_d);
            }
            Stmt::With(e) => {
                let et = self.check_expr(arena, ctx, *e, None);
                self.retire_local_fn(arena, ctx, *e);
                if let Some((s, is_ptr)) = self.types.source_record(et) {
                    let key = super::with_binding_key(s, sid);
                    let kind = if is_ptr { BindingKind::Local } else { BindingKind::WithVal };
                    ctx.bind(&key, et, kind);
                    if ctx.report { self.stmt_with_key.insert(sid, (key.clone(), s)); }
                    ctx.withs.push(WithBinding::new(key, s, et, kind));
                } else if ctx.report && et != self.types.error {
                    self.diags.error("E110", span, format!("'with' expects a struct or pointer to struct, got '{}'", self.types.display(et)));
                }
            }
            Stmt::UseBind { name, value } => {
                let vt = self.check_expr(arena, ctx, *value, None);
                ctx.define(name, vt);
                if ctx.report { self.stmt_var_ty.insert(sid, vt); }
                let inn = match *self.types.get(vt) { Ty::Ptr { inner, .. } => inner, _ => vt };
                if let Some(cf) = self.lookup_close_fn(arena, inn, span, ctx.report) {
                    if ctx.report {
                        if matches!(self.types.get(vt), Ty::Ptr { is_const: true, .. }) {
                            self.diags.error("E114", span, "'use' cannot close through a const pointer");
                        }
                        self.stmt_close.insert(sid, cf);
                    }
                    self.apply_close(ctx, cf, span, false);
                }
            }
            Stmt::Unpack { names, value, shadow } => self.check_unpack(arena, ctx, names, *value, *shadow, span),
        }
        self.types.void
    }

    fn check_assign(&mut self, arena: &Arena, ctx: &mut FnCtx, target: ExprId, op: AssignOp, value: ExprId, (sid, span, prior): (StmtId, Span, &[StmtId])) {
        if matches!(op, AssignOp::Div | AssignOp::Rem) { ctx.used_effects = ctx.used_effects.union(Effects::DIV); }
        let before = self.diags.items.len();
        let mut zero_local = false;
        let existing_ty = if let (Expr::Ident(name), _) = arena.get_expr(target) {
            if name == "_" {
                if op != AssignOp::Set && ctx.report {
                    self.emit_e114(target, arena.get_expr(target).1, "cannot assign to non-place expression".into());
                }
                self.check_expr_inner(arena, ctx, value, None, MODE_DISCARD);
                return;
            }
            if let Some((_, ty, kind)) = ctx.local(name) {
                zero_local = matches!(kind, BindingKind::Zero(_));
                if ctx.report { self.expr_res.insert(target, ExprRes::Local(name.clone())); }
                Some(*ty)
            } else if let Some((ci, t, is_s)) = ctx.lookup_capture(name) {
                if ctx.report { self.expr_res.insert(target, ExprRes::Capture(ci, is_s)); }
                Some(t)
            } else if let Some(im) = self.lookup_implicit_field(ctx, name) {
                let t = self.implicit_field_ty(im);
                self.check_implicit_field(ctx, im, t, target, arena.get_expr(target).1);
                if ctx.report { self.expr_res.insert(target, self.implicit_to_res(ctx, im)); }
                Some(t)
            } else if let Some(&gid) = self.global_map[ctx.module].get(name) {
                ctx.used_effects = ctx.used_effects.union(Effects::STATE);
                if ctx.report {
                    self.expr_res.insert(target, ExprRes::Global(gid));
                    if self.is_std_atomic_global(ctx.module, gid) {
                        self.diags.error("E114", span, "cannot reassign a private sync.Atomic global directly, use '.store(...)' or '.xchg(...)'");
                    }
                }
                Some(self.globals[gid.0 as usize].ty)
            } else if self.consts[ctx.module].contains_key(name) {
                if ctx.report { self.diags.error("E114", span, format!("cannot assign to constant '{name}'")); }
                self.check_expr(arena, ctx, value, None);
                return;
            } else if let Some(res) = self.check_assign_const_or_import(ctx, target, name, span) {
                match res { Ok(t) => Some(t), Err(()) => { self.check_expr(arena, ctx, value, None); return; } }
            } else {
                if op != AssignOp::Set {
                    if ctx.report { self.diags.error("E106", span, format!("cannot compound-assign undeclared '{name}'")); }
                    self.check_expr(arena, ctx, value, None);
                    return;
                }
                let vt = self.check_expr(arena, ctx, value, None);
                let vt = if vt == self.types.void { self.value_error(ctx, arena.get_expr(value).1) } else { vt };
                let kind = if matches!(arena.get_expr(value).0, Expr::Int(0)) { BindingKind::Zero(target) }
                    else { self.binding_kind(arena, ctx, value, vt) };
                ctx.bind(name, vt, kind);
                self.expr_ty[target.0 as usize] = vt;
                if ctx.report {
                    self.expr_res.insert(target, ExprRes::Local(name.clone()));
                    self.stmt_var_ty.insert(sid, vt);
                }
                return;
            }
        } else { Some(self.check_expr(arena, ctx, target, None)) };
        let Some(mut tt) = existing_ty else { return };
        let atomic_err = ctx.report && !matches!(arena.get_expr(target).0, Expr::Ident(_)) && self.is_private_atomic_global_place(arena, ctx, target);
        if atomic_err {
            self.emit_e114(target, span, "cannot reassign a private sync.Atomic global directly, use '.store(...)' or '.xchg(...)'".into());
        }
        self.expr_ty[target.0 as usize] = tt;
        self.check_std_assignment(arena, ctx, target, op, Some(value));
        self.check_ptr_assign(ctx, tt, op, span);
        self.check_mutation(arena, ctx, target, span);
        if ctx.report && !atomic_err && !matches!(arena.get_expr(target).0, Expr::Ident(_))
            && !self.is_const_lvalue(arena, ctx, target) && !self.is_assignable_place(arena, target)
        {
            self.emit_e114(target, arena.get_expr(target).1, "cannot assign to non-place expression".into());
        }
        if op == AssignOp::QQ && ctx.report && tt != self.types.error && !self.types.is_opt(tt) {
            self.diags.error("E116", span, "coalescing assignment '??=' requires an optional target");
        }
        let is_ptr_addsub = matches!(self.types.get(tt), Ty::Ptr { .. }) && matches!(op, AssignOp::Add | AssignOp::Sub);
        let may_refine = zero_local && tt == self.types.u64_ && matches!(op, AssignOp::Set | AssignOp::Add | AssignOp::Sub | AssignOp::Mul | AssignOp::Div);
        if may_refine && numeric::negative_integer_literal(arena, value)
            && self.refine_zero(arena, ctx, prior, target, value, self.types.i64_) { tt = self.types.i64_; }
        let mut rhs_exp = if is_ptr_addsub { self.types.u64_ } else if op == AssignOp::QQ { self.types.unwrap_opt(tt).unwrap_or(tt) } else { tt };
        let vt = if may_refine && tt == self.types.u64_ {
            let (vt, refined) = self.check_zero_rhs(arena, ctx, prior, target, value);
            (tt, rhs_exp) = (refined, refined);
            vt
        } else { self.check_expr(arena, ctx, value, Some(rhs_exp)) };
        if matches!(op, AssignOp::Shl | AssignOp::Shr) || is_ptr_addsub {
            let what = if is_ptr_addsub { "pointer offset" } else { "shift count" };
            self.integer_rhs(tt, vt, span, ctx.report, what);
        } else {
            self.closure_assignment(arena, ctx, Some(target), value, vt, rhs_exp);
            let first = self.diags.items.len();
            self.check_assignment_compat(arena, ctx, (op == AssignOp::Set).then_some(target), value, (vt, rhs_exp), span);
            if ctx.report { self.hint_receiver_field(arena, target, span, first); }
        }
        let allow_bool_bit = tt == self.types.bool_ && matches!(op, AssignOp::And | AssignOp::Or | AssignOp::Xor);
        if !matches!(op, AssignOp::Set | AssignOp::QQ) && !allow_bool_bit { self.check_operands(ctx, &[tt], span, before, false); }
    }

    fn check_return_val(&mut self, arena: &Arena, ctx: &mut FnCtx, val: Option<ExprId>, span: Span) {
        if self.post_return(ctx, span, "'return' cannot exit an 'ens' postcondition. Use a boolean expression") { return; }
        ctx.value_return |= val.is_some();
        if ctx.in_defer && ctx.report { self.diags.error("E116", span, "'return' is not allowed inside a 'defer' block"); }
        let Some(fid) = ctx.fn_id else { return };
        let (ret, ret_inferred) = (self.fns[fid.0 as usize].ret, self.fns[fid.0 as usize].ret_inferred);
        match val {
            Some(v) => {
                if let Some(&i) = self.closure_bounds.bad_returns.get(&fid) { self.bind_callback_value(arena, v, i); }
                let vt = self.check_expr(arena, ctx, v, (!ret_inferred).then_some(ret));
                self.closure_return(arena, ctx, vt, &[], Some(v));
                if ctx.scopes.watch_returns && (vt != self.types.void || !self.return_operand_exits(arena, v)) {
                    ctx.note_return();
                }
                if ret_inferred {
                    if ctx.report && vt == self.types.void && !self.expr_exits(arena, v, false) { ctx.empty_return.get_or_insert(span); }
                    if vt != self.types.error { self.merge_inferred_ret_expr(arena, ctx, vt, Some(v), arena.get_expr(v).1); }
                } else if vt != self.types.void || ret == vt || !self.return_operand_exits(arena, v) {
                    self.check_compat_site(arena, ctx, v, (vt, ret), arena.get_expr(v).1, CompatSite::FunctionResult);
                }
            }
            None => self.check_empty_return(ctx, span, ret, ret_inferred),
        }
    }

    pub(super) fn check_value_block(&mut self, arena: &Arena, id: ExprId, ty: TyId) {
        if !self.expr_exits(arena, id, true) && self.zero_closes(ty, &mut Vec::new()) {
            self.missing_owner_result(arena, id);
        }
    }

    pub(super) fn check_global_init(&mut self, arena: &Arena, ctx: &mut FnCtx, gi: usize, report: bool) -> bool {
        let Some(init) = self.globals[gi].init else { return false };
        let changed = self.check_global_value(arena, ctx, gi, init, report);
        if report { self.global_init_effects(arena, ctx, gi, init); }
        changed
    }

    fn check_global_value(&mut self, arena: &Arena, ctx: &mut FnCtx, gi: usize, init: ExprId, report: bool) -> bool {
        let (mi, inferred, gty, sp) = (self.globals[gi].module, self.global_inferred[gi], self.globals[gi].ty, self.globals[gi].span);
        ctx.reset(None, mi, None, report);
        if report {
            self.reset_global_calls(gi);
            ctx.effect_global = Some(gi);
        }
        let vt = self.check_expr(arena, ctx, init, (!inferred).then_some(gty));
        if inferred {
            // Preserve pending forward results instead of exposing the initial
            // uint placeholder as a concrete generic argument.
            if !report && vt != gty { self.globals[gi].ty = vt; return true; }
            if report && self.contains_void(vt) { self.value_error(ctx, sp); }
        } else { self.check_compat_expr(arena, ctx, init, vt, gty, sp); }
        false
    }

    fn global_init_effects(&mut self, arena: &Arena, ctx: &mut FnCtx, gi: usize, init: ExprId) {
        ctx.effect_global = Some(gi);
        self.global_projections(arena, ctx, init);
        ctx.effect_global = None;
        self.emit_global_init_effects(gi, ctx.used_effects, ctx.called_extern);
    }

    pub(super) fn global_init_effect_message(name: &str, effects: &str) -> String {
        format!("global '{name}' initializer performs disallowed effect(s): {effects}. Initialize the value in a function with the required effects, then pass it where needed")
    }
}
