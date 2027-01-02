//! Restore outer aliases before checking postconditions.
use super::*;

pub(super) struct Bindings {
    pub(super) nested: bool,
    saved: Vec<(String, Option<u64>, Option<usize>)>,
}

impl Bindings {
    pub(super) fn new(w: &GlobWalk<'_, '_>, body: &[StmtId]) -> Self {
        let nested = w.post_root.is_some_and(|root| !std::ptr::eq(root, body));
        Self { nested, saved: Vec::new() }
    }

    pub(super) fn declare(&mut self, w: &mut GlobWalk<'_, '_>, name: &str) {
        if self.nested && name != "_" {
            self.saved.push((name.to_owned(), w.loc.remove(name), w.param_slot.remove(name)));
        }
    }

    pub(super) fn bind(&mut self, w: &mut GlobWalk<'_, '_>, name: &str, mask: u64) {
        self.declare(w, name);
        w.add_loc(name, mask);
    }

    pub(super) fn restore(self, w: &mut GlobWalk<'_, '_>) {
        for (name, mask, slot) in self.saved.into_iter().rev() {
            w.loc.remove(&name);
            if let Some(slot) = slot { w.param_slot.insert(name.clone(), slot); }
            if let Some(mask) = mask { w.loc.insert(name, mask); }
        }
    }
}

impl GlobWalk<'_, '_> {
    pub(super) fn branch(&mut self, name: Option<&str>, cond: ExprId, body: &[StmtId], tail: bool) -> u64 {
        let mask = self.expr(cond);
        let mut saved = Bindings::new(self, body);
        if let Some(n) = name { saved.bind(self, n, mask); }
        self.block(body, tail, saved)
    }

    pub(super) fn for_body(
        &mut self, var: &str, mask: u64, idx: Option<&str>, filter: Option<ExprId>, body: &[StmtId],
    ) {
        if self.post_root.is_none() { self.add_loc(var, mask); }
        for _ in 0..2 {
            let mut saved = Bindings::new(self, body);
            if saved.nested {
                if let Some(n) = idx { saved.declare(self, n); }
                saved.bind(self, var, mask);
            }
            if let Some(f) = filter { self.expr(f); }
            self.block(body, false, saved);
        }
    }

    pub(super) fn match_flow(&mut self, scrut: ExprId, arms: &[MatchArm], tail: bool) -> u64 {
        let mask = self.expr(scrut);
        let ck = self.ck;
        let ty = ck.expr_ty[scrut.0 as usize];
        let en = if ty == NO_TY || (mask == 0 && self.post_root.is_none()) {
            None
        } else {
            ck.types.enum_id_of(ty).map(|(i, _)| &ck.types.enums[i.0 as usize])
        };
        arms.iter().fold(0, |acc, arm| {
            let mut saved = Bindings::new(self, &arm.body);
            if let Some(en) = en {
                crate::check::patterns::bindings(&arm.pat, en, &mut |_, name, _| saved.bind(self, name, mask));
            }
            acc | self.block(&arm.body, tail, saved)
        })
    }
}
