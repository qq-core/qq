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

impl Walker<'_> {
    pub(in crate::check::scfg::lower) fn logical(
        &mut self, id: ExprId, dst: u32, bin: BinOp, lhs: ExprId, rhs: ExprId,
    ) -> Lowered {
        let a = self.condition(lhs);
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
        let truth = if a.truth == Some(on) || b.truth == Some(!on) { b.truth } else { a.truth };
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

    pub(super) fn scalar_test(&self, ty: TyId) -> bool {
        matches!(self.c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. })
    }

    // Finish a scalar condition before either arm. An enclosing expression's
    // earlier operands still need their own cleanup on success or propagation.
    pub(in crate::check::scfg::lower) fn condition(&mut self, id: ExprId) -> Lowered {
        let mark = self.temp_drops.len();
        let value = self.test_value(id);
        if self.temp_drops.len() > mark && self.scalar_test(self.c.ty_of(id)) {
            let base = std::mem::replace(&mut self.temp_base, mark);
            self.flush(self.span(id), SC_NO);
            self.temp_base = base;
        }
        value
    }
}
