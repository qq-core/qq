mod rewrite;

use super::{collect::*, fx::*, *};

// Wait for call resolution before moving any operand into the loop scope.
struct TempSource {
    value: ExprId,
    field: Option<ExprId>,
}

fn temporary_source(arena: &Arena, iter: ExprId) -> Option<TempSource> {
    let Expr::Call { args, .. } = arena.get_expr(iter).0 else { return None };
    let first = args.first()?.value;
    if let Expr::Call { callee, args, type_args } = arena.get_expr(first).0
        && let Expr::Field { base, name } = arena.get_expr(*callee).0
        && name == "as_str" && args.is_empty() && type_args.is_empty()
    {
        let producer = match *arena.get_expr(*base).0 { Expr::Try(e) => e, _ => *base };
        if matches!(arena.get_expr(producer).0, Expr::Call { .. }) {
            return Some(TempSource { value: *base, field: Some(*callee) });
        }
    }
    let producer = match *arena.get_expr(first).0 { Expr::Try(e) => e, _ => first };
    matches!(arena.get_expr(producer).0, Expr::Call { .. } | Expr::FStr(_))
        .then_some(TempSource { value: first, field: None })
}

pub(super) enum IterRewrite {
    Structural(bool),
    Indexed(Vec<IterOwner>),
}

// A computed owner is acquired before its projection's indices and bounds.
// A branch acquires it only when selected. Named sources stay borrowed.
pub(super) struct IterOwner {
    value: ExprId,
    parent: Option<ExprId>,
    arm: Option<StmtId>,
    fallback: Option<ExprId>,
}

fn named_iter_place(checker: &Checker<'_>, a: &Arena, id: ExprId) -> bool {
    match a.get_expr(id).0 {
        Expr::Ident(_) => true,
        Expr::Field { base, .. } if matches!(checker.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) => {
            named_iter_place(checker, a, *base)
        }
        _ => false,
    }
}

// An inner break must never be retargeted to the synthetic loop.
fn named_fallback(checker: &Checker<'_>, a: &Arena, expr: &Expr) -> Option<ExprId> {
    let (call, fallback) = match expr {
        Expr::Catch { inner, arms, .. } => {
            let [CatchArm { bind: None, body, .. }] = arms.as_slice() else { return None };
            let [s] = body.as_slice() else { return None };
            let Stmt::Expr(rhs) = *a.get_stmt(*s).0 else { return None };
            (*inner, rhs)
        }
        Expr::Coalesce { lhs, rhs } if checker.types.is_opt(checker.expr_ty[lhs.0 as usize]) => (*lhs, *rhs),
        _ => return None,
    };
    let Expr::Call { callee, args, .. } = a.get_expr(call).0 else { return None };
    (named_iter_place(checker, a, fallback) && !fstr::may_exit(a, *callee)
        && !args.iter().any(|x| fstr::may_exit(a, x.value))).then_some(fallback)
}

impl Checker<'_> {
    pub(super) fn vec_lit_elem(&self, ty: TyId) -> Option<TyId> {
        let (sid, is_ptr, et) = self.vec_buf_elem(ty)?;
        if is_ptr { return None; }
        let si = &self.types.structs[sid.0 as usize];
        let is_vec = si.generic_origin.as_ref().is_some_and(|(_, n, _)| n == "Vec");
        (is_vec && self.mod_names.contains_key("std/vec")).then_some(et)
    }

    // Return true only for an unprojected owner. When all arms produce
    // owners, one unconditional binding can hold the whole result.
    fn iter_arm(&mut self, a: &Arena, body: &[StmtId], out: &mut Vec<IterOwner>) -> bool {
        let Some(&tail) = body.last() else { return false };
        match *a.get_stmt(tail).0 {
            Stmt::Expr(id) => self.iter_sources(a, id, Some(tail), out),
            Stmt::Return(_) | Stmt::Fail(_) | Stmt::Break | Stmt::Continue => true,
            _ => false,
        }
    }

    fn iter_sources(&mut self, a: &Arena, mut id: ExprId, arm: Option<StmtId>, out: &mut Vec<IterOwner>) -> bool {
        let mut parent = None;
        loop {
            let ty = self.expr_ty[id.0 as usize];
            if ty == NO_TY || ty == self.types.error || matches!(self.types.get(ty), Ty::Ptr { .. }) { return false; }
            let mark = out.len();
            let (site, base) = match a.get_expr(id).0 {
                Expr::Slice { base, .. } | Expr::Index { base, .. } | Expr::Field { base, .. } => (id, *base),
                Expr::Cast { inner, .. } => (id, *inner),
                Expr::Call { callee, args, .. } if self.types.is_slice_like(ty)
                    && matches!(self.expr_res.get(&id), Some(ExprRes::MethodCall { .. })) => {
                    let Expr::Field { base, name } = a.get_expr(*callee).0 else { return false };
                    let bt = self.expr_ty[base.0 as usize];
                    let custom_view = match self.expr_res.get(&id) {
                        Some(ExprRes::MethodCall { func, .. }) =>
                            iter_view::method_returns_self_view(self, a, *func, &mut Vec::new()),
                        _ => false,
                    };
                    if !custom_view && (!args.is_empty() || !matches!(name.as_str(), "as_str" | "as_slice")
                        || bt == NO_TY || self.vec_buf_elem(bt).is_none())
                    {
                        return false;
                    }
                    if custom_view && (bt == NO_TY || !self.has_close(bt)) { return false; }
                    (*callee, *base)
                }
                Expr::Try(inner) if self.types.is_slice_like(ty) => {
                    let Expr::Call { callee, .. } = a.get_expr(*inner).0 else { return false };
                    let Some(ExprRes::MethodCall { func, .. }) = self.expr_res.get(inner) else { return false };
                    let func = *func;
                    let Expr::Field { base, .. } = a.get_expr(*callee).0 else { return false };
                    let bt = self.expr_ty[base.0 as usize];
                    if bt == NO_TY || !self.has_close(bt)
                        || !iter_view::method_returns_optional_self_view(self, a, func, &mut Vec::new())
                    {
                        return false;
                    }
                    (*callee, *base)
                }
                expr => {
                    if let Some(rhs) = named_fallback(self, a, expr) && self.has_close(ty) {
                        let field = parent.filter(|p| matches!(self.expr_res.get(p), Some(ExprRes::FieldAccess(..))));
                        out.push(IterOwner { value: id, parent: field, arm: None, fallback: Some(rhs) });
                        return false;
                    }
                    let fresh = match expr {
                        Expr::IfExpr { then_body, elifs, else_body, .. } => {
                            let mut all = self.iter_arm(a, then_body, out);
                            for (_, _, b) in elifs { all &= self.iter_arm(a, b, out); }
                            all & self.iter_arm(a, else_body, out)
                        }
                        Expr::MatchExpr { arms, .. } => {
                            let mut all = true;
                            for branch in arms { all &= self.iter_arm(a, &branch.body, out); }
                            all
                        }
                        Expr::Trust { body, .. } => self.iter_arm(a, body, out),
                        Expr::Catch { inner, arms, .. } if matches!(a.get_expr(*inner).0, Expr::Call { .. }) => {
                            let mut all = true;
                            for branch in arms { all &= self.iter_arm(a, &branch.body, out); }
                            all
                        }
                        Expr::Coalesce { lhs, rhs } => {
                            // Neither operand may be hoisted past the optional test.
                            let all = self.iter_sources(a, *lhs, None, out) && self.iter_sources(a, *rhs, None, out);
                            out.truncate(mark);
                            all
                        }
                        Expr::Try(inner) => matches!(a.get_expr(*inner).0, Expr::Call { .. }),
                        Expr::Call { .. } | Expr::ArrayLit(_) | Expr::StructLit { .. } | Expr::FStr(_) => true,
                        _ => false,
                    };
                    if !fresh || !self.has_close(ty) { return false; }
                    out.truncate(mark);
                    out.push(IterOwner { value: id, parent, arm, fallback: None });
                    return parent.is_none();
                }
            };
            parent = Some(site);
            id = base;
        }
    }

    pub(super) fn check_for_iter(&mut self, arena: &Arena, ctx: &mut FnCtx, sid: StmtId, span: Span) {
        let Stmt::ForIter { idx_var, var, iter, filter, invs, body } = arena.get_stmt(sid).0 else { return };
        let (idx_var, iter, filter) = (idx_var.as_deref(), *iter, *filter);
        let before = self.diags.items.len();
        let it = self.check_expr(arena, ctx, iter, None);
        let elem = self.vec_buf_elem(it).map(|x| x.2)
            .or_else(|| self.types.elem_ty(it).filter(|_| !matches!(self.types.get(it), Ty::Ptr { .. })));
        let (index, et, kind) = if let Some(et) = elem {
            if ctx.report && !ctx.in_probe && self.diags.items.len() == before {
                let mut sources = Vec::new();
                self.iter_sources(arena, iter, None, &mut sources);
                if !sources.is_empty() && !self.pending_iter_desugar.iter().any(|x| x.0 == sid) {
                    self.pending_iter_desugar.push((sid, ctx.fn_id, IterRewrite::Indexed(sources)));
                }
            }
            (self.types.u64_, et, BindingKind::Loop { fits_int: false })
        } else if let Some(res) = self.probe_structural_iter(arena, ctx, it, idx_var.is_some(), span) {
            match res {
                IterProbe::Pending => (self.types.void, self.types.void, BindingKind::Local),
                IterProbe::PairMismatch(ret_ty) => {
                    if ctx.report && self.diags.items.len() == before {
                        let ty = self.types.display(ret_ty);
                        let msg = format!(
                            "for-in with two bindings requires iterator 'next()' to return a 2-tuple '?(A, B)', \
                             got '{ty}'"
                        );
                        self.diags.error("E116", span, msg);
                    }
                    (self.types.error, self.types.error, BindingKind::Local)
                }
                IterProbe::Ready(first_ty, elem_ty, via_iter) => {
                    if !ctx.in_probe && (ctx.report || (!via_iter && temporary_source(arena, iter).is_none()))
                        && !self.pending_iter_desugar.iter().any(|&(s, _, _)| s == sid) {
                        self.pending_iter_desugar.push((sid, ctx.fn_id, IterRewrite::Structural(via_iter)));
                    }
                    (first_ty.unwrap_or(self.types.error), elem_ty, BindingKind::Local)
                }
            }
        } else {
            if ctx.report && it != self.types.error && self.diags.items.len() == before {
                let ty = self.types.display(it);
                self.diags.error("E116", arena.get_expr(iter).1, format!("cannot iterate over value of type '{ty}'"));
            }
            (self.types.u64_, self.failed_projection(ctx, it), BindingKind::Loop { fits_int: false })
        };
        ctx.push_scope();
        if let Some(iv) = idx_var { ctx.bind(iv, index, kind); }
        ctx.bind(var, et, kind);
        if ctx.report && matches!(kind, BindingKind::Loop { .. }) { self.stmt_var_ty.insert(sid, et); }
        self.check_loop_body(arena, ctx, filter, invs, body);
    }

    fn iter_method(
        &mut self, arena: &Arena, ctx: &FnCtx, sid: StructId, name: &str, span: Span,
    ) -> Option<(TyId, bool)> {
        let fid = self.lookup_method(arena, sid, name, &[], span, false)?;
        let f = &self.fns[fid.0 as usize];
        if !f.params.is_empty() || f.fallible || !f.errs.is_empty() { return None; }
        if f.module != ctx.module && self.modules[f.module].hides(&self.modules[ctx.module], &f.name) { return None; }
        let ret = (f.ret, f.ret_inferred);
        self.record_caller(ctx, fid);
        Some(ret)
    }

    fn probe_next_iter(
        &mut self, arena: &Arena, ctx: &FnCtx, it: TyId, want_pair: bool, via_iter: bool, span: Span,
    ) -> Option<IterProbe> {
        let sid = match *self.types.get(it) {
            Ty::Struct(s) => s,
            Ty::Ptr { is_const: false, inner } => match *self.types.get(inner) {
                Ty::Struct(s) => s,
                _ => return None,
            },
            _ => return None,
        };
        let (ret, ret_inf) = self.iter_method(arena, ctx, sid, "next", span)?;
        let Ty::Opt(elem_ty) = *self.types.get(ret) else {
            return (ret_inf && !ctx.report).then_some(IterProbe::Pending);
        };
        if !want_pair {
            return Some(IterProbe::Ready(None, elem_ty, via_iter));
        }
        if let Ty::Struct(tsid) = *self.types.get(elem_ty) {
            let st = &self.types.structs[tsid.0 as usize];
            if st.name.starts_with("__tup$") && st.fields.len() == 2 {
                return Some(IterProbe::Ready(Some(st.fields[0].ty), st.fields[1].ty, via_iter));
            }
        }
        Some(IterProbe::PairMismatch(ret))
    }

    fn probe_structural_iter(
        &mut self, arena: &Arena, ctx: &FnCtx, it: TyId, want_pair: bool, span: Span,
    ) -> Option<IterProbe> {
        if let Some(p) = self.probe_next_iter(arena, ctx, it, want_pair, false, span) { return Some(p); }
        let (sid, _) = self.types.source_record(it)?;
        let (ret, ret_inf) = self.iter_method(arena, ctx, sid, "iter", span)?;
        if ret == self.types.void && ret_inf && !ctx.report { return Some(IterProbe::Pending); }
        self.probe_next_iter(arena, ctx, ret, want_pair, true, span)
    }
}

enum IterProbe {
    Pending,
    PairMismatch(TyId),
    Ready(Option<TyId>, TyId, bool),
}
