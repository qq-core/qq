//! The entry wrapper calls the source function, then closes the active error.
//! A worker runs with an independent stack, even when it starts more workers.
use super::*;

use std::collections::VecDeque;

#[derive(Default)]
pub(super) struct Roots {
    seen: FxSet<FnId>,
    queue: VecDeque<FnId>,
}

impl Roots {
    pub(super) fn extend(&mut self, ids: impl IntoIterator<Item = FnId>) {
        for id in ids {
            if self.seen.insert(id) {
                self.queue.push_back(id);
            }
        }
    }
}

impl Checker<'_> {
    pub(super) fn check_stack_entries(&mut self, arena: &Arena, d: &mut Dfs<'_>) {
        if let Some(main) = FnSig::main_id(&self.fns) {
            d.roots.extend([main]);
        } else {
            d.roots.extend(self.fns.iter().filter(|f| !f.is_test && f.module == 0).map(|f| f.id));
        }
        self.check_stack_roots(d);

        let mut gi = FnInfo { cur: 16, scopes: vec![FxSet::default()], ..Default::default() };
        let mut first = None;
        for g in &self.globals {
            if let Some(e) = g.init {
                first.get_or_insert(g.span);
                self.scan_expr_stack(arena, e, &mut gi);
            }
        }
        let Some(span) = first else { return };
        let mut gf = DfsFrame { u: FnId(0), ci: 0, unb: false, max_sub: 0, best_c: None };
        let limit = d.limit;
        if let Some(sp) = gi.indirect {
            gf.unb = true;
            let reason = format!("unbounded stack usage: indirect call in '__qq_init' under --stack-limit {limit}");
            self.diags.error("E136", sp, reason);
        }
        for c in gi.callees {
            gf.fold(c, self.dfs_stack(c, d));
        }
        d.roots.extend(gi.workers);
        self.check_stack_roots(d);
        let tot = align_up(gi.cur, 16).saturating_add(gf.max_sub);
        if !gf.unb && tot > limit {
            let mut chain = String::from("__qq_init");
            if let Some(c) = gf.best_c {
                chain.push_str(" -> ");
                chain.push_str(&self.fmt_path(c, &d.next));
            }
            self.diags.error("E136", span, format!(
                "stack usage of '__qq_init' is {tot} bytes, exceeding --stack-limit {limit} (call chain: {chain})",
            ));
        }
    }

    fn check_stack_roots(&mut self, d: &mut Dfs<'_>) {
        while let Some(root) = d.roots.queue.pop_front() {
            self.check_entry_stack(root, d);
        }
    }

    fn check_entry_stack(&mut self, root: FnId, d: &mut Dfs<'_>) {
        let sig = &self.fns[root.0 as usize];
        let mut frame = DfsFrame { u: root, ci: 0, unb: false, max_sub: 0, best_c: None };
        let mut bytes = 0;
        if sig.is_main() && sig.errs.has_payloads() {
            bytes = 16;
            for ty in sig.errs.payload_types() {
                self.add_stack_slot(&mut bytes, ty);
                if let Some(close) = self.drops.call(ty) {
                    frame.fold(close, self.dfs_stack(close, d));
                }
            }
        }
        frame.fold(root, self.dfs_stack(root, d));
        let total = align_up(bytes, 16).saturating_add(frame.max_sub);
        if frame.unb || total <= d.limit { return; }
        let sig = &self.fns[root.0 as usize];
        let name = sig.display_name(&self.types);
        let first = frame.best_c.unwrap_or(root);
        let mut chain = self.fmt_path(first, &d.next);
        if first != root { chain = format!("{name} -> {chain}"); }
        self.diags.error("E136", sig.span, format!(
            "stack usage of '{name}' is {total} bytes, exceeding --stack-limit {} (call chain: {chain})", d.limit,
        ));
    }
}
