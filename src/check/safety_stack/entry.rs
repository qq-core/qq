//! The entry wrapper calls the source function, then closes the active error.
use super::*;

impl Checker<'_> {
    pub(super) fn check_entry_stack(&mut self, root: FnId, d: &mut Dfs<'_>) {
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
