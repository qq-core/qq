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
    local: bool,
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
    unchanged(w, name, sole_read, false)
}

// Reassignments later in the loop can reach an earlier write on the next iteration.
pub(in crate::check::scfg::summary_ast) fn stable_local(w: &Walk<'_>, name: &str) -> bool {
    !w.sig.params.iter().any(|(n, ..)| n == name) && unchanged(w, name, None, true)
}

fn unchanged(w: &Walk<'_>, name: &str, sole_read: Option<ExprId>, local: bool) -> bool {
    let Some((id, _, reqs, ensures, body)) = w.c.fn_bodies.get(w.fid as usize) else { return false };
    if *id != w.sig.id { return false; }
    let mut writes = Writes { c: w.c, name, locals: Vec::new(), found: false, sole_read, local };
    writes.list(reqs);
    writes.block(body);
    writes.list(ensures);
    !writes.found
}

// An address given to a writer must be the only use of this local in its statement.
pub(in crate::check::scfg::summary_ast) fn unused(c: &Checked, name: &str, stmt: StmtId, address: ExprId) -> bool {
    let mut scan = Writes { c, name, locals: Vec::new(), found: false, sole_read: Some(address), local: false };
    scan.block(&[stmt]);
    !scan.found
}
