//! Distinguish plain byte output from a stored descriptor. Keep the loan on any unknown use.
use super::*;
use crate::ast::{AssignOp, BinOp, Stmt};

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
    let budget = &mut 1024;
    byte_writer(c, fid, 0, budget) && Output {
        c, dst: Some(name), writer: Some((fid, cfg, key)), budget,
    }.block(body, 0, None)
}

// A byte array can encode a borrowed descriptor. Prove that the method
// only measures or writes its destination, including forwarded outputs.
fn byte_writer(c: &Checked, fid: u32, depth: u8, budget: &mut usize) -> bool {
    let Some(sig) = c.fns.get(fid as usize) else { return false };
    let [(dst, ty, false)] = sig.params.as_slice() else { return false };
    if depth > 24 || *ty != c.types.bytes || sig.recv.is_none() || sig.has_trust || sig.has_arena_trust
        || (sig.declared_effects.0 | sig.inferred_effects.0) & crate::types::Effects::MEM.0 != 0 { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    id.0 == fid && reqs.is_empty() && ens.is_empty() && !body.is_empty()
        && Output { c, dst: Some(dst), budget, writer: None }.block(body, depth, None)
}

struct Output<'a> {
    c: &'a Checked,
    dst: Option<&'a str>,
    budget: &'a mut usize,
    // In the caller, only pass slices to this method or compare their bytes as strings.
    writer: Option<(u32, &'a Scfg, u64)>,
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
        if sig.params.get(param).is_none_or(|p| p.1 != self.c.types.bytes || p.2) { return false; }
        let module = crate::check::safety_util::std_short_name(&self.c.program.modules, sig.module);
        // A named argument can supply the byte destination before the file descriptor.
        if param != 0 {
            return param == 1 && module == Some("io") && sig.name == "read_bytes_fd"
                && sig.recv.is_none() && sig.recv_enum.is_none() && sig.params.len() == 2
                && sig.fallible && sig.ret == self.c.types.u64_
                && sig.params[0].1 == self.c.types.u64_ && !sig.params[0].2;
        }
        matches!((module, sig.name.as_str()), (Some("bytes"), "copy_slice") | (Some("io"), "read_stdin_bytes")
            | (Some("fs"), "read" | "read_into")) || byte_writer(self.c, fid, depth, self.budget)
    }

    fn slice(&self, id: ExprId) -> bool {
        matches!(self.c.program.arena.get_expr(id).0, Expr::Slice { base, .. } if self.dest(*base))
    }

    fn bounds(&mut self, id: ExprId, n: u8) -> bool {
        let Expr::Slice { start, end, .. } = *self.c.program.arena.get_expr(id).0 else { return false };
        start.is_none_or(|e| self.expr(e, n)) && end.is_none_or(|e| self.expr(e, n))
    }

    fn operand(&mut self, id: ExprId, n: u8) -> bool {
        let c = self.c;
        if self.writer.is_some() && let Expr::Cast { inner, .. } = *c.program.arena.get_expr(id).0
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
            Expr::Ident(_) => !self.dest(id),
            Expr::Int(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::None => true,
            Expr::Field { base, .. } if self.dest(*base) =>
                matches!(c.expr_res.get(&id), Some(ExprRes::SliceLen)),
            Expr::Field { base, .. } | Expr::Unary { inner: base, .. } | Expr::Try(base)
                | Expr::AddrOf(base) | Expr::Cast { inner: base, .. } => self.expr(*base, n),
            Expr::Binary { op: BinOp::Eq | BinOp::Ne, lhs, rhs } => self.operand(*lhs, n) && self.operand(*rhs, n),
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
                if !self.expr(*callee, n) { return false; }
                if let Some((fid, _, _)) = self.writer {
                    return args.iter().all(|a| if self.slice(a.value) {
                        args.len() == 1 && direct_call_id(c, id.0) == Some(fid) && self.bounds(a.value, n)
                    } else { self.expr(a.value, n) });
                }
                let mut values = actual_args(c, id.0);
                matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. }))
                    && values.len() == args.len()
                    && values.all(|v| if self.dest(v.expr) {
                        v.param.is_some_and(|param| self.forward(id, param, n))
                    } else { self.expr(v.expr, n) })
            }
            _ => false,
        }
    }

    fn block(&mut self, body: &[crate::ast::StmtId], d: u8, bind: Option<&str>) -> bool {
        if d > 24 || body.len() > *self.budget { return false; }
        *self.budget -= body.len();
        let n = d + 1;
        // Only the caller has a lowered graph. Track formal shadows lexically in forwarded methods.
        let outer = self.dst;
        if self.writer.is_none() && bind == self.dst { self.dst = None; }
        let ok = body.iter().all(|&s| match self.c.program.arena.get_stmt(s).0 {
            Stmt::Expr(e) | Stmt::Return(Some(e)) | Stmt::IncDec { target: e, .. } => self.expr(*e, n),
            Stmt::DeclVar { name, value, .. } => {
                if value.is_some_and(|v| !self.expr(v, n)) { return false; }
                if self.writer.is_none() && self.dst == Some(name.as_str()) { self.dst = None; }
                true
            }
            Stmt::Assign { target, value, op } => {
                let ok = match *self.c.program.arena.get_expr(*target).0 {
                    Expr::Index { base, idx, .. } if self.writer.is_none()
                        && *op == AssignOp::Set && self.dest(base) => self.expr(idx, n),
                    _ => self.expr(*target, n),
                };
                ok && self.expr(*value, n)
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
