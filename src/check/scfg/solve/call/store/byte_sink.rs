//! Distinguish plain byte output from a stored descriptor. Keep the loan on any unknown use.
use super::*;
use crate::check::scfg::solve::alias::proof::copies_bytes;
use crate::ast::{AssignOp, BinOp, GuardAction, Stmt, StmtId};

pub(in crate::check::scfg::solve::call) fn isolated(
    c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, fid: u32, dst: ExprId, temp: u64,
) -> bool {
    let recv = place_key(cfg, op.place);
    if st.saturated || root_kind(recv) != SC_ROOT_LOCAL || root_only(recv) != recv
        || root_kind(temp) != SC_ROOT_TEMP || root_only(temp) != temp { return false; }
    let Some(r) = receiver(c, op) else { return false };
    let Expr::Slice { base, .. } = *c.program.arena.get_expr(dst).0 else { return false };
    if !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
        || !matches!(c.program.arena.get_expr(r).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&r), Some(ExprRes::Local(_)))
        || direct_call_id(c, op.origin_expr) != Some(fid) { return false; }
    let Some(ExprRes::Local(name)) = c.expr_res.get(&base) else { return false };
    if !matches!(c.types.get(c.ty_of(r)), Ty::Struct(_))
        || !matches!(c.types.get(c.ty_of(base)), Ty::Array { inner, .. } if *inner == c.types.u8_) { return false; }
    let key = expr_key(c, cfg, base, 0);
    if root_kind(key) != SC_ROOT_LOCAL || key == recv { return false; }
    // Keep every loan unless a plain local array is the sole backing of this slice.
    let mut seen = false;
    for d in &st.deps {
        let root = root_only(d.place);
        if root == recv || root == key { return false; }
        if root != temp { continue; }
        if d.place != temp || d.target != key || d.kind != 1 || d.generation != 0
            || d.address || d.conditional || d.epoch || d.carried || d.storage.is_some() { return false; }
        seen = true;
    }
    let Some(f) = cfg.function(c) else { return false };
    if !seen || f.has_trust || f.has_arena_trust { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(cfg.fn_id as usize) else { return false };
    if *id != f.id || !reqs.is_empty() || !ens.is_empty() { return false; }
    let Some(writer) = c.fns.get(fid as usize) else { return false };
    if writer.params.iter().skip(1).any(|(_, ty, fields)| *fields || !is_scalar_ty(c, *ty)) {
        return false;
    }
    let budget = &mut 1024;
    byte_writer(c, fid, 0, 0, budget) && Output {
        c, dst: Some(name), writer: Some((fid, cfg, key)), budget, record: false,
    }.block(body, 0, None)
}

// The receiver wraps a single local byte array. Only a checked writer can
// see the slice, and the caller can observe individual bytes or refill it.
pub(in crate::check::scfg::solve::call) fn local_receiver(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, fid: u32, key: u64,
) -> bool {
    if st.saturated || root_kind(key) != SC_ROOT_LOCAL || key != root_only(key)
        || direct_call_id(c, op.origin_expr) != Some(fid) { return false; }
    let Some(r) = receiver(c, op) else { return false };
    let Some(ExprRes::Local(name)) = c.expr_res.get(&r) else { return false };
    let Ty::Struct(sid) = *c.types.get(c.ty_of(r)) else { return false };
    let [field] = c.types.structs[sid.0 as usize].fields.as_slice() else { return false };
    if !matches!(c.program.arena.get_expr(r).0, Expr::Ident(_)) || facts.owns(c.ty_of(r))
        || !matches!(c.types.get(field.ty), Ty::Array { inner, .. } if *inner == c.types.u8_) { return false; }
    let Some(caller) = cfg.function(c) else { return false };
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(cfg.fn_id as usize) else { return false };
    let f = &c.fns[fid as usize];
    if caller.id != *id || !reqs.is_empty() || !ens.is_empty() || !checked(caller) || !checked(f)
        || f.recv != Some(sid) || f.params.len() != 1 || f.params[0].2 || f.default_of(0).is_some()
        || !(is_scalar_ty(c, f.ret) || f.ret == c.types.void) { return false; }
    let budget = &mut 1024;
    for d in &st.deps {
        if root_only(d.place) == key { return false; }
        if root_only(d.target) != key { continue; }
        // Evaluating r.fill copies r and then the resolved method into temporaries.
        if d.target != key || root_kind(d.place) != SC_ROOT_TEMP || d.kind != 0
            || d.address || d.conditional || d.epoch || d.carried || d.storage.is_some() { return false; }
        if cfg.ops.len() > *budget { return false; }
        *budget -= cfg.ops.len();
        if !cfg.ops.iter().any(|o| o.kind == SC_COPY
            && (place_key(cfg, o.src) == d.place || place_key(cfg, o.dst) == d.place)
            && matches!(c.expr_res.get(&ExprId(o.origin_expr)), Some(ExprRes::MethodCall { recv, func })
                if func.0 == fid && expr_key(c, cfg, *recv, 0) == key)) { return false; }
    }
    if !(Output { c, dst: Some(name), writer: Some((fid, cfg, key)), budget, record: true }).block(body, 0, None) { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    if f.id != *id || !reqs.is_empty() || !ens.is_empty() || body.is_empty() { return false; }
    Output { c, dst: Some("self"), writer: None, budget, record: true }.block(body, 0, None)
}

fn checked(f: &crate::check::FnSig) -> bool {
    !f.has_trust && !f.has_arena_trust
        && (f.declared_effects.0 | f.inferred_effects.0) & crate::types::Effects::MEM.0 == 0
}

// The raw read can write only this byte window and does not retain its pointer.
fn bounded_read(c: &Checked, sig: &crate::check::FnSig, body: &[StmtId], param: usize) -> bool {
    let [(fd, fd_ty, false), (dst, dst_ty, false)] = sig.params.as_slice() else { return false };
    if param != 1 || *fd_ty != c.types.u64_ || *dst_ty != c.types.bytes || sig.ret != c.types.i64_
        || sig.recv.is_some() || sig.recv_enum.is_some() || sig.fallible
        || sig.defaults.iter().any(Option::is_some) { return false; }
    let &[block] = body else { return false };
    let a = &c.program.arena;
    let Stmt::Trust { is_arena: false, body } = a.get_stmt(block).0 else { return false };
    let &[call] = body.as_slice() else { return false };
    let Stmt::Expr(e) = *a.get_stmt(call).0 else { return false };
    let Expr::Call { args, .. } = a.get_expr(e).0 else { return false };
    let [desc, ptr, len] = args.as_slice() else { return false };
    if !matches!(c.expr_res.get(&e), Some(ExprRes::Builtin(Builtin::Rt(crate::mir::RuntimeFn::ReadFd))))
        || args.iter().any(|arg| arg.name.is_some()) { return false; }
    let local = |id, name: &str| matches!(a.get_expr(id).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&id), Some(ExprRes::Local(s)) if s == name);
    let field = |id| matches!(a.get_expr(id).0, Expr::Field { base, .. } if local(*base, dst));
    local(desc.value, fd) && field(ptr.value) && field(len.value)
        && matches!(c.expr_res.get(&ptr.value), Some(ExprRes::SlicePtr))
        && matches!(c.expr_res.get(&len.value), Some(ExprRes::SliceLen))
}

// A byte array can encode a borrowed descriptor. Prove that the method
// only measures or writes its destination, including forwarded outputs.
fn byte_writer(c: &Checked, fid: u32, param: usize, depth: u8, budget: &mut usize) -> bool {
    let Some(sig) = c.fns.get(fid as usize) else { return false };
    let Some((dst, ty, false)) = sig.params.get(param) else { return false };
    let bytes = *ty == c.types.bytes
        || matches!(c.types.get(*ty), Ty::Slice { inner, is_const: false } if *inner == c.types.u8_);
    if depth > 24 || !bytes || depth == 0 && sig.recv.is_none() { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    if id.0 != fid || !reqs.is_empty() || !ens.is_empty() || body.is_empty() { return false; }
    if sig.has_trust { return bounded_read(c, sig, body, param); }
    checked(sig) && Output { c, dst: Some(dst), budget, writer: None, record: false }.block(body, depth, None)
}

struct Output<'a> {
    c: &'a Checked,
    dst: Option<&'a str>,
    budget: &'a mut usize,
    // In the caller, pass slices only to this method and allow comparisons of bytes and strings.
    writer: Option<(u32, &'a Scfg, u64)>,
    record: bool,
}

impl Output<'_> {
    fn dest(&self, id: ExprId) -> bool {
        matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(s)) if Some(s.as_str()) == self.dst)
            && matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
            && self.writer.is_none_or(|(_, cfg, key)| {
                cfg.expr_places.get(&id.0).is_none_or(|&p| place_key(cfg, p) == key)
            })
    }

    fn forward(&mut self, id: ExprId, param: usize, depth: u8) -> bool {
        let Some(fid) = direct_call_id(self.c, id.0) else { return false };
        let sig = &self.c.fns[fid as usize];
        let Some((_, ty, false)) = sig.params.get(param) else { return false };
        *ty == self.c.types.bytes && param == 0 && copies_bytes(self.c, fid)
            || byte_writer(self.c, fid, param, depth, self.budget)
    }

    // Only the resolved output slot can receive a window of the record.
    // Check every bound and every other argument for a second use of the record.
    fn record_output(&mut self, id: ExprId, callee: ExprId, count: usize, n: u8) -> bool {
        let c = self.c;
        let Some(ExprRes::Fn(fid) | ExprRes::MethodCall { func: fid, .. }) = c.expr_res.get(&callee)
            else { return false };
        let fid = fid.0;
        let f = &c.fns[fid as usize];
        let args = actual_args(c, id.0);
        if args.len() != count || count != f.params.len() { return false; }
        let mut seen = false;
        for a in args {
            if let Expr::Slice { base, .. } = *c.program.arena.get_expr(a.expr).0 && self.array(base) {
                if seen || a.param != Some(0) || !self.bounds(a.expr, n) { return false; }
                seen = true;
            } else if !self.expr(a.expr, n) {
                return false;
            }
        }
        seen && (copies_bytes(c, fid) || count == 1
            && matches!(c.program.arena.get_expr(callee).0, Expr::Field { .. })
            && byte_writer(c, fid, 0, 0, self.budget))
    }

    fn array(&self, id: ExprId) -> bool {
        if !self.record { return false; }
        match self.c.program.arena.get_expr(id).0 {
            Expr::Field { base, .. } => self.dest(*base) && matches!(self.c.expr_res.get(&id), Some(ExprRes::FieldAccess(_, 0))),
            Expr::Ident(_) => self.writer.is_none() && matches!(self.c.expr_res.get(&id), Some(ExprRes::SelfField(_, 0))),
            _ => false,
        }
    }

    fn slice(&self, id: ExprId) -> bool {
        matches!(self.c.program.arena.get_expr(id).0, Expr::Slice { base, .. } if self.dest(*base))
    }

    fn bounds(&mut self, id: ExprId, n: u8) -> bool {
        let Expr::Slice { start, end, .. } = *self.c.program.arena.get_expr(id).0 else { return false };
        start.is_none_or(|e| self.expr(e, n)) && end.is_none_or(|e| self.expr(e, n))
    }

    fn operand(&mut self, id: ExprId, n: u8, equality: bool) -> bool {
        let c = self.c;
        // A comparison copies one byte. The index can still expose the array.
        if self.writer.is_some() && !self.record && c.ty_of(id) == c.types.u8_
            && let Expr::Index { base, idx, .. } = *c.program.arena.get_expr(id).0 && self.dest(base) {
            return self.expr(idx, n);
        }
        if equality && self.writer.is_some() && let Expr::Cast { inner, .. } = *c.program.arena.get_expr(id).0
            && c.ty_of(id) == c.types.str_ && self.slice(inner) {
            return self.bounds(inner, n);
        }
        self.expr(id, n)
    }

    fn expr(&mut self, id: ExprId, d: u8) -> bool {
        if d > 24 || *self.budget == 0 { return false; }
        *self.budget -= 1;
        let n = d + 1;
        let c = self.c;
        match c.program.arena.get_expr(id).0 {
            Expr::Ident(_) => !self.dest(id) && !self.array(id),
            Expr::AddrOf(_) if self.record => false,
            Expr::Index { base, idx, .. } if self.writer.is_some() && self.array(*base) => self.expr(*idx, n),
            Expr::Int(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::None => true,
            Expr::Field { base, .. } if self.dest(*base) =>
                matches!(c.expr_res.get(&id), Some(ExprRes::SliceLen)),
            Expr::Field { base, .. } | Expr::Unary { inner: base, .. } | Expr::Try(base) | Expr::Deref(base)
                | Expr::AddrOf(base) | Expr::Cast { inner: base, .. } => self.expr(*base, n),
            Expr::Binary { op, lhs, rhs } if op.is_cmp() => {
                let equality = matches!(op, BinOp::Eq | BinOp::Ne);
                self.operand(*lhs, n, equality) && self.operand(*rhs, n, equality)
            }
            Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. }
                | Expr::Coalesce { lhs, rhs } => self.expr(*lhs, n) && self.expr(*rhs, n),
            Expr::Slice { base, .. } => self.expr(*base, n) && self.bounds(id, n),
            Expr::ArrayLit(items) => items.iter().all(|&e| self.expr(e, n)),
            Expr::StructLit { fields, .. } => fields.iter().all(|f| self.expr(f.value, n)),
            Expr::Catch { inner, arms, .. } => self.expr(*inner, n)
                && arms.iter().all(|a| self.block(&a.body, n, a.bind.as_deref())),
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } => elifs.is_empty()
                && (cond_bind.is_none() || self.writer.is_some())
                && self.expr(*cond, n) && self.block(then_body, n, None) && self.block(else_body, n, None),
            Expr::Call { callee, args, .. } => {
                if self.record && let Some((fid, cfg, key)) = self.writer
                    && let Expr::Field { base, .. } = c.program.arena.get_expr(*callee).0 && self.dest(*base) {
                    if direct_call_id(c, id.0) != Some(fid) || args.len() != 1 { return false; }
                    let arg = args[0].value;
                    if let Expr::AddrOf(src) = *c.program.arena.get_expr(arg).0 {
                        let other = expr_key(c, cfg, src, 0);
                        return matches!(c.program.arena.get_expr(src).0, Expr::Ident(_))
                            && matches!(c.expr_res.get(&src), Some(ExprRes::Local(_)))
                            && root_kind(other) == SC_ROOT_LOCAL && other != key;
                    }
                    return self.expr(arg, n);
                }
                if !self.expr(*callee, n) { return false; }
                if let Some((fid, _, _)) = self.writer {
                    let mut seen = false;
                    return args.iter().enumerate().all(|(i, a)| {
                        if !self.slice(a.value) { return self.expr(a.value, n); }
                        if seen || direct_call_id(c, id.0) != Some(fid)
                            || self.record && args.len() != 1 { return false; }
                        let mut values = actual_args(c, id.0);
                        if values.len() != args.len() || values.nth(i).and_then(|v| v.param) != Some(0) {
                            return false;
                        }
                        seen = true;
                        self.bounds(a.value, n)
                    });
                }
                if self.record { return self.record_output(id, *callee, args.len(), n); }
                let mut values = actual_args(c, id.0);
                matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. }))
                    && values.len() == args.len()
                    && values.all(|v| {
                        let window = self.slice(v.expr);
                        if !window && !self.dest(v.expr) { return self.expr(v.expr, n); }
                        (!window || self.bounds(v.expr, n))
                            && v.param.is_some_and(|param| self.forward(id, param, n))
                    })
            }
            _ => false,
        }
    }

    fn block(&mut self, body: &[StmtId], d: u8, bind: Option<&str>) -> bool {
        if d > 24 || body.len() > *self.budget { return false; }
        *self.budget -= body.len();
        let n = d + 1;
        // Only the caller has a lowered graph. Track formal shadows lexically in forwarded methods.
        let outer = self.dst;
        if self.writer.is_none() && bind == self.dst { self.dst = None; }
        let ok = body.iter().all(|&s| match self.c.program.arena.get_stmt(s).0 {
            Stmt::Expr(e) | Stmt::Return(Some(e)) | Stmt::IncDec { target: e, .. } => self.expr(*e, n),
            Stmt::Fail(_) => !self.c.program.arena.fail_payloads.contains_key(&s),
            Stmt::Guard { cond, action: GuardAction::Fail(_) } if self.writer.is_none() && !self.record => {
                !self.c.program.arena.fail_payloads.contains_key(&s) && self.expr(*cond, n)
            }
            Stmt::DeclVar { name, value, .. } => {
                if value.is_some_and(|v| !self.expr(v, n)) { return false; }
                if self.writer.is_none() && self.dst == Some(name.as_str()) { self.dst = None; }
                true
            }
            Stmt::UseBind { value, .. } if self.writer.is_some() && !self.record => {
                !matches!(self.c.types.get(self.c.ty_of(*value)), Ty::Ptr { .. }) && self.expr(*value, n)
            }
            Stmt::Assign { target, value, op } => {
                let ok = match *self.c.program.arena.get_expr(*target).0 {
                    Expr::Index { base, idx, .. } if self.writer.is_none()
                        && *op == AssignOp::Set && (self.dest(base) || self.array(base)) => self.expr(idx, n),
                    _ => self.expr(*target, n),
                };
                ok && self.expr(*value, n)
            }
            Stmt::While { bind: None, cond, invs, body } if self.writer.is_none() && !self.record => {
                invs.is_empty() && self.expr(*cond, n) && self.block(body, n, None)
            }
            Stmt::ForRange { start, end, filter, invs, body, .. } if self.writer.is_some() => {
                self.expr(*start, n) && self.expr(*end, n) && filter.is_none_or(|e| self.expr(e, n))
                    && invs.iter().all(|&e| self.expr(e, n)) && self.block(body, n, None)
            }
            Stmt::If { cond_bind, cond, then_body, elifs, else_body } => elifs.is_empty()
                && (cond_bind.is_none() || self.writer.is_some())
                && self.expr(*cond, n) && self.block(then_body, n, None) && self.block(else_body, n, None),
            _ => false,
        });
        self.dst = outer;
        ok
    }
}
