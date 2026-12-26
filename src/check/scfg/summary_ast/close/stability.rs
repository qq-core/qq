//! A definite close requires the original parameter binding.
use super::*;
use crate::ast::visit::Visit;
use crate::ast::Arena;

struct Writes<'a> {
    c: &'a Checked,
    name: &'a str,
    locals: Vec<&'a str>,
    found: bool,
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
        if self.found { return; }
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

pub(super) fn stable(w: &Walk<'_>, slot: usize) -> bool {
    let Some((name, ty, _)) = slot.checked_sub(1).and_then(|i| w.sig.params.get(i)) else { return false };
    // Loading a pointer through this slot can select different owners at different calls.
    let Ty::Ptr { inner, .. } = *w.c.types.get(*ty) else { return false };
    if matches!(w.c.types.get(inner), Ty::Ptr { .. }) { return false; }
    let Some((id, _, reqs, ensures, body)) = w.c.fn_bodies.get(w.fid as usize) else { return false };
    if *id != w.sig.id { return false; }
    let mut writes = Writes { c: w.c, name, locals: Vec::new(), found: false };
    writes.list(reqs);
    writes.block(body);
    writes.list(ensures);
    !writes.found
}
