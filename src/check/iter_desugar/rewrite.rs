//! Apply queued loop and vector rewrites after type checking has selected their owners.
use super::*;

fn is_temp_container(arena: &Arena, id: ExprId) -> bool {
    let mut cur = id;
    while let Expr::Try(e) | Expr::Cast { inner: e, .. } = arena.get_expr(cur).0 { cur = *e; }
    matches!(arena.get_expr(cur).0,
        Expr::Call { .. } | Expr::ArrayLit(_) | Expr::StructLit { .. } | Expr::FStr(_)
        | Expr::IfExpr { .. } | Expr::MatchExpr { .. } | Expr::Trust { .. }
        | Expr::Catch { .. } | Expr::Coalesce { .. })
}

fn scope_loop(arena: &mut Arena, sid: StmtId, body: Vec<StmtId>, span: Span) {
    let scrut = arena.expr(Expr::Int(0), span);
    let arms = vec![MatchArm { pat: Pattern::Wild, body, span }];
    arena.stmts[sid.0 as usize].0 = Stmt::Match { scrut, arms };
}

// A failed acquisition breaks before the assignment. Only success arms the
// owner's cleanup, and the original named fallback is read only on failure.
fn bind_fallback(a: &mut Arena, id: ExprId, field: Option<ExprId>, fallback: ExprId, name: String, span: Span) {
    let exit = a.stmt(Stmt::Break, span);
    let init = match a.get_expr(id).0.clone() {
        Expr::Catch { inner, mut arms, propagate } => {
            arms[0].body = vec![exit];
            Expr::Catch { inner, arms, propagate }
        }
        Expr::Coalesce { lhs, .. } => {
            let v = a.expr(Expr::Ident("$v".into()), span);
            let then_body = vec![a.stmt(Stmt::Expr(v), span)];
            Expr::IfExpr { cond_bind: Some("$v".into()), cond: lhs, then_body, elifs: vec![], else_body: vec![exit] }
        }
        _ => unreachable!(),
    };
    let init = a.expr(init, span);
    let mut body = Vec::with_capacity(3);
    let owner = bind_local(a, &mut body, name, init, span);
    let mut setup = Vec::with_capacity(3);
    let flag = format!("__acquired${}", id.0);
    let no = a.expr(Expr::Bool(false), span);
    let ready = bind_local(a, &mut setup, flag.clone(), no, span);
    let yes = a.expr(Expr::Bool(true), span);
    bind_local(a, &mut body, flag, yes, span);
    // Both exits break so a by-value argument is consumed exactly once.
    body.push(a.stmt(Stmt::Break, span));
    let cond = a.expr(Expr::Bool(true), span);
    setup.push(a.stmt(Stmt::While { bind: None, cond, invs: vec![], body }, span));
    setup.push(a.stmt(Stmt::Expr(ready), span));
    let arms = vec![MatchArm { pat: Pattern::Wild, body: setup, span }];
    let scrut = a.expr(Expr::Int(0), span);
    let cond = a.expr(Expr::MatchExpr { scrut, arms }, span);
    let mut project = |base| {
        let value = if let Some(p) = field && let Expr::Field { name, .. } = a.get_expr(p).0 {
            a.expr(Expr::Field { base, name: name.clone() }, a.get_expr(p).1)
        } else { base };
        vec![a.stmt(Stmt::Expr(value), span)]
    };
    let then_body = project(owner);
    let else_body = project(fallback);
    a.exprs[field.unwrap_or(id).0 as usize].0 =
        Expr::IfExpr { cond_bind: None, cond, then_body, elifs: vec![], else_body };
}

fn bind_iter_owner(arena: &mut Arena, scope: &mut Vec<StmtId>, source: IterOwner, ty: TyId, iter: &mut ExprId) {
    let IterOwner { value, parent, arm, fallback } = source;
    let span = arena.get_expr(value).1;
    let name = format!("__source$iter{}", value.0);
    let mut body = Vec::new();
    let read = if arm.is_some() || fallback.is_some() {
        let ty = TypeExpr::Named(format!("__rf${}", ty.0));
        scope.push(arena.stmt(Stmt::DeclVar { name: name.clone(), ty: Some(ty), value: None }, span));
        if let Some(rhs) = fallback { return bind_fallback(arena, value, parent, rhs, name, span); }
        bind_local(arena, &mut body, name, value, span)
    } else {
        bind_local(arena, scope, name, value, span)
    };
    if let Some(id) = parent {
        match &mut arena.exprs[id.0 as usize].0 {
            Expr::Field { base, .. } | Expr::Slice { base, .. } | Expr::Index { base, .. }
            | Expr::Cast { inner: base, .. } => *base = read,
            _ => unreachable!(),
        }
    }
    if let Some(id) = arm {
        // Return the complete projection so its base stays a place.
        let Stmt::Expr(tail) = *arena.get_stmt(id).0 else { unreachable!() };
        body.push(arena.stmt(Stmt::Expr(if parent.is_some() { tail } else { read }), span));
        let scrut = arena.expr(Expr::Int(0), span);
        let arms = vec![MatchArm { pat: Pattern::Wild, body, span }];
        let result = arena.expr(Expr::MatchExpr { scrut, arms }, span);
        arena.stmts[id.0 as usize].0 = Stmt::Expr(result);
    } else if parent.is_none() {
        *iter = read;
    }
}

fn bind_local(arena: &mut Arena, body: &mut Vec<StmtId>, name: String, value: ExprId, span: Span) -> ExprId {
    let target = arena.expr(Expr::Ident(name.clone()), span);
    body.push(arena.stmt(Stmt::Assign { target, op: AssignOp::Set, value }, span));
    arena.expr(Expr::Ident(name), span)
}

impl Checker<'_> {
    pub(in crate::check) fn flush_iter_desugars(&mut self, arena: &mut Arena) -> Vec<Option<FnId>> {
        let mut touched = Vec::new();
        for (eid, et, owner) in std::mem::take(&mut self.pending_vec_lit) {
            let (e, span) = (arena.get_expr(eid).0.clone(), arena.get_expr(eid).1);
            let Expr::ArrayLit(elems) = e else { continue };
            let m = arena.expr(Expr::Ident("std/vec".into()), span);
            let ta = vec![TypeExpr::Named(format!("__rf${}", et.0))];
            if elems.is_empty() {
                let cal = arena.expr(Expr::Field { base: m, name: "new".into() }, span);
                arena.exprs[eid.0 as usize].0 = Expr::Call { callee: cal, type_args: ta, args: Vec::new() };
            } else {
                let cal = arena.expr(Expr::Field { base: m, name: "with_cap".into() }, span);
                let n = arena.expr(Expr::Int(elems.len() as u64), span);
                let args = vec![CallArg { name: None, value: n }];
                let init = arena.expr(Expr::Call { callee: cal, type_args: ta, args }, span);
                let mut scope = Vec::with_capacity(elems.len() + 2);
                let nm = format!("__vec${}", eid.0);
                let _ = bind_local(arena, &mut scope, nm.clone(), init, span);
                for el in elems {
                    let esp = arena.get_expr(el).1;
                    let recv = arena.expr(Expr::Ident(nm.clone()), esp);
                    let pf = arena.expr(Expr::Field { base: recv, name: "push".into() }, esp);
                    let args = vec![CallArg { name: None, value: el }];
                    let pc = arena.expr(Expr::Call { callee: pf, type_args: Vec::new(), args }, esp);
                    scope.push(arena.stmt(Stmt::Expr(pc), esp));
                }
                let ret = arena.expr(Expr::Ident(nm), span);
                scope.push(arena.stmt(Stmt::Expr(ret), span));
                let zero = arena.expr(Expr::Int(0), span);
                arena.exprs[eid.0 as usize].0 = Expr::MatchExpr {
                    scrut: zero,
                    arms: vec![MatchArm { pat: Pattern::Wild, body: scope, span }],
                };
            }
            touched.push(owner);
        }
        for (sid, owner, rewrite) in std::mem::take(&mut self.pending_iter_desugar) {
            let (st, span) = (arena.get_stmt(sid).0.clone(), arena.get_stmt(sid).1);
            let Stmt::ForIter { idx_var, var, iter, filter, invs, body } = st else { continue };
            let mut scope = Vec::with_capacity(3);
            let via_iter = match rewrite {
                IterRewrite::Structural(via_iter) => via_iter,
                IterRewrite::Indexed(sources) => {
                    let mut iter = iter;
                    for source in sources {
                        let ty = self.expr_ty[source.value.0 as usize];
                        if source.fallback.is_some() { self.expr_res.remove(&source.parent.unwrap_or(source.value)); }
                        bind_iter_owner(arena, &mut scope, source, ty, &mut iter);
                    }
                    scope.push(arena.stmt(Stmt::ForIter { idx_var, var, iter, filter, invs, body }, span));
                    scope_loop(arena, sid, scope, span);
                    touched.push(owner);
                    continue;
                }
            };
            let iter_expr = if via_iter {
                let isp = arena.get_expr(iter).1;
                let base = if is_temp_container(arena, iter)
                    && self.expr_ty.get(iter.0 as usize).copied().is_some_and(|t| t != NO_TY && self.has_close(t))
                {
                    bind_local(arena, &mut scope, format!("__source${}", sid.0), iter, isp)
                } else { iter };
                let ic = arena.expr(Expr::Field { base, name: "iter".into() }, isp);
                arena.expr(Expr::Call { callee: ic, type_args: Vec::new(), args: Vec::new() }, isp)
            } else {
                // A direct function has no receiver or function value to evaluate first.
                if matches!(self.expr_res.get(&iter), Some(ExprRes::Fn(_)))
                    && let Some(TempSource { value, field }) = temporary_source(arena, iter)
                    && self.is_ty(value, |ty| matches!(ty, Ty::Struct(s) if self.is_str_buf(*s)))
                {
                    let sp = arena.get_expr(value).1;
                    let local = bind_local(arena, &mut scope, format!("__source${}", sid.0), value, sp);
                    if let Some(field) = field {
                        let Expr::Field { base, .. } = &mut arena.exprs[field.0 as usize].0 else { unreachable!() };
                        *base = local;
                    } else {
                        let Expr::Call { args, .. } = &mut arena.exprs[iter.0 as usize].0 else { unreachable!() };
                        args[0].value = local;
                    }
                }
                iter
            };
            let it_recv = bind_local(arena, &mut scope, format!("__iter${}", sid.0), iter_expr, span);
            let callee = arena.expr(Expr::Field { base: it_recv, name: "next".into() }, span);
            let next_call = arena.expr(Expr::Call { callee, type_args: Vec::new(), args: Vec::new() }, span);
            let mut wbody = Vec::with_capacity(body.len() + 2);
            let bind = if let Some(first) = idx_var {
                let p_name = format!("__pair${}", sid.0);
                let p_ref = arena.expr(Expr::Ident(p_name.clone()), span);
                wbody.push(arena.stmt(Stmt::Unpack { names: vec![first, var], value: p_ref, shadow: true }, span));
                Some(p_name)
            } else if var == "_" {
                Some(format!("__elem${}", sid.0))
            } else {
                Some(var)
            };
            if let Some(flt) = filter {
                let fsp = arena.get_expr(flt).1;
                let cont = arena.stmt(Stmt::Continue, fsp);
                wbody.push(arena.stmt(Stmt::If {
                    cond_bind: None,
                    cond: flt,
                    then_body: Vec::new(),
                    elifs: Vec::new(),
                    else_body: vec![cont],
                }, fsp));
            }
            wbody.extend(body);
            scope.push(arena.stmt(Stmt::While { bind, cond: next_call, invs, body: wbody }, span));
            scope_loop(arena, sid, scope, span);
            touched.push(owner);
        }
        if !touched.is_empty() {
            self.expr_ty.resize(arena.exprs.len(), NO_TY);
            self.expr_has_err.resize(arena.exprs.len(), false);
        }
        touched
    }
}
