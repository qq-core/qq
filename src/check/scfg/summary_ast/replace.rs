//! A direct close followed by replacement of the whole pointee.
use super::*;
use crate::ast::AssignOp;
use crate::types::Effects;

struct Continuation<'a> {
    c: &'a Checked,
    param: &'a str,
    budget: u32,
}

impl Continuation<'_> {
    fn step(&mut self) -> bool {
        if self.budget == 0 { return false; }
        self.budget -= 1;
        true
    }

    fn local(&self, id: ExprId) -> Option<&str> {
        match self.c.expr_res.get(&id) {
            Some(ExprRes::Local(name)) if matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_)) => Some(name),
            _ => None,
        }
    }

    fn value(&mut self, id: ExprId) -> bool {
        if !self.step() { return false; }
        let c = self.c;
        if matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. } | Ty::FnPtr { .. } | Ty::Closure { .. } | Ty::Iface(_)) {
            return false;
        }
        match c.program.arena.get_expr(id).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::None | Expr::DotIdent(_) => true,
            Expr::Ident(name) => name != self.param,
            Expr::Unary { inner, .. } | Expr::Field { base: inner, .. } => self.value(*inner),
            Expr::Cast { inner, .. } => is_scalar(c, c.ty_of(id)) && is_scalar(c, c.ty_of(*inner)) && self.value(*inner),
            Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. } => self.value(*lhs) && self.value(*rhs),
            Expr::Call { args, .. } => {
                let Some(ExprRes::Fn(fid)) = super::super::summary::resolved_call(c, id.0) else { return false };
                let f = &c.fns[fid.0 as usize];
                let allowed = Effects::ALLOC.union(Effects::PANIC).union(Effects::DIV);
                !f.fallible && !f.has_trust && f.recv.is_none() && f.recv_enum.is_none() && args.len() == f.params.len()
                    && f.declared_effects.union(f.inferred_effects).diff(allowed).is_empty()
                    && c.fn_bodies.get(fid.0 as usize).is_some_and(|(body_fid, _, req, ens, _)|
                        body_fid == fid && req.is_empty() && ens.is_empty())
                    && f.params.iter().all(|(_, ty, _)| is_scalar(c, *ty) || matches!(c.types.get(*ty), Ty::Str))
                    && args.iter().all(|a| self.value(a.value))
            }
            _ => false,
        }
    }

    // A record initializer can leave the function before the store through any field.
    fn replacement(&mut self, id: ExprId) -> bool {
        match self.c.program.arena.get_expr(id).0 {
            Expr::StructLit { fields, .. } => self.step() && fields.iter().all(|f| self.value(f.value)),
            _ => self.value(id),
        }
    }

    fn scalar_storage(&self, ty: TyId) -> bool {
        let c = self.c;
        match *c.types.get(ty) {
            Ty::Array { inner, .. } => is_scalar(c, inner),
            Ty::Struct(_) => c.vec_buf_elem(ty).is_some_and(|(_, _, inner)| is_scalar(c, inner)),
            _ => is_scalar(c, ty),
        }
    }

    fn write(&mut self, id: ExprId) -> bool {
        let c = self.c;
        if let Expr::Index { base, idx, .. } = *c.program.arena.get_expr(id).0 {
            return is_scalar(c, c.ty_of(id)) && self.scalar_storage(c.ty_of(base))
                && self.local(base).is_some_and(|n| n != self.param) && self.value(idx);
        }
        self.local(id).is_some_and(|n| n != self.param) && self.scalar_storage(c.ty_of(id))
    }

    fn reaches_next(&mut self, st: &Stmt) -> bool {
        if !self.step() { return false; }
        match st {
            Stmt::DeclVar { name, value, .. } => name != self.param && value.is_none_or(|v| self.value(v)),
            Stmt::Assign { target, value, .. } => self.write(*target) && self.value(*value),
            Stmt::ForRange { var, start, end, filter: None, invs, body, .. } => {
                var != self.param && invs.is_empty() && self.value(*start) && self.value(*end)
                    && body.iter().all(|&id| self.reaches_next(self.c.program.arena.get_stmt(id).0))
            }
            _ => false,
        }
    }
}

impl Walk<'_> {
    // Only a standalone call can rely on subsequent statements in its block.
    pub(super) fn statement_expr(&mut self, id: ExprId, next: &[StmtId]) -> Mask {
        if let Expr::Call { callee, ref args, .. } = *self.c.program.arena.get_expr(id).0 {
            self.call(id, callee, args, next);
        } else {
            self.expr(id);
        }
        EMPTY
    }

    // Keep the close if control can leave before replacing the same whole owner.
    pub(super) fn replaces(&self, base: ExprId, next: &[StmtId]) -> bool {
        if next.is_empty() || !self.direct_param(base) || self.receiver_ident(base) { return false; }
        let c = self.c;
        let Some(ExprRes::Local(param)) = c.expr_res.get(&base) else { return false };
        if !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_)) { return false; }
        let Ty::Ptr { inner, is_const: false } = *c.types.get(c.ty_of(base)) else { return false };
        let mut proof = Continuation { c, param, budget: 128 };
        for &sid in next {
            let st = c.program.arena.get_stmt(sid).0;
            if let Stmt::Assign { target, op: AssignOp::Set, value } = *st
                && let Expr::Deref(ptr) = *c.program.arena.get_expr(target).0
                && proof.local(ptr) == Some(param)
            {
                let rhs = c.program.arena.get_expr(value).0;
                let rhs_ty = c.ty_of(value);
                let supported = match rhs {
                    Expr::None => matches!(c.types.get(inner), Ty::Opt(_)),
                    _ => (rhs_ty == inner || matches!(*c.types.get(inner), Ty::Opt(payload) if rhs_ty == payload))
                        && (proof.local(value).is_some() || matches!(rhs, Expr::Call { .. } | Expr::StructLit { .. })),
                };
                return supported && self.facts.owns(inner) && proof.replacement(value)
                    && crate::check::safety_util::is_send_ty(&c.types, &c.program.modules, inner, &mut Vec::new());
            }
            if !proof.reaches_next(st) { return false; }
        }
        false
    }
}
