//! Prove which cleanup paths are reachable and which calls transfer an owner.
use super::*;

impl Paths<'_> {
    // Lowering retains a failure edge for every try and a fallthrough edge
    // after the final match arm. Only count exits allowed by the typed source.
    pub(super) fn impossible_exit(&self, cfg: &Scfg, op: ScfgOp, sources: &[u32]) -> bool {
        if matches!(op.flags, SC_GUARD | SC_RANGE_GUARD) || op.target == op.target2
            || op.src == SC_NO || op.origin_expr == SC_NO { return false; }
        let id = ExprId(op.origin_expr);
        let expr = self.c.program.arena.get_expr(id).0;
        if op.flags == SC_PROPAGATE {
            return matches!(*expr, Expr::Try(inner) if !self.fallible[inner.0 as usize])
                && !matches!(self.c.expr_res.get(&id), Some(ExprRes::OptTry));
        }
        let (scrut, arms) = if let Expr::MatchExpr { scrut, arms } = expr && sources[op.src as usize] == scrut.0 {
            (*scrut, arms.as_slice())
        } else if let Some(&(start, arms)) = self.match_stmts.get(&id) && op.span.start == start {
            (id, arms)
        } else { return false };
        let next = cfg.blocks[op.target2 as usize].terminator_op;
        if cfg.ops.get(next as usize).is_some_and(|n| n.subkind == SC_BRANCH && n.src == op.src && n.origin_expr == op.origin_expr) {
            return false;
        }
        match_is_exhaustive(&self.c.types, self.c.ty_of(scrut), arms)
    }
}

// A single direct parameter close establishes a definite transfer. A general
// may-close summary cannot disarm an owner on every returning path.
pub(super) fn close_arg(paths: &Paths<'_>, cfg: &Scfg, facts: &Facts, op: ScfgOp, targets: &[Option<usize>]) -> Option<usize> {
    let c = paths.c;
    if op.target == 0 || op.origin_expr == SC_NO { return None; }
    let fid = summary::direct_call_id(c, op.origin_expr)? as usize;
    let body = &c.fn_bodies.get(fid)?.4;
    let sid = body.last()?;
    let arena = &c.program.arena;
    let Stmt::Expr(e) = *arena.get_stmt(*sid).0 else { return None };
    if !summary::closes_value(c, e.0) { return None; }
    let Expr::Call { callee, ref args, .. } = *arena.get_expr(e).0 else { return None };
    let base = match *arena.get_expr(callee).0 {
        Expr::Field { base, .. } => base,
        _ => args.first()?.value,
    };
    let ExprRes::Local(name) = c.expr_res.get(&base)? else { return None };
    let pi = c.fns[fid].params.iter().position(|p| p.0 == *name)?;
    let ai = args::actual_args(c, op.origin_expr).position(|a| a.param == Some(pi))?;
    let arg = *cfg.values.get(op.aux as usize + ai)?;
    let target = (*targets.get(arg as usize)?)?;
    if body.len() > 1 {
        // A straight-line prefix is harmless only if the original parameter
        // reaches the close unchanged, without an earlier exit.
        let inner = lower_fn(c, paths.sm, facts, &c.fns[fid], body);
        if inner.failed || inner.blocks.len() != 1 { return None; }
        let param = |p| local(&inner, p, c.fns[fid].params.len()) == Some(pi);
        for step in &inner.ops {
            if step.kind == SC_CLOSE && step.origin_expr == e.0 && param(step.place) { return Some(target); }
            if matches!(step.kind, SC_EXIT | SC_CALL | SC_CLOSE) || param(step.dst)
                || (step.kind == SC_BORROW && param(step.place)) { return None; }
        }
        return None;
    }
    Some(target)
}
