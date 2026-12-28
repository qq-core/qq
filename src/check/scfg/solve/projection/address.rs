//! Check addresses of temporary owners that require a binding.
use super::*;

pub(in crate::check::scfg::solve) const DIAG_TEMP_OWNER_ADDRESS: u8 = 61;

fn owning_conversion(c: &Checked, facts: &Facts, mut id: ExprId) -> bool {
    loop {
        let Some((expr, _)) = c.program.arena.exprs.get(id.0 as usize) else { return false };
        let inner = match *expr {
            Expr::Try(inner) => {
                id = inner;
                continue;
            }
            Expr::Cast { inner, .. } => inner,
            _ => return false,
        };
        let Some(source) = expr_ty(c, inner.0) else { return false };
        let Some(mut target) = expr_ty(c, id.0) else { return false };
        if target == source {
            id = inner;
            continue;
        }
        while let Some(wrapped) = c.types.unwrap_opt(target) {
            if wrapped == source { return facts.owns(source); }
            target = wrapped;
        }
        return false;
    }
}

// A direct explicit close consumes this address immediately in the same block.
fn directly_closed(c: &Checked, cfg: &Scfg, at: u32, borrow: ScfgOp) -> bool {
    let Some(close) = cfg.ops.get(at as usize) else { return false };
    close.kind == SC_CLOSE && close.block == borrow.block
        && matches!(c.program.arena.exprs.get(close.origin_expr as usize),
            Some((Expr::Call { args, .. }, _)) if matches!(args.as_slice(), [arg] if arg.value.0 == borrow.origin_expr))
}

pub(super) fn check(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, inner: ExprId, out: &mut Vec<Diag>,
) {
    let restricted_result = op.target2 == SC_ADDRESS_RESULT_REQUIRES_OWNER
        && temp_receiver::temporary_root(c, facts, inner, false).is_some();
    if restricted_result || (owning_conversion(c, facts, inner) && !directly_closed(c, cfg, st.current_op, op)) {
        diagnostic_sites::emit_exact(out, diag(DIAG_TEMP_OWNER_ADDRESS, cfg, place_key(cfg, op.place), op.span,
            ScfgSpan::default(), ScfgSpan::default()));
    }
}
