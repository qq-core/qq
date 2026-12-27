//! A definite close requires the original parameter binding.
use super::*;
use crate::ast::visit::Visit;
use crate::ast::Arena;

struct Writes<'a> {
    c: &'a Checked,
    name: &'a str,
    locals: Vec<&'a str>,
    found: bool,
    sole_read: Option<ExprId>,
}

impl Writes<'_> {
    fn targets(&self, id: ExprId) -> bool {
        matches!(self.c.program.arena.get_expr(id).0, Expr::Ident(_))
            && matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(name)) if name == self.name)
            && !self.locals.contains(&self.name)
    }
}

impl<'a> Visit<'a> for Writes<'a> {
    fn arena(&self) -> &'a Arena { &self.c.program.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _name: &'a str) {}

    fn unpack(&mut self, name: &'a str) {
        self.found |= name == self.name && !self.locals.contains(&name);
    }

    fn block(&mut self, body: &[StmtId]) {
        let scope = self.locals.len();
        for &id in body {
            if let Stmt::IncDec { target, .. } | Stmt::Assign { target, .. } = *self.arena().get_stmt(id).0 {
                self.found |= self.targets(target);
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
                if !self.locals.contains(&self.name) {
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
    let Some((id, _, reqs, ensures, body)) = w.c.fn_bodies.get(w.fid as usize) else { return false };
    if *id != w.sig.id { return false; }
    let mut writes = Writes { c: w.c, name, locals: Vec::new(), found: false, sole_read };
    writes.list(reqs);
    writes.block(body);
    writes.list(ensures);
    !writes.found
}

// An address given to a writer must be the only use of this local in its statement.
pub(in crate::check::scfg::summary_ast) fn unused(c: &Checked, name: &str, stmt: StmtId, address: ExprId) -> bool {
    let mut scan = Writes { c, name, locals: Vec::new(), found: false, sole_read: Some(address) };
    scan.block(&[stmt]);
    !scan.found
}
