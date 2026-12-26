//! Recognize local byte pointers that only cache a buffer and an input string.
use super::*;
use crate::ast::{AssignOp, BinOp};

struct Copy<'a> {
    c: &'a Checked,
    owner: &'a str,
    sig: &'a FnSig,
    dst: &'a str,
    src: &'a str,
    dest_site: ExprId,
    source_site: ExprId,
    bound: bool,
    source: bool,
    dst_seen: bool,
    src_seen: bool,
    in_trust: bool,
    in_operand: bool,
    found: bool,
    budget: usize,
}

impl Copy<'_> {
    fn local(c: &Checked, e: ExprId) -> Option<&str> {
        match c.expr_res.get(&e) {
            Some(ExprRes::Local(name)) if matches!(c.program.arena.get_expr(e).0, Expr::Ident(_)) => Some(name),
            _ => None,
        }
    }

    fn pointer(c: &Checked, mut e: ExprId) -> Option<ExprId> {
        for _ in 0..16 {
            if !matches!(c.types.get(c.ty_of(e)), Ty::Ptr { inner, .. } if *inner == c.types.u8_) { return None; }
            match *c.program.arena.get_expr(e).0 {
                Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } if c.types.is_int(c.ty_of(rhs)) => e = lhs,
                Expr::Ident(_) => return Some(e),
                _ => return None,
            }
        }
        None
    }

    fn input(&self, name: &str) -> bool {
        self.sig.params.iter().any(|(n, ty, _)| n == name && *ty == self.c.types.str_)
    }

    fn init(&self, e: ExprId, input: bool) -> bool {
        let c = self.c;
        let e = match *c.program.arena.get_expr(e).0 {
            Expr::Cast { inner, .. } if input && matches!(c.types.get(c.ty_of(e)), Ty::Ptr { inner, is_const: true } if *inner == c.types.u8_) => inner,
            _ => e,
        };
        let Expr::Field { base, ref name } = *c.program.arena.get_expr(e).0 else { return false };
        if name != "ptr" { return false; }
        if input {
            Self::local(c, base).is_some_and(|name| self.input(name))
                && c.ty_of(base) == c.types.str_ && matches!(c.expr_res.get(&e), Some(ExprRes::SlicePtr))
        } else {
            Self::local(c, base) == Some(self.owner) && matches!(c.expr_res.get(&e), Some(ExprRes::FieldAccess(_, 0)))
        }
    }

    fn offset(&mut self, mut e: ExprId, name: &str, depth: usize) -> bool {
        let c = self.c;
        let Some(base) = Self::pointer(c, e) else { return false };
        if Self::local(c, base) != Some(name) { return false; }
        while e != base {
            let Expr::Binary { lhs, rhs, .. } = *c.program.arena.get_expr(e).0 else { return false };
            if !self.operand(rhs, depth + 1) { return false; }
            e = lhs;
        }
        true
    }

    fn branches(&mut self, p: IfParts<'_>, depth: usize, seek_trust: bool) -> bool {
        if p.cond_bind.is_some() || !self.read(p.cond, depth) || !self.block(p.then_body, depth, false, seek_trust) {
            return false;
        }
        for (bind, cond, body) in p.elifs {
            if seek_trust && self.found { return true; }
            if bind.is_some() || !self.read(*cond, depth) || !self.block(body, depth, false, seek_trust) { return false; }
        }
        (seek_trust && self.found) || self.block(p.else_body, depth, false, seek_trust)
    }

    fn operand(&mut self, id: ExprId, depth: usize) -> bool {
        let prev = self.in_operand;
        self.in_operand = true;
        let ok = self.read(id, depth);
        self.in_operand = prev;
        ok
    }

    fn read(&mut self, id: ExprId, depth: usize) -> bool {
        if depth > 32 || self.budget == 0 { return false; }
        self.budget -= 1;
        let c = self.c;
        let next = depth + 1;
        match c.program.arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Char(_) | Expr::Bool(_) | Expr::Str(_) => true,
            Expr::Ident(_) => !matches!(Self::local(c, id), Some(n) if n == self.owner || (self.bound && n == self.dst)),
            Expr::Field { base, name } if Self::local(c, *base) == Some(self.owner) => matches!(name.as_str(), "len" | "cap"),
            Expr::Field { base, .. } | Expr::Unary { inner: base, .. } | Expr::Cast { inner: base, .. } => self.read(*base, next),
            Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. } => self.read(*lhs, next) && self.read(*rhs, next),
            Expr::ChainedCmp { vals, .. } => vals.iter().all(|&e| self.read(e, next)),
            Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } if !self.in_operand =>
                self.branches(IfParts { cond_bind, cond: *cond, then_body, elifs, else_body }, next, false),
            Expr::Call { args, .. } if !self.in_operand => matches!(resolved_call(c, id.0), Some(ExprRes::Fn(_) | ExprRes::Builtin(Builtin::Rt(crate::mir::RuntimeFn::Ctz))))
                && args.iter().all(|a| self.read(a.value, next)),
            _ => false,
        }
    }

    fn assignment(&mut self, target: ExprId, op: AssignOp, value: ExprId, depth: usize, top: bool) -> bool {
        let c = self.c;
        match c.program.arena.get_expr(target).0 {
            Expr::Ident(n) if n == self.dst && (top || self.bound) => {
                if op != AssignOp::Set || (!self.bound && self.dst_seen)
                    || Self::local(c, target).is_none() || !self.init(value, false) { return false; }
                self.bound = true;
                true
            }
            Expr::Ident(n) if n == self.src && (self.source || top || (self.in_trust && self.init(value, true))) => {
                if op != AssignOp::Set || self.source || self.src_seen
                    || Self::local(c, target).is_none() || !self.init(value, true) { return false; }
                self.source = true;
                true
            }
            Expr::Ident(n) => {
                if !((n == "_" || Self::local(c, target).is_some())
                    && n != self.owner && !self.input(n) && (depth != 1 || (n != self.dst && n != self.src))
                    && self.read(value, depth)) { return false; }
                self.dst_seen |= n == self.dst;
                self.src_seen |= n == self.src;
                true
            }
            Expr::Field { base, name } => name == "len" && Self::local(c, *base) == Some(self.owner) && self.read(value, depth),
            Expr::Index { base, idx, .. } => self.bound && Self::local(c, *base) == Some(self.dst)
                && self.operand(*idx, depth) && self.operand(value, depth),
            _ => false,
        }
    }

    fn statement_expr(&mut self, id: ExprId, next: Option<StmtId>, depth: usize) -> bool {
        let c = self.c;
        let Expr::Call { callee, args, .. } = c.program.arena.get_expr(id).0 else { return self.read(id, depth) };
        if matches!(resolved_call(c, id.0), Some(ExprRes::Builtin(Builtin::MemCopy))) {
            let [d, s, n] = args.as_slice() else { return false };
            if !self.bound || !self.offset(d.value, self.dst, depth) || !self.operand(n.value, depth) { return false; }
            if d.value != self.dest_site || s.value != self.source_site {
                // Neighboring copies keep their own retained edges unless proved separately.
                return Self::pointer(c, s.value).is_some() && self.operand(s.value, depth);
            }
            if !self.source || !self.offset(s.value, self.src, depth) { return false; }
            self.found = true;
            return true;
        }
        if let Expr::Field { base, name } = c.program.arena.get_expr(*callee).0
            && Self::local(c, *base) == Some(self.owner) {
            let Some(fid) = direct_call_id(c, id.0) else { return false };
            let f = &c.fns[fid as usize];
            let Some((sid, _, _)) = c.vec_buf_elem(c.ty_of(*base)) else { return false };
            if name != "reserve" || f.recv != Some(sid) || f.module != c.types.structs[sid.0 as usize].module
                || args.len() != 1 || !self.read(args[0].value, depth) { return false; }
            return !self.bound || next.is_some_and(|sid| matches!(c.program.arena.get_stmt(sid).0,
                Stmt::Assign { target, .. } if Self::local(c, *target) == Some(self.dst)));
        }
        self.read(id, depth)
    }

    fn block(&mut self, body: &[StmtId], depth: usize, top: bool, seek_trust: bool) -> bool {
        let entry = (self.bound, self.source, self.dst_seen, self.src_seen);
        let ok = self.walk_block(body, depth, top, seek_trust);
        (self.bound, self.source, self.dst_seen, self.src_seen) = entry;
        ok
    }

    fn walk_block(&mut self, body: &[StmtId], depth: usize, top: bool, seek_trust: bool) -> bool {
        if depth > 32 || body.len() > self.budget { return false; }
        self.budget -= body.len();
        let c = self.c;
        let d = depth + 1;
        for (i, &sid) in body.iter().enumerate() {
            let ok = match c.program.arena.get_stmt(sid).0 {
                Stmt::Assign { target, op, value } => self.assignment(*target, *op, *value, d, top),
                Stmt::Expr(e) => self.statement_expr(*e, body.get(i + 1).copied(), d),
                Stmt::Break | Stmt::Continue | Stmt::Return(None) => true,
                Stmt::IncDec { target, .. } => is_scalar(c, c.ty_of(*target)) && self.read(*target, d),
                Stmt::If { cond_bind, cond, then_body, elifs, else_body } =>
                    self.branches(IfParts { cond_bind, cond: *cond, then_body, elifs, else_body }, d, seek_trust),
                Stmt::While { bind: None, cond, invs, body } =>
                    invs.is_empty() && self.read(*cond, d) && self.block(body, d, false, false),
                Stmt::Trust { body, .. } if seek_trust => {
                    self.in_trust = true;
                    let ok = self.block(body, d, true, false) && self.found;
                    self.in_trust = false;
                    return ok;
                }
                _ => false,
            };
            if !ok { return false; }
            if seek_trust && self.found { return true; }
        }
        true
    }
}

// Check all writes in the lexical block before publishing a summary edge.
// A later reassignment on a loop back edge can reach an earlier copy.
pub(super) fn local_bytes(w: &Walk<'_>, dest: ExprId, source: ExprId) -> bool {
    let c = w.c;
    let Some(d) = Copy::pointer(c, dest).and_then(|e| Copy::local(c, e)) else { return false };
    let Some(s) = Copy::pointer(c, source).and_then(|e| Copy::local(c, e)) else { return false };
    if d == s || w.sig.recv.is_some() || w.sig.recv_enum.is_some() { return false; }
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(w.fid as usize) else { return false };
    if id.0 != w.fid || !reqs.is_empty() || !ensures.is_empty() { return false; }
    let mut owner = None;
    let mut has_input = false;
    for (name, ty, _) in &w.sig.params {
        if name == d || name == s { return false; }
        if *ty == c.types.str_ { has_input = true; }
        else if owner.is_none() && c.is_str_buf_ty(*ty) && matches!(c.types.get(*ty), Ty::Ptr { is_const: false, .. }) {
            owner = Some(name.as_str());
        } else if !is_scalar(c, *ty) { return false; }
    }
    let Some(owner) = owner.filter(|_| has_input) else { return false };
    let mut proof = Copy {
        c, owner, sig: w.sig, dst: d, src: s, dest_site: dest, source_site: source,
        bound: false, source: false, dst_seen: false, src_seen: false, in_trust: false, in_operand: false,
        found: false, budget: 512,
    };
    proof.block(body, 0, false, true) && proof.found
}
