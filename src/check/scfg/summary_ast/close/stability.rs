//! A definite close requires the original parameter binding.
use super::*;
use crate::ast::visit::Visit;
use crate::ast::{Arena, AssignOp};
use crate::types::TyId;

struct Writes<'a> {
    c: &'a Checked,
    name: &'a str,
    locals: Vec<&'a str>,
    found: bool,
    sole_read: Option<ExprId>,
    local: bool,
    scalar_fields: bool,
}

impl Writes<'_> {
    fn targets(&self, id: ExprId) -> bool {
        matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(name)) if name == self.name)
            && (self.local || !self.locals.contains(&self.name))
    }
}

impl<'a> Visit<'a> for Writes<'a> {
    fn arena(&self) -> &'a Arena { &self.c.program.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, name: &'a str) {
        if self.local && name == self.name && !self.locals.contains(&name) { self.bind(name); }
    }

    fn unpack(&mut self, name: &'a str) {
        self.found |= name == self.name && (self.local || !self.locals.contains(&name));
    }

    fn block(&mut self, body: &[StmtId]) {
        let scope = self.locals.len();
        for &id in body {
            match self.arena().get_stmt(id).0 {
                Stmt::Assign { target, op: AssignOp::Set, value } if self.scalar_fields
                    && is_scalar(self.c, self.c.ty_of(*target))
                    && matches!(self.c.expr_res.get(target), Some(ExprRes::FieldAccess(..)))
                    && matches!(self.arena().get_expr(*target).0, Expr::Field { base, .. } if self.targets(*base)) => {
                    self.expr(*value);
                    if self.found { break; }
                    continue;
                }
                Stmt::IncDec { target, .. } if self.targets(*target) => self.found = true,
                Stmt::Assign { target, .. } if self.targets(*target) => {
                    self.found = !self.local || self.locals.contains(&self.name);
                }
                _ => {}
            }
            if self.found { break; }
            self.walk_block(&[id]);
        }
        self.locals.truncate(scope);
    }

    fn expr(&mut self, id: ExprId) {
        if self.found || self.sole_read == Some(id) { return; }
        if self.sole_read.is_some() && self.targets(id) {
            self.found = true;
            return;
        }
        let node = self.arena().get_expr(id).0;
        match node {
            Expr::AddrOf(source) => self.found |= self.targets(*source),
            Expr::Lambda { .. } => {
                if self.local || !self.locals.contains(&self.name) {
                    self.found |= match self.c.expr_res.get(&id) {
                        Some(ExprRes::Closure { captures, .. }) => captures.iter().any(|(name, outer, recv)|
                            name == self.name && outer.is_none() && !recv),
                        Some(ExprRes::FnVal(..)) => false,
                        _ => true,
                    };
                }
                return;
            }
            _ => {}
        }
        if !self.found { self.children(node); }
    }
}

pub(in crate::check::scfg::summary_ast) fn stable(w: &Walk<'_>, slot: usize) -> bool {
    stable_at(w, slot, None)
}

pub(in crate::check::scfg::summary_ast) fn stable_at(w: &Walk<'_>, slot: usize, sole_read: Option<ExprId>) -> bool {
    let Some((_, ty, _)) = slot.checked_sub(1).and_then(|i| w.sig.params.get(i)) else { return false };
    // Loading a pointer through this slot can select different owners at different calls.
    let Ty::Ptr { inner, .. } = *w.c.types.get(*ty) else { return false };
    !matches!(w.c.types.get(inner), Ty::Ptr { .. }) && binding_at(w, slot, sole_read)
}

pub(in crate::check::scfg::summary_ast) fn stable_binding(w: &Walk<'_>, slot: usize) -> bool {
    binding_at(w, slot, None)
}

fn binding_at(w: &Walk<'_>, slot: usize, sole_read: Option<ExprId>) -> bool {
    let Some((name, _, _)) = slot.checked_sub(1).and_then(|i| w.sig.params.get(i)) else { return false };
    unchanged(w.c, w.fid as usize, w.sig.id, name, sole_read, false)
}

// Reassignments later in the loop can reach an earlier write on the next iteration.
pub(in crate::check::scfg::summary_ast) fn stable_local(w: &Walk<'_>, name: &str) -> bool {
    !w.sig.params.iter().any(|(n, ..)| n == name) && unchanged(w.c, w.fid as usize, w.sig.id, name, None, true)
}

pub(in crate::check::scfg) fn stable_input(c: &Checked, index: usize, fid: FnId, name: &str) -> bool {
    unchanged(c, index, fid, name, None, false)
}

fn unchanged(c: &Checked, index: usize, fid: FnId, name: &str, sole_read: Option<ExprId>, local: bool) -> bool {
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(index) else { return false };
    if *id != fid { return false; }
    let mut writes = Writes { c, name, locals: Vec::new(), found: false, sole_read, local, scalar_fields: false };
    writes.list(reqs);
    writes.block(body);
    writes.list(ensures);
    !writes.found
}

// An address given to a writer must be the only use of this local in its statement.
pub(in crate::check::scfg::summary_ast) fn unused(c: &Checked, name: &str, stmt: StmtId, address: ExprId) -> bool {
    let mut scan = Writes { c, name, locals: Vec::new(), found: false, sole_read: Some(address), local: false, scalar_fields: false };
    scan.block(&[stmt]);
    !scan.found
}

// This callee publishes the argument's value without exposing its stack slot.
pub(in crate::check::scfg) fn global_vector_move(c: &Checked, fid: FnId, param: usize, ty: TyId) -> bool {
    let sig = &c.fns[fid.0 as usize];
    let Some((id, _, reqs, ensures, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    if *id != fid || sig.has_trust || sig.has_arena_trust || !reqs.is_empty() || !ensures.is_empty()
        || sig.recv.is_some() || sig.recv_enum.is_some() || sig.params.iter().any(|p| p.2) { return false; }
    let Some((name, expected, _)) = sig.params.get(param) else { return false };
    if *expected != ty { return false; }
    let arena = &c.program.arena;
    for &stmt in body {
        let Stmt::Expr(call) = *arena.get_stmt(stmt).0 else { continue };
        let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else { continue };
        let [arg] = args.as_slice() else { continue };
        if !matches!(arena.get_expr(arg.value).0, Expr::Ident(_))
            || !matches!(c.expr_res.get(&arg.value), Some(ExprRes::Local(n)) if n == name)
            || c.ty_of(arg.value) != ty { continue; }
        let Expr::Field { base, .. } = *arena.get_expr(*callee).0 else { continue };
        if !matches!(arena.get_expr(base).0, Expr::Ident(_))
            || !matches!(c.expr_res.get(&base), Some(ExprRes::Global(_))) { continue; }
        let Some((sid, false, elem)) = c.vec_buf_elem(c.ty_of(base)) else { continue };
        let Some(ExprRes::MethodCall { func, .. }) = c.expr_res.get(callee) else { continue };
        let push = &c.fns[func.0 as usize];
        if elem != ty || push.name != "push" || push.recv != Some(sid) || push.module != c.types.structs[sid.0 as usize].module
            || push.params.len() != 1 || push.params[0].1 != ty { continue; }
        let mut scan = Writes { c, name, locals: Vec::new(), found: false, sole_read: Some(call), local: false, scalar_fields: true };
        scan.block(body);
        return !scan.found;
    }
    false
}
