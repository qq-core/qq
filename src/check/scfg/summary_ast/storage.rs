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

// The pointer and length must come from the same local string.
pub(super) fn string_bytes(c: &Checked, source: ExprId, count: ExprId) -> Option<ExprId> {
    let expr = |id| c.program.arena.get_expr(id).0;
    let (Expr::Field { base, .. }, Expr::Field { base: other, .. }) = (expr(source), expr(count)) else { return None };
    let name = Copy::local(c, *base)?;
    (c.ty_of(*base) == c.types.str_ && matches!(c.expr_res.get(&source), Some(ExprRes::SlicePtr))
        && matches!(c.expr_res.get(&count), Some(ExprRes::SliceLen)) && Copy::local(c, *other) == Some(name)).then_some(*base)
}

// Find the initializer in an enclosing block of the exact copy site.
fn destination_init(c: &Checked, body: &[StmtId], dest: ExprId, name: &str, mut init: Option<ExprId>, fuel: &mut u16) -> Option<ExprId> {
    let arena = &c.program.arena;
    for &sid in body {
        *fuel = fuel.checked_sub(1)?;
        match arena.get_stmt(sid).0 {
            Stmt::Expr(e) if matches!(arena.get_expr(*e).0, Expr::Call { args, .. } if args.first().is_some_and(|a| a.value == dest)) => return init,
            Stmt::Assign { target, op, value } if Copy::local(c, *target) == Some(name) => init = (*op == AssignOp::Set).then_some(*value),
            Stmt::DeclVar { name: n, value, .. } if n == name => init = *value,
            Stmt::UseBind { name: n, .. } if n == name => init = None,
            Stmt::Unpack { names, .. } if names.iter().any(|n| n == name) => init = None,
            Stmt::If { cond_bind, then_body, elifs, else_body, .. } => {
                if cond_bind.as_deref() != Some(name)
                    && let Some(value) = destination_init(c, then_body, dest, name, init, fuel) { return Some(value); }
                for (bind, _, block) in elifs {
                    if bind.as_deref() != Some(name)
                        && let Some(value) = destination_init(c, block, dest, name, init, fuel) { return Some(value); }
                }
                if let Some(value) = destination_init(c, else_body, dest, name, init, fuel) { return Some(value); }
            }
            Stmt::While { bind, body, .. } if bind.as_deref() != Some(name) => {
                if let Some(value) = destination_init(c, body, dest, name, init, fuel) { return Some(value); }
            }
            Stmt::ForRange { var, body, .. } if var != name => {
                if let Some(value) = destination_init(c, body, dest, name, init, fuel) { return Some(value); }
            }
            Stmt::ForIter { var, idx_var, body, .. } if var != name && idx_var.as_deref() != Some(name) => {
                if let Some(value) = destination_init(c, body, dest, name, init, fuel) { return Some(value); }
            }
            _ => {}
        }
    }
    None
}

struct ByteReturn<'a> { c: &'a Checked, fuel: u16 }

impl ByteReturn<'_> {
    fn step(&mut self) -> bool {
        if self.fuel == 0 { return false; }
        self.fuel -= 1;
        true
    }

    // Compound expressions can return from the enclosing function.
    fn operand(&mut self, id: ExprId) -> bool {
        if !self.step() { return false; }
        match self.c.program.arena.get_expr(id).0 {
            Expr::Ident(_) | Expr::Int(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) => true,
            Expr::Field { base, .. } | Expr::Deref(base) | Expr::AddrOf(base) | Expr::Cast { inner: base, .. }
            | Expr::Unary { inner: base, .. } => self.operand(*base),
            Expr::Binary { lhs, rhs, .. } => self.operand(*lhs) && self.operand(*rhs),
            Expr::Call { callee, args, .. } => self.operand(*callee) && args.iter().all(|arg| self.operand(arg.value)),
            _ => false,
        }
    }

    fn byte_ptr(&self, ty: TyId) -> bool {
        matches!(self.c.types.get(ty), Ty::Ptr { inner, .. } if *inner == self.c.types.u8_)
    }

    fn value(&mut self, id: ExprId, allow_null: bool) -> bool {
        if !self.step() || !self.byte_ptr(self.c.ty_of(id)) { return false; }
        let c = self.c;
        let expr = |e| c.program.arena.get_expr(e).0;
        match *expr(id) {
            Expr::Cast { inner, .. } => allow_null && matches!(expr(inner), Expr::Int(0)),
            Expr::Binary { op: BinOp::Add | BinOp::Sub, lhs, rhs } =>
                c.types.is_int(c.ty_of(rhs)) && self.value(lhs, false) && self.operand(rhs),
            Expr::Field { base, ref name } if name == "ptr" => matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(_, 0)))
                && c.vec_buf_elem(c.ty_of(base)).is_some_and(|(_, _, elem)| elem == c.types.u8_)
                && self.operand(base),
            _ => false,
        }
    }

    fn block(&mut self, body: &[StmtId], tail: bool) -> bool {
        if tail && body.is_empty() { return false; }
        for (i, &sid) in body.iter().enumerate() {
            if !self.step() { return false; }
            let last = tail && i + 1 == body.len();
            let ok = match *self.c.program.arena.get_stmt(sid).0 {
                Stmt::Return(Some(e)) => self.value(e, true),
                Stmt::Expr(e) => if last { self.value(e, true) } else { self.operand(e) },
                Stmt::If { cond, ref then_body, ref elifs, ref else_body, .. } =>
                    self.operand(cond) && self.block(then_body, last) && self.block(else_body, last)
                        && elifs.iter().all(|(_, e, b)| self.operand(*e) && self.block(b, last)),
                Stmt::Guard { cond, action: GuardAction::Return(Some(e)) } if !last => self.operand(cond) && self.value(e, true),
                _ => false,
            };
            if !ok { return false; }
        }
        true
    }
}

// An exact string byte copy into this storage cannot retain a descriptor.
pub(super) fn returned_byte_storage(w: &Walk<'_>, dest: ExprId) -> bool {
    let c = w.c;
    let Some(name) = Copy::local(c, dest) else { return false };
    let Some((owner, _, _, _, body)) = c.fn_bodies.get(w.fid as usize) else { return false };
    if *owner != w.sig.id { return false; }
    let Some(init) = destination_init(c, body, dest, name, None, &mut 512) else { return false };
    let Some(ExprRes::Fn(fid)) = resolved_call(c, init.0) else { return false };
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    let f = &c.fns[fid.0 as usize];
    let mut proof = ByteReturn { c, fuel: 128 };
    id == fid && !f.fallible && !f.has_trust && reqs.is_empty() && ensures.is_empty()
        && proof.byte_ptr(f.ret) && proof.block(body, true) && close::stability::stable_local(w, name)
}
