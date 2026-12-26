//! A vector borrowed only while nonempty cannot have that loan on its empty arm.
use super::*;
use crate::ast::BinOp;

fn selected(c: &Checked, cfg: &Scfg, key: u64, block: u32, empty: bool) -> bool {
    let incoming = cfg.blocks[block as usize].incoming;
    let Some(edge) = cfg.ops.get(incoming.wrapping_sub(1) as usize) else { return false };
    if edge.kind != SC_EXIT || edge.subkind != SC_BRANCH || edge.flags != SC_GUARD
        || edge.target == edge.target2 || edge.aux == SC_NO { return false; }
    let yes = edge.target == block;
    let expr = |id| c.program.arena.get_expr(id).0;
    let mut id = ExprId(edge.aux);
    // The last operand of a true conjunction or a false disjunction was evaluated.
    while let Expr::Binary { op, lhs, rhs } = *expr(id) {
        if (yes && op == BinOp::LogAnd) || (!yes && op == BinOp::LogOr) { id = rhs; continue; }
        if !matches!(op, BinOp::Eq | BinOp::Ne) || ((op == BinOp::Eq) == yes) != empty { return false; }
        let Expr::Field { base, name } = expr(lhs) else { return false };
        return name == "len" && matches!(expr(rhs), Expr::Int(0)) && matches!(expr(*base), Expr::Ident(_))
            && cfg.expr_places.get(&base.0).is_some_and(|&p| place_key(cfg, p) == key);
    }
    false
}

// Accept a fresh owner, one guarded replacement, length loads and one guarded slice.
// Reject address-taking, other stores, transfers and receivers anywhere in the function.
fn only_slice(c: &Checked, cfg: &Scfg, key: u64, current: u32) -> Option<ScfgSpan> {
    if cfg.values.iter().any(|&p| root_key(cfg, p) == key) { return None; }
    let mut init = false;
    let mut slice = None;
    let mut ops = cfg.ops.iter().enumerate();
    while let Some((i, op)) = ops.next() {
        if root_key(cfg, op.dst) == key {
            if op.kind != SC_MOVE || op.subkind != 0 || place_key(cfg, op.dst) != key
                || root_kind(root_key(cfg, op.src)) != SC_ROOT_TEMP { return None; }
            if i + 1 == current as usize {
                if !init { return None; }
            } else {
                if init || op.target != 0 { return None; }
                init = true;
            }
            continue;
        }
        if root_key(cfg, op.place) != key && root_key(cfg, op.src) != key { continue; }
        if op.kind == SC_DROP && op.subkind == 0 { continue; }
        if !init || op.kind != SC_COPY || op.place != op.src || place_key(cfg, op.src) != key { return None; }
        let (_, next) = ops.next()?;
        if op.block != next.block || next.src != op.dst || root_kind(root_key(cfg, next.dst)) != SC_ROOT_TEMP {
            return None;
        }
        let (expr, _) = c.program.arena.exprs.get(next.origin_expr as usize)?;
        match expr {
            Expr::Field { base, name } if next.kind == SC_COPY && name == "len" && op.origin_expr == base.0 => {}
            Expr::Slice { base, start: None, end: None } if next.kind == SC_BORROW && op.origin_expr == base.0
                && slice.is_none() && selected(c, cfg, key, next.block, false) => slice = Some(next.span),
            _ => return None,
        }
    }
    slice
}

pub(super) fn refine(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp) {
    if st.saturated || st.deps.is_empty() || cfg.ops.len() > 2048 { return; }
    let key = place_key(cfg, op.dst);
    if root_kind(key) != SC_ROOT_LOCAL || key != root_only(key) || st.is_addressed(key) { return; }
    let Some((_, false, elem)) = c.vec_buf_elem(crate::types::TyId(op.target)) else { return };
    if !is_scalar_ty(c, elem) || !selected(c, cfg, key, op.block, true) { return; }
    let candidate = |d: &Dep| d.target == key && d.kind == 1 && !d.address && !d.epoch && !d.carried
        && d.generation == 0 && d.storage.is_none();
    if !st.deps.iter().any(candidate) { return; }
    if let Some(site) = only_slice(c, cfg, key, st.current_op) {
        st.deps.retain(|d| !candidate(d) || d.origin != site);
    }
}
