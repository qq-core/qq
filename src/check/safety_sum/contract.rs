//! Keep direct close targets local to a requirement's continuing paths.
use super::*;

pub(super) fn merge(into: &mut FxMap<String, u64>, other: &FxMap<String, u64>) {
    for (name, mask) in other {
        if let Some(old) = into.get_mut(name) { *old |= mask; }
        else { into.insert(name.clone(), *mask); }
    }
}

impl FlowCtx<'_> {
    pub(in crate::check) fn clause_paths(&self) -> bool {
        self.rb.clause && !self.in_lambda && !self.direct.is_empty()
    }
}

impl Checker<'_> {
    pub(in crate::check) fn contract_flow(
        &self, arena: &Arena, clauses: &[ExprId], fl: &mut FlowCtx<'_>, requirement: bool,
    ) -> Option<FxMap<String, u64>> {
        // A later requirement can cut off the entire checked body, including any
        // rebindings from earlier clauses. Keep the entry state for unchecked builds.
        let exit = clauses.iter().position(|&id| self.return_operand_exits(arena, id));
        let unchecked = (requirement && exit.is_some()).then(|| fl.direct.clone());
        fl.rb.clause = requirement;
        if !requirement && let Some(post) = fl.rb.post {
            merge(&mut fl.direct, &post.returned.borrow());
        }
        // A write can undo a close only on the path that runs the checks.
        let skipped = fl.close;
        for &id in &clauses[..exit.map_or(clauses.len(), |i| i + 1)] {
            self.expr_flow(arena, id, fl);
        }
        fl.close |= skipped;
        fl.rb.clause = false;
        unchecked
    }

    // Every handler starts from the original call's error result. A successful
    // inner handler contributes to the continuation, never an outer error arm.
    pub(super) fn clause_catch(&self, arena: &Arena, mut id: ExprId, fl: &mut FlowCtx<'_>) -> (u64, u64) {
        let mut handlers = Vec::new();
        while let Expr::Catch { inner, arms, propagate } = arena.get_expr(id).0 {
            handlers.push((*inner, arms, *propagate));
            id = *inner;
        }
        let mut value = self.expr_flow(arena, id, fl);
        if let Expr::Call { args, .. } = arena.get_expr(id).0
            && args.iter().any(|a| self.return_operand_exits(arena, a.value)) {
            return value;
        }
        let direct = fl.direct.clone();
        let mut joined = direct.clone();
        let start = fl.close;
        let mut closed = start;
        for (inner, arms, propagate) in handlers.into_iter().rev() {
            if !self.expr_has_err[inner.0 as usize] { break; }
            if propagate && self.catch_has_unhandled(inner, arms) { fl.ret_close |= start; }
            for a in arms {
                fl.direct.clone_from(&direct);
                fl.close = start;
                value = or_pair(value, self.stmts_flow(arena, &a.body, fl, false));
                closed |= fl.close;
                merge(&mut joined, &fl.direct);
            }
        }
        fl.close = closed;
        fl.direct = joined;
        value
    }
}
