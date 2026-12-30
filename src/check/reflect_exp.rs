use super::collect::Checker;
use super::reflect::{CtVal, ExpCtx, FieldBind, Member, depth0_ctrl, stmts_need_reflect};
use super::*;

mod branch;
mod expr;

const MAX_RF_NODES: u32 = 16384;
struct RfLim { left: u32, hit: bool }

fn set_bool(arena: &mut Arena, name: String, val: bool, span: Span) -> StmtId {
    let t = arena.expr(Expr::Ident(name), span);
    let v = arena.expr(Expr::Bool(val), span);
    arena.stmt(Stmt::Assign { target: t, op: AssignOp::Set, value: v }, span)
}

fn conditional(arena: &mut Arena, cond: ExprId, then_body: Vec<StmtId>, span: Span) -> StmtId {
    let stmt = Stmt::If { cond_bind: None, cond, then_body, elifs: Vec::new(), else_body: Vec::new() };
    arena.stmt(stmt, span)
}

fn wrap_scope(arena: &mut Arena, body: Vec<StmtId>, span: Span) -> StmtId {
    let z = arena.expr(Expr::Int(0), span);
    arena.stmt(Stmt::Match { scrut: z, arms: vec![MatchArm { pat: Pattern::Wild, body, span }] }, span)
}

fn block_diverges(arena: &Arena, body: &[StmtId]) -> bool {
    body.last()
        .is_some_and(|&s| matches!(arena.get_stmt(s).0, Stmt::Break | Stmt::Continue | Stmt::Return(_) | Stmt::Fail(_)))
}

fn comptime_call(arena: &Arena, id: ExprId) -> bool {
    let Expr::Call { callee, type_args, .. } = arena.get_expr(id).0 else { return false };
    type_args.is_empty() && matches!(arena.get_expr(*callee).0, Expr::Ident(n) if n == "comptime_error")
}

fn is_comptime_err_stmt(arena: &Arena, sid: StmtId, ec: &ExpCtx) -> bool {
    if ec.ce_shadowed
        || ec.in_scope("comptime_error")
        || ec.find_field("comptime_error").is_some()
        || ec.find_idx("comptime_error").is_some()
    {
        return false;
    }
    match arena.get_stmt(sid).0 {
        Stmt::Expr(e) => comptime_call(arena, *e),
        Stmt::Match { arms, .. } if arms.len() == 1 && matches!(arms[0].pat, Pattern::Wild) =>
            block_stops_comptime(arena, &arms[0].body, ec),
        _ => false,
    }
}

fn block_stops_comptime(arena: &Arena, body: &[StmtId], ec: &ExpCtx) -> bool {
    let Some((&last, prefix)) = body.split_last() else { return false };
    if !is_comptime_err_stmt(arena, last, ec) { return false; }
    // The caller sees only the enclosing scope, both before and after branch expansion.
    !prefix.iter().any(|&sid| match arena.get_stmt(sid).0 {
        Stmt::Assign { target, op: AssignOp::Set, .. } =>
            matches!(arena.get_expr(*target).0, Expr::Ident(n) if n == "comptime_error"),
        Stmt::DeclVar { name, .. } | Stmt::UseBind { name, .. } => name == "comptime_error",
        Stmt::Unpack { names, .. } => names.iter().any(|n| n == "comptime_error"),
        Stmt::With(_) => true,
        _ => false,
    })
}

impl Checker<'_> {
    // A selected branch can be wrapped in a single wildcard arm. Never cross a runtime choice.
    pub(super) fn resolved_comptime_error(&self, arena: &Arena, sid: StmtId) -> bool {
        if arena.deferred_comptime.is_empty() { return false; }
        let arms = match arena.get_stmt(sid).0 {
            Stmt::Expr(e) | Stmt::Assign { op: AssignOp::Set, value: e, .. }
            | Stmt::DeclVar { value: Some(e), .. } | Stmt::UseBind { value: e, .. }
            | Stmt::Unpack { value: e, .. } => match arena.get_expr(*e).0 {
                Expr::MatchExpr { arms, .. } => arms,
                _ => return arena.deferred_comptime.contains(e)
                    && matches!(self.expr_res.get(e), Some(ExprRes::Builtin(Builtin::ComptimeError))),
            },
            Stmt::Match { arms, .. } => arms,
            _ => return false,
        };
        arms.len() == 1 && matches!(arms[0].pat, Pattern::Wild)
            && arms[0].body.iter().any(|&s| self.resolved_comptime_error(arena, s))
    }

    fn rf_tick(&mut self, lim: &mut RfLim, span: Span) -> bool {
        if lim.hit { return false; }
        if lim.left == 0 {
            lim.hit = true;
            self.diags.error("E020", span, "compile-time reflection expansion limit exceeded");
            return false;
        }
        lim.left -= 1;
        true
    }

    pub(super) fn maybe_expand_reflect(&mut self, arena: &mut Arena, fi: usize) {
        if !self.expanded_reflect.insert(fi) { return; }
        let (fid, mi) = (self.fn_bodies[fi].0, self.fn_bodies[fi].1);
        if self.drops.helpers.contains_key(&fid) { return; }
        // Ordinary fields such as node.kind must not cause a copy of the entire function.
        let subst = self.fn_type_subst.get(&fid).cloned().unwrap_or_default();
        let is_type = |base| self.is_const_type_node(arena, mi, base, &subst);
        if !stmts_need_reflect(arena, &self.fn_bodies[fi].4, &is_type) { return; }
        let body = std::mem::take(&mut self.fn_bodies[fi].4);
        let mut scope = Vec::new();
        if self.fns[fid.0 as usize].recv.is_some() || self.fns[fid.0 as usize].recv_enum.is_some() {
            scope.push("self".into());
        }
        let mut ce_shadowed = self.comptime_err_shadowed(fid, mi, &subst);
        for (pn, _, use_fields) in &self.fns[fid.0 as usize].params {
            ce_shadowed |= *use_fields;
            scope.push(pn.clone());
        }
        if let Some(cs) = self.fn_captures.get(&fid) {
            for (cn, _, _) in cs {
                scope.push(cn.to_string());
            }
        }
        let mut ec = ExpCtx { mi, subst: &subst, scope, fenv: Vec::new(), brk_flag: None, gen_id: 0, ce_shadowed };
        let mut lim = RfLim { left: MAX_RF_NODES, hit: false };
        let expanded = self.rf_expand_stmts(arena, &body, &mut ec, &mut lim);
        self.fn_bodies[fi].4 = if lim.hit { Vec::new() } else { expanded };
        self.expr_ty.resize(arena.exprs.len(), super::fx::NO_TY);
        self.expr_has_err.resize(arena.exprs.len(), false);
    }

    fn rf_expand_stmts(
        &mut self,
        arena: &mut Arena,
        stmts: &[StmtId],
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> Vec<StmtId> {
        if lim.hit {
            return Vec::new();
        }
        let mark = ec.scope.len();
        let saved_ce = ec.ce_shadowed;
        let mut out = Vec::with_capacity(stmts.len());
        for &sid in stmts {
            if lim.hit || self.rf_expand_stmt(arena, sid, ec, lim, &mut out) { break; }
        }
        ec.scope.truncate(mark);
        ec.ce_shadowed = saved_ce;
        out
    }

    fn rf_expand_stmt(
        &mut self,
        arena: &mut Arena,
        sid: StmtId,
        ec: &mut ExpCtx,
        lim: &mut RfLim,
        out: &mut Vec<StmtId>,
    ) -> bool {
        let (st, span) = (arena.get_stmt(sid).0.clone(), arena.get_stmt(sid).1);
        let payload = arena.fail_payloads.get(&sid).copied().map(|e| self.rf_expand_expr(arena, e, ec, lim));
        if !self.rf_tick(lim, span) { return true; }
        match st {
            Stmt::ForIter { idx_var, var, iter, filter, invs, body } => {
                if let Expr::Field { base, name } = arena.get_expr(iter).0.clone()
                    && matches!(name.as_str(), "fields" | "variants")
                    && let Some(tty) = self.rf_eval_type(arena, base, ec, true)
                {
                    if tty == self.types.error
                        || name == "fields" && !self.require_value_layout(tty, arena.get_expr(iter).1, true)
                    {
                        return false;
                    }
                    let count = match *self.types.get(tty) {
                        Ty::Struct(s) if name == "fields" && self.types.source_record(tty).is_some() => {
                            let sid = s.0 as usize;
                            if self.types.structs[sid].fields.is_empty() {
                                self.step_mono_types_from(arena, 0, 0, false);
                            }
                            self.types.structs[sid].fields.len()
                        }
                        Ty::Enum(e) if name == "variants" => {
                            let eid = e.0 as usize;
                            if self.types.enums[eid].variants.is_empty() {
                                self.step_mono_types_from(arena, 0, 0, false);
                            }
                            self.types.enums[eid].variants.len()
                        }
                        _ => 0,
                    };
                    let (has_brk, has_cont) = depth0_ctrl(arena, &body);
                    let need_iter_loop = has_cont || !invs.is_empty();
                    let brk_nm = (has_brk && need_iter_loop).then(|| ec.fresh("__rfb$"));
                    if let Some(bn) = &brk_nm { out.push(set_bool(arena, bn.clone(), false, span)); }
                    if count == 0 && !invs.is_empty() {
                        let invs2: Vec<ExprId> = invs.iter().map(|&e| self.rf_expand_expr(arena, e, ec, lim)).collect();
                        let cf = arena.expr(Expr::Bool(false), span);
                        let wf = arena.expr(Expr::Bool(false), span);
                        let wh = arena.stmt(Stmt::While { bind: None, cond: wf, invs: invs2, body: Vec::new() }, span);
                        out.push(conditional(arena, cf, vec![wh], span));
                    }
                    let saved_brk = std::mem::replace(&mut ec.brk_flag, brk_nm.clone());
                    let mut iters = Vec::new();
                    for fi in 0..count {
                        if !self.rf_tick(lim, span) { break; }
                        let (fname, member, is_pub) = match *self.types.get(tty) {
                            Ty::Struct(s) => {
                                let f = &self.types.structs[s.0 as usize].fields[fi];
                                let is_pub = self.tuple_sid(tty).is_some() || (!f.name.starts_with('_') && !self.pkg_fields.contains(&(s, fi)));
                                (f.name.clone(), Member::Field { ty: f.ty, offset: f.offset }, is_pub)
                            }
                            Ty::Enum(e) => {
                                let v = &self.types.enums[e.0 as usize].variants[fi];
                                (v.name.clone(), Member::Variant { ty: tty, fields: v.fields.len() as u64 }, false)
                            }
                            _ => unreachable!(),
                        };
                        ec.fenv.push(FieldBind {
                            var: var.clone(),
                            idx_var: idx_var.clone(),
                            fname,
                            member,
                            is_pub,
                            fidx: fi as u64,
                            scope_len: ec.scope.len(),
                        });
                        let invs2: Vec<ExprId> = invs.iter().map(|&e| self.rf_expand_expr(arena, e, ec, lim)).collect();
                        let (mut skip, mut rt_flt) = (false, None);
                        if let Some(fl) = filter {
                            match self.rf_eval_ct(arena, fl, ec) {
                                Some((CtVal::Bool(false), true)) => skip = true,
                                Some((CtVal::Bool(true), true)) => {}
                                _ => rt_flt = Some(self.rf_expand_expr(arena, fl, ec, lim)),
                            }
                        }
                        if !skip || !invs2.is_empty() {
                            let mut eb = if skip { Vec::new() } else { self.rf_expand_stmts(arena, &body, ec, lim) };
                            if lim.hit { ec.fenv.pop(); break; }
                            let mut wrapped = if need_iter_loop {
                                let cn = ec.fresh("__rfc$");
                                let set_t = set_bool(arena, cn.clone(), true, span);
                                let set_f = set_bool(arena, cn.clone(), false, span);
                                let mut wb = Vec::with_capacity(eb.len() + 1);
                                wb.push(set_f);
                                if let Some(fl) = rt_flt.take() {
                                    wb.push(conditional(arena, fl, eb, span));
                                } else { wb.append(&mut eb); }
                                let cc = arena.expr(Expr::Ident(cn), span);
                                let wh = arena.stmt(Stmt::While { bind: None, cond: cc, invs: invs2, body: wb }, span);
                                vec![set_t, wh]
                            } else if let Some(fl) = rt_flt.take() {
                                vec![conditional(arena, fl, eb, span)]
                            } else {
                                vec![wrap_scope(arena, eb, span)]
                            };
                            if let Some(bn) = &brk_nm {
                                let bi = arena.expr(Expr::Ident(bn.clone()), span);
                                let nc = arena.expr(Expr::Unary { op: UnOp::Not, inner: bi }, span);
                                wrapped = vec![conditional(arena, nc, wrapped, span)];
                            }
                            iters.extend(wrapped);
                        }
                        ec.fenv.pop();
                    }
                    ec.brk_flag = saved_brk;
                    if lim.hit { return true; }
                    if has_brk && !need_iter_loop && !iters.is_empty() {
                        iters.push(arena.stmt(Stmt::Break, span));
                        let cond = arena.expr(Expr::Bool(true), span);
                        out.push(arena.stmt(Stmt::While { bind: None, cond, invs: Vec::new(), body: iters }, span));
                    } else { out.extend(iters); }
                    return false;
                }
                let iter2 = self.rf_expand_expr(arena, iter, ec, lim);
                let mark = ec.scope.len();
                if let Some(iv) = &idx_var { ec.scope.push(iv.clone()); }
                ec.scope.push(var.clone());
                let f2 = filter.map(|e| self.rf_expand_expr(arena, e, ec, lim));
                let saved_brk = ec.brk_flag.take();
                let invs2 = invs.iter().map(|&e| self.rf_expand_expr(arena, e, ec, lim)).collect();
                let b2 = self.rf_expand_stmts(arena, &body, ec, lim);
                ec.brk_flag = saved_brk;
                ec.scope.truncate(mark);
                out.push(
                    arena.stmt(Stmt::ForIter { idx_var, var, iter: iter2, filter: f2, invs: invs2, body: b2 }, span),
                );
            }
            Stmt::If { cond_bind, cond, then_body, elifs, else_body } => {
                let guard = arena.guard_exits.get(&sid).copied();
                let (live, fallback) = self.rf_simplify_if(arena, (cond_bind, cond, then_body), elifs, else_body, ec);
                let Some((first, elifs)) = self.rf_expand_branches(arena, live, ec, lim) else {
                    if !fallback.is_empty() {
                        let eb = self.rf_expand_stmts(arena, &fallback, ec, lim);
                        if !eb.is_empty() || guard.is_some() {
                            let stop = block_stops_comptime(arena, &eb, ec);
                            let expanded = wrap_scope(arena, eb, span);
                            if let Some(at) = guard { arena.guard_exits.insert(expanded, at); }
                            out.push(expanded);
                            if stop { return true; }
                        }
                    }
                    return false;
                };
                let (cond_bind, cond, then_body) = first;
                let else_body = self.rf_expand_stmts(arena, &fallback, ec, lim);
                let expanded = arena.stmt(Stmt::If { cond_bind, cond, then_body, elifs, else_body }, span);
                if let Some(at) = guard { arena.guard_exits.insert(expanded, at); }
                out.push(expanded);
            }
            Stmt::Match { scrut, arms } => {
                let guard = arena.guard_exits.get(&sid).copied();
                if guard.is_none() && let Some((cv, true)) = self.rf_eval_ct(arena, scrut, ec)
                    && let Some(arm_body) = self.rf_prune_match(ec.mi, &cv, &arms)
                {
                    if !arm_body.is_empty() {
                        let eb = self.rf_expand_stmts(arena, &arm_body, ec, lim);
                        if !eb.is_empty() {
                            let stop = block_stops_comptime(arena, &eb, ec);
                            out.push(wrap_scope(arena, eb, span));
                            if stop { return true; }
                        }
                    }
                    return false;
                }
                let scrut = self.rf_expand_expr(arena, scrut, ec, lim);
                let arms = self.rf_expand_arms(arena, arms, ec, lim);
                let expanded = arena.stmt(Stmt::Match { scrut, arms }, span);
                if let Some(at) = guard { arena.guard_exits.insert(expanded, at); }
                out.push(expanded);
            }
            Stmt::Break if ec.brk_flag.is_some() => {
                let bn = ec.brk_flag.clone().unwrap();
                out.push(set_bool(arena, bn, true, span));
                out.push(arena.stmt(Stmt::Break, span));
            }
            Stmt::Guard { cond, action: GuardAction::Break } if ec.brk_flag.is_some() => {
                let bn = ec.brk_flag.clone().unwrap();
                let c2 = self.rf_expand_expr(arena, cond, ec, lim);
                let nc = arena.expr(Expr::Unary { op: UnOp::Not, inner: c2 }, span);
                let set_b = set_bool(arena, bn, true, span);
                let brk = arena.stmt(Stmt::Break, span);
                out.push(conditional(arena, nc, vec![set_b, brk], span));
            }
            Stmt::Assign { target, op, value } => {
                if op == AssignOp::Set && let Some(eb) = self.rf_try_diverge_expr(arena, value, ec, lim) {
                    out.push(wrap_scope(arena, eb, span));
                    return true;
                }
                let v2 = self.rf_expand_expr(arena, value, ec, lim);
                let t2 = self.rf_expand_expr(arena, target, ec, lim);
                if op == AssignOp::Set
                    && let Expr::Ident(n) = arena.get_expr(t2).0.clone()
                    && !ec.in_scope(&n)
                {
                    ec.scope.push(n);
                }
                out.push(arena.stmt(Stmt::Assign { target: t2, op, value: v2 }, span));
            }
            Stmt::IncDec { target, inc } => {
                let t2 = self.rf_expand_expr(arena, target, ec, lim);
                out.push(arena.stmt(Stmt::IncDec { target: t2, inc }, span));
            }
            Stmt::DeclVar { name, ty, value } => {
                if let Some(v) = value && let Some(eb) = self.rf_try_diverge_expr(arena, v, ec, lim) {
                    out.push(wrap_scope(arena, eb, span));
                    return true;
                }
                let ty2 = ty.map(|t| self.rf_expand_te(&t, ec));
                let v2 = value.map(|e| self.rf_expand_expr(arena, e, ec, lim));
                ec.scope.push(name.clone());
                out.push(arena.stmt(Stmt::DeclVar { name, ty: ty2, value: v2 }, span));
            }
            Stmt::Expr(e) => {
                if let Some(eb) = self.rf_try_diverge_expr(arena, e, ec, lim) {
                    out.push(wrap_scope(arena, eb, span));
                    return true;
                }
                let e2 = self.rf_expand_expr(arena, e, ec, lim);
                let nsid = arena.stmt(Stmt::Expr(e2), span);
                out.push(nsid);
                if is_comptime_err_stmt(arena, nsid, ec) { return true; }
                if ec.ce_shadowed && comptime_call(arena, e2) { arena.deferred_comptime.insert(e2); }
            }
            Stmt::Return(v) => {
                let v2 = v.map(|e| self.rf_expand_expr(arena, e, ec, lim));
                out.push(arena.stmt(Stmt::Return(v2), span));
            }
            Stmt::Fail(tag) => {
                let n = arena.stmt(Stmt::Fail(tag), span);
                if let Some(e) = payload {
                    arena.fail_payloads.insert(n, e);
                }
                out.push(n);
            }
            Stmt::Guard { cond, action } => {
                let c2 = self.rf_expand_expr(arena, cond, ec, lim);
                let a2 = match action {
                    GuardAction::Return(v) => GuardAction::Return(v.map(|e| self.rf_expand_expr(arena, e, ec, lim))),
                    x => x,
                };
                let n = arena.stmt(Stmt::Guard { cond: c2, action: a2 }, span);
                if let Some(e) = payload {
                    arena.fail_payloads.insert(n, e);
                }
                out.push(n);
            }
            Stmt::Break => out.push(arena.stmt(Stmt::Break, span)),
            Stmt::Continue => out.push(arena.stmt(Stmt::Continue, span)),
            Stmt::While { bind, cond, invs, body } => {
                let c2 = self.rf_expand_expr(arena, cond, ec, lim);
                let invs2 = invs.iter().map(|&e| self.rf_expand_expr(arena, e, ec, lim)).collect();
                let saved_brk = ec.brk_flag.take();
                let b2 = self.rf_expand_bound_block(arena, &bind, &body, ec, lim);
                ec.brk_flag = saved_brk;
                out.push(arena.stmt(Stmt::While { bind, cond: c2, invs: invs2, body: b2 }, span));
            }
            Stmt::ForRange { var, start, end, inclusive, filter, invs, body } => {
                let s2 = self.rf_expand_expr(arena, start, ec, lim);
                let e2 = self.rf_expand_expr(arena, end, ec, lim);
                let mark = ec.scope.len(); ec.scope.push(var.clone());
                let filter = filter.map(|e| self.rf_expand_expr(arena, e, ec, lim));
                let saved_brk = ec.brk_flag.take();
                let invs2 = invs.iter().map(|&e| self.rf_expand_expr(arena, e, ec, lim)).collect();
                let b2 = self.rf_expand_stmts(arena, &body, ec, lim);
                ec.brk_flag = saved_brk; ec.scope.truncate(mark);
                out.push(arena.stmt(Stmt::ForRange {
                    var, start: s2, end: e2, inclusive, filter, invs: invs2, body: b2,
                }, span));
            }
            Stmt::Defer(b) => {
                let saved = ec.brk_flag.take();
                let b2 = self.rf_expand_stmts(arena, &b, ec, lim);
                ec.brk_flag = saved;
                out.push(arena.stmt(Stmt::Defer(b2), span));
            }
            Stmt::Trust { is_arena, body } => {
                let b2 = self.rf_expand_stmts(arena, &body, ec, lim);
                out.push(arena.stmt(Stmt::Trust { is_arena, body: b2 }, span));
            }
            Stmt::With(e) => {
                let e2 = self.rf_expand_expr(arena, e, ec, lim);
                // Only the checker can tell whether this record supplies a callable field.
                ec.ce_shadowed = true;
                out.push(arena.stmt(Stmt::With(e2), span));
            }
            Stmt::UseBind { name, value } => {
                let v2 = self.rf_expand_expr(arena, value, ec, lim);
                ec.scope.push(name.clone());
                out.push(arena.stmt(Stmt::UseBind { name, value: v2 }, span));
            }
            Stmt::Unpack { names, value, shadow } => {
                let v2 = self.rf_expand_expr(arena, value, ec, lim);
                for n in &names {
                    ec.scope.push(n.clone());
                }
                out.push(arena.stmt(Stmt::Unpack { names, value: v2, shadow }, span));
            }
        }
        false
    }
}
