//! Branch conditions and short-circuit evaluation.
use super::*;

// Carry the result with its place so nested conditions never rescan their operands.
#[derive(Clone, Copy)]
pub(in crate::check::scfg::lower) struct Lowered {
    pub(in crate::check::scfg::lower) place: u32,
    pub(in crate::check::scfg::lower) truth: Option<bool>,
}

impl Lowered {
    pub(in crate::check::scfg::lower) fn unknown(place: u32) -> Self { Self { place, truth: None } }

    // Preserve both arms in the IR. Only a possible successor reaches the solver.
    pub(super) fn probe(self, first: u32, other: u32, on: bool) -> ScfgOp {
        let branch = if let Some(value) = self.truth {
            let target = if value == on { first } else { other };
            jump(target, target)
        } else { jump(first, other) };
        branch.data(SC_NO, self.place, SC_NO)
    }

    pub(in crate::check::scfg::lower) fn guard(self, test: ExprId, yes: u32, no: u32) -> ScfgOp {
        self.probe(yes, no, true).guard(test)
    }
}

fn logical_truth(left: Option<bool>, right: Option<bool>, on: bool) -> Option<bool> {
    if left == Some(on) || right == Some(!on) { right } else { left }
}

impl Walker<'_> {
    pub(in crate::check::scfg::lower) fn logical(
        &mut self, id: ExprId, dst: u32, bin: BinOp, lhs: ExprId, rhs: ExprId,
    ) -> Lowered {
        let a = self.condition(lhs);
        if self.operand_exited() { return a; }
        let rhs_block = self.cfg.new_block();
        let join = self.cfg.new_block();
        let on = bin == BinOp::LogAnd;
        self.expr_op(id, a.probe(rhs_block, join, on));
        let skipped = self.enter_arm(rhs_block);
        let b = self.condition(rhs);
        self.finish_arm(skipped, join, id);
        self.block = join;
        self.expr_op(id, op(SC_ASSIGN).sub(bin_code(bin)).data(dst, a.place, b.place));
        // A decisive RHS fixes the result even when the LHS can skip it.
        let truth = logical_truth(a.truth, b.truth, on);
        Lowered { place: dst, truth }
    }

    // These private arms have no other predecessors. Keep their operations for
    // coverage, but do not carry unevaluated temporary drops into a reachable join.
    pub(in crate::check::scfg::lower) fn enter_arm(&mut self, block: u32) -> Option<usize> {
        self.block = block;
        (self.cfg.blocks[block as usize].incoming == 0).then_some(self.temp_drops.len())
    }

    pub(in crate::check::scfg::lower) fn finish_arm(&mut self, skipped: Option<usize>, join: u32, origin: ExprId) {
        if let Some(mark) = skipped { self.temp_drops.truncate(mark); }
        if self.block != join { self.expr_goto(join, origin); }
    }

    pub(in crate::check::scfg::lower) fn scalar_test(&self, ty: TyId) -> bool {
        matches!(self.c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
    }

    // Finish a scalar condition before either arm. An enclosing expression's
    // earlier operands still need their own cleanup on success or propagation.
    pub(in crate::check::scfg::lower) fn condition(&mut self, id: ExprId) -> Lowered {
        let mark = self.temp_drops.len();
        let value = self.test_value(id);
        self.finish_condition(id, mark);
        value
    }

    fn finish_condition(&mut self, id: ExprId, mark: usize) {
        if self.temp_drops.len() > mark && self.scalar_test(self.c.ty_of(id)) {
            let base = std::mem::replace(&mut self.temp_base, mark);
            self.flush(self.span(id), SC_NO);
            self.temp_base = base;
        }
    }

    pub(in crate::check::scfg::lower) fn scalar_comparisons(&self, head: ExprId, items: &[ExprId]) -> bool {
        self.cfg.cutover && !items.is_empty() && self.scalar_test(self.c.ty_of(head))
            && items.iter().all(|&id| self.scalar_test(self.c.ty_of(id)))
    }

    // Plain unsigned reads preserve the range facts of a linear chain.
    fn plain_operand(&self, id: ExprId) -> bool {
        if self.c.ty_of(id) != self.c.types.u64_ { return false; }
        match (self.expr(id), self.c.expr_res.get(&id)) {
            (Expr::Int(_), None) | (Expr::Ident(_), Some(ExprRes::Local(_) | ExprRes::Const(_))) => true,
            (Expr::Field { base, .. }, Some(ExprRes::SliceLen)) => matches!(self.expr(*base), Expr::Ident(_))
                && matches!(self.c.expr_res.get(base), Some(ExprRes::Local(_)))
                && self.c.types.is_slice_like(self.c.ty_of(*base)),
            _ => false,
        }
    }

    fn comparison_operand(&mut self, id: ExprId, skipped: bool) {
        let mark = self.temp_drops.len();
        self.expr_value(id);
        if skipped || self.closed() { self.temp_drops.truncate(mark); }
        else { self.finish_condition(id, mark); }
    }

    // A chain stops on the first false comparison. Membership stops on the first match.
    pub(in crate::check::scfg::lower) fn comparisons(
        &mut self, id: ExprId, dst: u32, head: ExprId, items: &[ExprId], ops: Option<&[BinOp]>,
    ) -> Lowered {
        let chain = ops.is_some();
        let linear = chain && self.plain_operand(head) && items.iter().all(|&e| self.plain_operand(e));
        self.comparison_operand(head, false);
        let mut lhs = head;
        let mut truth = Some(chain);
        let mut join = None;
        let mut skipped = None;
        let mut stopped = None;
        for (i, &rhs) in items.iter().enumerate() {
            if self.cfg.failed { return Lowered::unknown(SC_NO); }
            if self.closed() {
                if skipped.is_none() { stopped = Some(self.block); }
                let dead = self.cfg.new_block();
                skipped = skipped.or(self.enter_arm(dead));
            }
            self.comparison_operand(rhs, skipped.is_some());
            let cmp = ops.map_or(BinOp::Eq, |ops| ops[i]);
            let known = self.guard_comparison(lhs, cmp, rhs, true);
            truth = logical_truth(truth, known, chain);
            if chain { lhs = rhs; }
            if self.closed() || skipped.is_some() || i + 1 == items.len()
                || known == Some(chain) || (linear && known.is_none()) { continue; }
            let end = *join.get_or_insert_with(|| self.cfg.new_block());
            let next = self.cfg.new_block();
            let advance = if known.is_some() { end } else { next };
            self.expr_op(id, if chain { jump(advance, end) } else { jump(end, advance) }.aux(SC_NO));
            skipped = self.enter_arm(next);
        }
        if let Some(mark) = skipped { self.temp_drops.truncate(mark); }
        else if let Some(end) = join { self.expr_goto(end, id); }
        if let Some(block) = join.or(stopped) { self.block = block; }
        self.expr_op(id, op(SC_ASSIGN).data(dst, SC_NO, SC_NO));
        Lowered { place: dst, truth }
    }
}
