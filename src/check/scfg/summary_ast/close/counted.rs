//! Bound the total visits to a statement across nested constant ranges.
use super::*;
use crate::ast::{BinOp, UnOp};

const LIMIT: usize = 4;

#[derive(Default)]
pub(super) struct Indices {
    bindings: [(usize, u64); LIMIT],
    depth: usize,
    work: usize,
}

impl Walk<'_> {
    fn index_value(&self, id: ExprId) -> Option<u64> {
        if let Some(ExprRes::Local(name)) = self.c.expr_res.get(&id) {
            let slot = self.locals.binding(name)?;
            let stack = &self.close.indices;
            return stack.bindings[..stack.depth].iter().rev().find(|(s, _)| *s == slot).map(|v| v.1);
        }
        self.c.range_bound(id, 8)
    }

    pub(in super::super) fn counted_truth(&self, id: ExprId) -> Option<bool> {
        if self.close.indices.depth == 0 { return None; }
        self.condition_value(id, 12)
    }

    fn condition_value(&self, id: ExprId, depth: u8) -> Option<bool> {
        if depth == 0 || self.c.ty_of(id) != self.c.types.bool_ { return None; }
        let expr = self.c.program.arena.get_expr(id).0;
        match *expr {
            Expr::Bool(b) => Some(b),
            Expr::Unary { op: UnOp::Not, inner } => Some(!self.condition_value(inner, depth - 1)?),
            Expr::Binary { op: op @ (BinOp::LogAnd | BinOp::LogOr), lhs, rhs } => {
                let on = op == BinOp::LogAnd;
                let left = self.condition_value(lhs, depth - 1);
                if left == Some(!on) { return left; }
                let right = self.condition_value(rhs, depth - 1);
                if left == Some(on) || right == Some(!on) { right } else { None }
            }
            Expr::Binary { op, lhs, rhs } => {
                let (a, b) = (self.index_value(lhs)?, self.index_value(rhs)?);
                Some(match op {
                    BinOp::Eq => a == b, BinOp::Ne => a != b, BinOp::Lt => a < b,
                    BinOp::Le => a <= b, BinOp::Gt => a > b, BinOp::Ge => a >= b,
                    _ => return None,
                })
            }
            _ => None,
        }
    }

    // An equality against a constant can select just one item in a large range.
    fn selected_index(&self, var: &str, filter: ExprId) -> Option<u64> {
        let Expr::Binary { op: BinOp::Eq, lhs, rhs } = *self.c.program.arena.get_expr(filter).0 else {
            return None;
        };
        let index = |id| matches!(self.c.expr_res.get(&id), Some(ExprRes::Local(name)) if name == var);
        if index(lhs) { self.c.range_bound(rhs, 8) }
        else if index(rhs) { self.c.range_bound(lhs, 8) }
        else { None }
    }

    fn visits(&self, sid: StmtId) -> Option<(u64, usize)> {
        let Stmt::ForRange { ref var, start, end, inclusive, filter, ref invs, .. } =
            *self.c.program.arena.get_stmt(sid).0 else { return None };
        if !invs.is_empty() { return None; }
        let lo = self.c.range_bound(start, 8)?;
        let hi = self.c.range_bound(end, 8)?;
        if hi < lo { return Some((lo, 0)); }
        if let Some(value) = filter.and_then(|id| self.selected_index(var, id)) {
            let inside = value >= lo && (value < hi || inclusive && value == hi);
            return Some((value, inside as usize));
        }
        if hi - lo > LIMIT as u64 { return None; }
        Some((lo, (hi - lo) as usize + inclusive as usize))
    }

    pub(in super::super) fn range_body(&mut self, sid: StmtId, visit: impl Fn(&mut Self)) {
        let depth = self.close.indices.depth;
        let work = self.close.indices.work;
        let budget = LIMIT / work.max(1);
        let Some((start, count)) = self.visits(sid).filter(|&(_, n)| depth < LIMIT && n <= budget) else {
            self.loop_body(self.c.range_nonempty(sid), false, visit);
            return;
        };
        if count == 0 { return; }
        let outer = std::mem::take(&mut self.close.transfers);
        self.close.indices.depth += 1;
        self.close.indices.work = work.max(1) * count;
        for offset in 0..count {
            if self.close.current.unreachable { break; }
            self.close.indices.bindings[depth] = (self.locals.len(), start + offset as u64);
            visit(self);
            let edges = &mut self.close.transfers;
            self.close.current = edges.continues.intersect(self.close.current, &mut self.origins);
            edges.continues.unreachable = true;
        }
        self.close.indices.depth = depth;
        self.close.indices.work = work;
        let edges = std::mem::replace(&mut self.close.transfers, outer);
        self.close.current = edges.breaks.intersect(self.close.current, &mut self.origins);
    }
}
