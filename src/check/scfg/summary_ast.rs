//! AST provenance walk used to complete interprocedural Safety CFG summaries.
mod locals;
use super::summary::{CLOSE, FnSummary, GLOBAL, INVOKE, MUTATE, NONE, Origins, RESET, SCALAR, Sources, Summary};
use crate::check::stmt::IfParts;
use crate::ast::{Expr, ExprId, FPart, GuardAction, Stmt, StmtId};
use crate::check::{Builtin, Checked, ExprRes, FnSig};
use crate::types::{Ty, TyId};

mod replace;
mod call;
mod close;
pub(super) use close::stability::{global_vector_move, stable_input};
mod effects;
mod fields;
mod nested;
mod parameter;
mod return_globals;
mod returned;
pub(super) mod store;
#[cfg(test)]
mod tests;

mod matched;
pub(super) use matched::{adjacent_initializer, payload_slot};

pub(super) fn cell_write(c: &Checked, sig: &FnSig) -> Option<(bool, TyId)> {
    let sid = sig.recv?;
    if !matches!(sig.name.as_str(), "set" | "replace" | "swap") || c.types.structs[sid.0 as usize].module != sig.module { return None; }
    let elem = super::super::safety::thread::cell_generic_elem(&c.types, &c.program.modules, sid, "Cell")?;
    Some((sig.name == "swap", elem))
}

#[derive(Clone, Copy, Debug, Default)]
// Keep ordinary and arena receiver fields separate when joining aggregate payloads.
struct Mask(u64, u64, u64, u64, u64, Sources, Sources, Sources, bool, u32, u64);
const EMPTY: Mask = Mask(0, 0, 0, 0, 0, NONE, NONE, NONE, false, 0, 0);
const SELF: Mask = Mask(1, 0, 1 << 63, 1 << 63, 0, NONE, NONE, NONE, false, 0, 0);

fn join(a: Mask, b: Mask, origins: &mut Origins) -> Mask {
    // Every receiver source must come through a SyncCell pointer, even across aliases and branches.
    let interior = (a.8 || b.8) && (a.8 || a.0 & 1 == 0) && (b.8 || b.0 & 1 == 0);
    // An unprojected first parameter still contributes its entire value at a join.
    let unknown = a.0 & 2 != 0 && a.4 == 0 || b.0 & 2 != 0 && b.4 == 0;
    let fields = if unknown { 1 << 63 } else { a.4 | b.4 };
    Mask(a.0 | b.0, a.1 | b.1, a.2 | b.2, a.3 | b.3, fields,
        origins.join(a.5, b.5), origins.join(a.6, b.6), origins.join(a.7, b.7), interior, a.9 | b.9, a.10 | b.10)
}

#[derive(Clone, Copy)]
struct ResultPlace { ty: TyId, field: Option<u32> }

struct Walk<'a> {
    c: &'a Checked,
    sum: &'a mut Summary,
    facts: &'a super::Facts,
    sig: &'a FnSig,
    fid: u32,
    origins: Origins,
    globals: Vec<super::solve::ReturnGlobal>,
    locals: locals::Locals,
    cur: FnSummary,
    has_calls: bool,
    depth: usize,
    close: close::Flow,
}

impl Walk<'_> {
    fn named(&self, name: &str) -> Mask {
        self.locals.binding(name).map_or(EMPTY, |id| self.locals.mask(id))
    }

    fn bind(&mut self, name: String, value: Mask, whole: bool) {
        if let Some(id) = self.locals.binding(&name) {
            let old = self.locals.mask_mut(id);
            // Straight-line rebindings replace earlier choices. Field writes preserve sibling loans.
            if self.depth == 1 { old.6 = NONE; if whole { old.7 = NONE; } }
            *old = join(*old, value, &mut self.origins);
        } else {
            self.locals.push((name, value, false));
        }
    }

    fn ident(&mut self, id: ExprId) -> Mask {
        match self.c.expr_res.get(&id) {
            // Capture slots follow the thunk's environment and visible arguments.
            Some(ExprRes::Capture(i, _)) => self.param_mask(self.sig.params.len() + i + 1),
            Some(ExprRes::SelfField(_, i)) => self.field_mask(SELF, *i),
            Some(ExprRes::WithField(name, record, _)) => self.sig.with_param_index(name, *record, &self.c.types)
                .map_or_else(|| self.named(name), |index| self.locals.mask(index)),
            Some(ExprRes::Global(g)) => self.global_mask(g.0, self.c.ty_of(id)),
            Some(ExprRes::Local(_)) if self.receiver_ident(id) => SELF,
            Some(ExprRes::Local(name)) => self.named(name),
            _ => EMPTY,
        }
    }

    fn direct_param(&self, id: ExprId) -> bool {
        match self.c.program.arena.get_expr(id).0 {
            Expr::AddrOf(inner) => self.direct_param(*inner),
            _ => match self.c.expr_res.get(&id) {
                Some(ExprRes::Capture(..)) => true,
                Some(ExprRes::Local(name)) => self.receiver_ident(id) || self.locals.parameter(name),
                _ => false,
            },
        }
    }

    fn view(&self, id: ExprId) -> bool {
        self.facts.escape(self.c.ty_of(id))
    }

    fn global_root(&self, mut id: ExprId) -> u64 {
        for _ in 0..12 {
            match self.c.program.arena.get_expr(id).0 {
                Expr::Field { base, .. } | Expr::Deref(base) | Expr::AddrOf(base)
                | Expr::Index { base, .. } | Expr::Slice { base, .. } | Expr::Try(base)
                | Expr::Cast { inner: base, .. } => id = *base,
                Expr::Ident(_) => return match self.c.expr_res.get(&id) {
                    Some(ExprRes::Global(g)) => 1 << g.0.min(63), _ => 0,
                },
                _ => return 0,
            }
        }
        0
    }

    fn scoped(&mut self, body: &[StmtId], result: Option<TyId>, names: impl IntoIterator<Item = String>, value: Mask) -> Mask {
        self.scoped_with_filter(body, result.map(|ty| ResultPlace { ty, field: None }), names, value, None)
    }

    fn scoped_with_filter(
        &mut self, body: &[StmtId], result: Option<ResultPlace>,
        names: impl IntoIterator<Item = String>, value: Mask, filter: Option<ExprId>,
    ) -> Mask {
        let scope = self.locals.len();
        for name in names { self.locals.push((name, value, false)); }
        if let Some(filter) = filter {
            self.depth += 1;
            self.expr(filter);
            self.depth -= 1;
            let truth = self.truth(filter);
            if truth != Some(true) { self.close.transfer(true, &mut self.origins); }
            self.close.current.unreachable |= truth == Some(false);
        }
        let out = self.stmts(body, result);
        self.locals.truncate(scope);
        out
    }

    fn if_masks(&mut self, parts: IfParts<'_>, result: Option<ResultPlace>) -> Mask {
        let first = (parts.cond_bind, parts.cond, parts.then_body);
        let rest = parts.elifs.iter().map(|(bind, id, body)| (bind, *id, body.as_slice()));
        let mut out = EMPTY;
        let mut common = None;
        for (bind, condition, body) in std::iter::once(first).chain(rest) {
            let m = self.expr(condition);
            let truth = if bind.is_none() { self.truth(condition) } else { None };
            if truth == Some(false) { continue; }
            let entry = self.close.current;
            let value = self.scoped_with_filter(body, result, bind.clone(), m, None);
            out = join(out, value, &mut self.origins);
            let edge = self.close.current;
            let joined = common.map_or(edge, |prior| edge.intersect(prior, &mut self.origins));
            if truth == Some(true) { self.close.current = joined; return out; }
            common = Some(joined);
            self.close.current = entry;
        }
        let other = self.stmts(parts.else_body, result);
        if let Some(edge) = common {
            self.close.current = edge.intersect(self.close.current, &mut self.origins);
        }
        join(out, other, &mut self.origins)
    }

    fn expr(&mut self, id: ExprId) -> Mask { self.value_in(id, None) }

    fn value_in(&mut self, id: ExprId, field: Option<u32>) -> Mask {
        let mut value = self.expr_value(id, field);
        if value.8 { value.8 = self.interior_result(id); }
        value
    }

    fn expr_value(&mut self, id: ExprId, field: Option<u32>) -> Mask {
        let c = self.c;
        let e = c.program.arena.get_expr(id).0;
        if self.sig.recv.is_some() && self.sig.name == "close" {
            let field = match c.expr_res.get(&id) {
                Some(ExprRes::SelfField(_, i)) => Some(*i),
                Some(ExprRes::FieldAccess(_, i)) if matches!(e, Expr::Field { base, .. } if self.receiver_ident(*base)) => Some(*i),
                _ => None,
            };
            if let Some(i) = field { self.cur.cleanup_reads |= 1 << i.min(63); }
        }
        match *e {
            Expr::Ident(_) => self.ident(id),
            Expr::Lambda { .. } if matches!(c.expr_res.get(&id), Some(ExprRes::Closure { .. })) => self.closure_mask(id),
            Expr::Field { base, .. } => {
                let value = self.expr(base);
                let source = value.4;
                let mut value = match self.c.expr_res.get(&id) {
                    Some(ExprRes::Global(g)) => self.global_mask(g.0, c.ty_of(id)),
                    Some(ExprRes::FieldAccess(_, i) | ExprRes::SelfField(_, i)) => self.field_mask(value, *i),
                    _ => value,
                };
                if value.7 != NONE && let Some(ExprRes::FieldAccess(_, field)) = c.expr_res.get(&id) {
                    value.7 = self.global_field(value.7, c.ty_of(base), *field, c.ty_of(id));
                }
                if value.0 & 2 != 0 && let Some(fields) = self.param0_fields(id) {
                    let ty = self.c.ty_of(id);
                    if ty == c.types.str_ || !self.facts.escape(ty) || self.c.vec_buf_elem(ty)
                        .is_some_and(|(_, pointer, element)| !pointer && !self.facts.escape(element)) {
                        value.4 = fields;
                    }
                } else if value.0 & 2 != 0 && let Some(ExprRes::FieldAccess(_, i)) = c.expr_res.get(&id) {
                    value.4 = self.record_pointer_fields(base, *i, source).unwrap_or(1 << 63);
                }
                value
            }
            Expr::AddrOf(base) => {
                let mut value = self.expr(base);
                if value.0 & 2 != 0 { value.4 = self.param0_address(base); }
                self.anchor_receiver(base, value, false)
            }
            Expr::Deref(base) => {
                if let Expr::AddrOf(inner) = *self.c.program.arena.get_expr(base).0 { return self.expr(inner); }
                let mut value = self.expr(base);
                value.3 = 0;
                if value.0 & 2 != 0 { value.4 = 1 << 63; }
                value
            }
            Expr::Try(base) => self.try_operand(id, base),
            Expr::Unary { inner: base, .. } => self.expr(base),
            Expr::Cast { inner, .. } => self.payload(inner, Some(self.cast_payload_type(id, inner))),
            Expr::Index { base, idx, .. } => {
                let mut value = self.expr(base);
                let _ = self.expr(idx);
                value.3 = 0;
                if value.0 & 2 != 0 { value.4 = 1 << 63; }
                value
            }
            Expr::Slice { base, start, end } => {
                let value = self.expr(base);
                if let Some(v) = start {
                    let _ = self.expr(v);
                }
                if let Some(v) = end {
                    let _ = self.expr(v);
                }
                if matches!(self.c.types.get(self.c.ty_of(base)), Ty::Array { .. }) {
                    self.anchor_receiver(base, value, false)
                } else { value }
            }
            Expr::Binary { op: crate::ast::BinOp::Add | crate::ast::BinOp::Sub, lhs, rhs }
                if matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. })
                    && matches!(c.types.get(c.ty_of(lhs)), Ty::Ptr { .. }) && c.types.is_int(c.ty_of(rhs)) => {
                // Counts read through parameters supply no storage. Keep possible uint addresses and unknown origins.
                let (base, n) = (self.expr(lhs), self.expr(rhs));
                let mut bits = n.0;
                for (i, (_, ty, _)) in self.sig.params.iter().take(62).enumerate() {
                    if *ty != c.types.u64_ { bits &= !(2 << i); }
                }
                if bits | n.1 == 0 && n.5 == NONE && n.6 == NONE && n.7 == NONE { base } else { join(base, n, &mut self.origins) }
            }
            Expr::Binary { lhs, rhs, op } => self.binary_masks(lhs, rhs, Some(op)),
            Expr::Coalesce { lhs, rhs } => self.binary_masks(lhs, rhs, None),
            Expr::ArrayLit(ref vals) => {
                let elem = match self.c.types.get(self.c.ty_of(id)) { Ty::Array { inner, .. } | Ty::Slice { inner, .. } => Some(*inner), _ => None };
                vals.iter().copied().fold(EMPTY, |m, v| join(m, self.payload(v, elem), &mut self.origins))
            }
            Expr::StructLit { ref fields, .. } => {
                let fs = match c.types.get(c.ty_of(id)) { Ty::Struct(s) => c.types.structs[s.0 as usize].fields.as_slice(), _ => &[] };
                fields.iter().enumerate().fold(EMPTY, |m, (i, f)| {
                    let ty = match &f.name { Some(name) => fs.iter().find(|v| v.name == *name), None => fs.get(i) }.map(|f| f.ty);
                    join(m, self.payload(f.value, ty), &mut self.origins)
                })
            }
            Expr::Call { callee, ref args, .. } => self.call(id, callee, args, &[]),
            Expr::IfExpr {
                ref cond_bind, cond, ref then_body, ref elifs, ref else_body,
            } => {
                self.if_masks(IfParts { cond_bind, cond, then_body, elifs, else_body },
                    Some(ResultPlace { ty: c.ty_of(id), field }))
            }
            Expr::MatchExpr { scrut, ref arms } => {
                self.scan_match(scrut, arms, Some(ResultPlace { ty: c.ty_of(id), field }), None)
            }
            Expr::Catch { inner, ref arms, propagate } => self.caught(id, inner, arms, propagate),
            Expr::Trust { ref body, .. } => self.stmts(body, Some(ResultPlace { ty: c.ty_of(id), field })),
            Expr::FStr(ref parts) => {
                for p in parts {
                    if let FPart::Expr(e, _) = p {
                        let _ = self.expr(*e);
                    }
                }
                EMPTY
            }
            _ => EMPTY,
        }
    }

    fn payload(&mut self, id: ExprId, expected: Option<TyId>) -> Mask {
        self.payload_in(id, expected, None)
    }

    fn payload_in(&mut self, id: ExprId, expected: Option<TyId>, field: Option<u32>) -> Mask {
        let mut m = self.value_in(id, field);
        let ty = expected.unwrap_or_else(|| self.c.ty_of(id));
        if matches!(self.c.types.get(self.c.ty_of(id)), Ty::Array { .. })
            && self.c.types.is_slice_like(self.c.types.unwrap_opts(ty)) {
            m = self.anchor_receiver(id, m, false);
        }
        if m.6 != NONE || self.facts.escape(ty) || self.facts.owns(ty) { m } else { EMPTY }
    }

    fn stmts(&mut self, body: &[StmtId], result: Option<ResultPlace>) -> Mask {
        let c = self.c;
        let scope = self.locals.len();
        self.depth += 1;
        let mut last = EMPTY;
        for (i, sid) in body.iter().copied().enumerate() {
            if self.close.current.unreachable { break; }
            if self.depth == 1 { self.locals.body_scope = self.locals.len(); }
            let st = c.program.arena.get_stmt(sid).0;
            let is_tail = result.is_some() && i + 1 == body.len();
            last = match *st {
                Stmt::Expr(e) if is_tail => {
                    let field = result.and_then(|p| p.field);
                    let value = self.payload_in(e, result.map(|p| p.ty), field);
                    if field.is_some() { self.bind_source(e, field, value); }
                    value
                }
                Stmt::Expr(e) => self.statement_expr(e, &body[i + 1..]),
                Stmt::DeclVar { ref name, value: Some(e), .. } | Stmt::UseBind { ref name, value: e } => {
                    let m = self.payload(e, self.c.stmt_var_ty.get(&sid).copied());
                    if matches!(st, Stmt::UseBind { .. }) && c.stmt_close.contains_key(&sid) && matches!(c.types.get(c.ty_of(e)), Ty::Ptr { .. }) {
                        if self.direct_param(e) { self.mark_at(m, CLOSE | MUTATE, Some(e), false); }
                        self.close_path(e, m, EMPTY, 0, true);
                    }
                    self.locals.push((name.clone(), m, false));
                    EMPTY
                }
                Stmt::DeclVar { ref name, .. } => { self.locals.push((name.clone(), EMPTY, false)); EMPTY },
                Stmt::Assign { target, value, op } => {
                    self.assign(target, value, op == crate::ast::AssignOp::QQ);
                    EMPTY
                }
                // A local scalar or pointer step changes only the copied value.
                Stmt::IncDec { target, .. } if matches!(self.c.expr_res.get(&target), Some(ExprRes::Local(_)))
                    && (is_scalar(self.c, self.c.ty_of(target)) || matches!(self.c.types.get(self.c.ty_of(target)), Ty::Ptr { .. })) => EMPTY,
                Stmt::IncDec { target, .. } => {
                    let m = self.expr(target);
                    let m = self.inline_write_mask(target, m);
                    self.cur.glob_mut |= self.global_root(target);
                    if (matches!(self.c.program.arena.get_expr(target).0, Expr::Field { .. }) || matches!(self.c.expr_res.get(&target), Some(ExprRes::SelfField(..))))
                        && is_scalar(self.c, self.c.ty_of(target)) && !self.scalar_metadata_receiver(target) {
                        self.mark_at(m, SCALAR, Some(target), true);
                        if (m.0 | m.1) & 1 != 0 { self.mark_self_scalar(target); }
                    } else {
                        self.mark_at(m, MUTATE, Some(target), true);
                        if (m.0 | m.1) & 1 != 0 { self.mark_self_mut(target); }
                        if (m.0 | m.1) & 2 != 0 { self.mark_param0_mut(target); }
                    }
                    EMPTY
                }
                Stmt::Return(value) => { self.successful_return(value); EMPTY }
                Stmt::Fail(_) => { self.failure_payload(sid); EMPTY }
                Stmt::Guard { cond, ref action } => { self.guard(sid, cond, action); EMPTY }
                Stmt::Break | Stmt::Continue => {
                    self.close.transfer(matches!(st, Stmt::Continue), &mut self.origins);
                    self.close.current.unreachable = true;
                    EMPTY
                }
                Stmt::If {
                    ref cond_bind, cond, ref then_body, ref elifs, ref else_body,
                } => {
                    self.if_masks(IfParts { cond_bind, cond, then_body, elifs, else_body }, result.filter(|_| is_tail))
                }
                Stmt::While { ref bind, cond, ref body, .. } => {
                    let cond_value = self.expr(cond);
                    let truth = self.truth(cond);
                    self.loop_body(truth, truth == Some(true), |w| {
                        w.scoped(body, None, bind.clone(), cond_value);
                    });
                    EMPTY
                }
                Stmt::ForRange { ref var, start, end, ref body, filter, .. } => {
                    let _ = self.expr(start);
                    let _ = self.expr(end);
                    self.range_body(sid, |w| {
                        w.scoped_with_filter(body, None, Some(var.clone()), EMPTY, filter);
                    });
                    EMPTY
                }
                Stmt::ForIter { iter, ref body, ref var, ref idx_var, filter, .. } => {
                    let _ = self.expr(iter);
                    let enters = match c.types.get(c.ty_of(iter)) {
                        Ty::Array { len, .. } => Some(*len != 0),
                        _ => None,
                    };
                    self.loop_body(enters, false, |w| {
                        let names = idx_var.iter().chain(Some(var)).cloned();
                        w.scoped_with_filter(body, None, names, EMPTY, filter);
                    });
                    EMPTY
                }
                Stmt::Match { scrut, ref arms } => {
                    let previous = i.checked_sub(1).map(|j| body[j]);
                    self.scan_match(scrut, arms, result.filter(|_| is_tail), previous)
                }
                Stmt::Defer(_) => { self.cur.has_defer = true; EMPTY }
                Stmt::Trust { ref body, .. } => {
                    let m = self.stmts(body, result.filter(|_| is_tail));
                    if is_tail { m } else { EMPTY }
                }
                Stmt::With(e) => {
                    let m = self.expr(e);
                    if let Some((name, _)) = self.c.stmt_with_key.get(&sid).cloned() {
                        self.locals.push((name, m, false));
                    }
                    EMPTY
                }
                Stmt::Unpack { ref names, value, shadow } => {
                    let m = self.expr(value);
                    for n in names {
                        if shadow { self.locals.push((n.clone(), m, false)); } else { self.bind(n.clone(), m, true); }
                    }
                    EMPTY
                }
            };
            if matches!(st, Stmt::Return(_) | Stmt::Fail(_)) {
                self.close.exit(&mut self.origins);
                self.close.current.unreachable = true;
            }
        }
        if self.depth == 1 && !self.close.current.unreachable { self.postconditions(last, true); }
        self.depth -= 1;
        self.locals.truncate(scope);
        last
    }
}

pub(super) fn is_scalar(c: &Checked, ty: TyId) -> bool {
    matches!(c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
}

pub(super) fn scan_ast(c: &Checked, sum: &mut Summary, facts: &super::Facts, sig: &FnSig, body: &[StmtId]) -> (FnSummary, bool) {
    let cur = sum.fns[sig.id.0 as usize];
    let mut w = Walk {
        c,
        sum,
        facts,
        sig,
        fid: sig.id.0,
        origins: Origins::default(),
        globals: Vec::new(),
        locals: Default::default(),
        cur,
        has_calls: false,
        depth: 0,
        close: close::Flow::default(),
    };
    for (i, (name, _, _)) in sig.params.iter().enumerate() {
        let mask = w.param_mask(i + 1);
        w.locals.push((name.clone(), mask, true));
    }
    if let Some(mask) = facts.cleanup.effects(w.sum, w.fid) {
        w.has_calls = true;
        w.cur.glob_mut |= mask;
    }
    w.requirements();
    let m = w.stmts(body, Some(ResultPlace { ty: sig.ret, field: None }));
    w.finish_closes();
    if facts.escape(sig.ret) || facts.owns(sig.ret) {
        w.returned(m);
    }
    if super::summary::is_close(sig) {
        // The boxed pointer owns its storage. Only the payload can close a borrowed field.
        if let Some(sid) = sig.recv
            && let Some((module, name, args)) = &c.types.structs[sid.0 as usize].generic_origin
            && name == "Box" && *module == sig.module && crate::check::safety_util::std_short_name(&c.program.modules, *module) == Some("box")
            && let [elem] = args.as_slice() {
            w.has_calls = true;
            w.cur.close_borrow = if facts.cleanup.method(c, *elem).is_some_and(|f| w.sum.fns[f.0 as usize].close_borrow != 0) {
                1
            } else { 0 };
        }
        w.cur.close_p |= 1;
        w.cur.mut_p |= 1;
        w.cur.mut_self_fmask |= 1 << 63;
    }
    w.finish_receiver();
    // A precise field mask must name the original first parameter.
    if cur.mut_p0_fmask == 0 && cur.mut_p0_wide_vec == 0
        && (w.cur.mut_p0_fmask != 0 || w.cur.mut_p0_wide_vec != 0) && w.cur.mut_p0_fmask >> 63 == 0
        && !close::stability::stable_binding(&w, 1)
    {
        w.cur.mut_p0_fmask |= 1 << 63;
    }
    (w.cur, w.has_calls)
}
