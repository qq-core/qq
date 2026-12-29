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

pub(in crate::check::scfg::solve) const DIAG_OPTIONAL_PLACE: u8 = 63;

// An independent method result lets the selected receiver move to the call.
// An address or a projected receiver still reads the original storage.
fn takes_receiver(c: &Checked, facts: &Facts, sum: &Summary, op: &ScfgOp) -> bool {
    use crate::check::{fstr, scfg::summary};
    let Some(ExprRes::MethodCall { func, recv, .. }) = summary::resolved_call(c, op.origin_expr) else { return false };
    if !facts.owns(c.ty_of(*recv)) || !temp_receiver::computed_owner(c, *recv)
        || !fstr::independent_result(&c.types, &c.fns[func.0 as usize]) { return false; }
    let effects = call_summary(c, sum, op.origin_expr);
    (effects.close_p | effects.glob_p) & 1 == 0 && summary::call_store_edges(c, sum, op.origin_expr).is_empty()
}

// Each expression temporary is defined before its consumers, including every
// arm of a join. A named binding stops the walk and starts a new lifetime.
pub(in crate::check::scfg::solve) fn optional_reads(c: &Checked, cfg: &Scfg, facts: &Facts, sum: &Summary, out: &mut Vec<Diag>) {
    use crate::check::fx::FxSet;
    if cfg.expr_seen & (1 << SC_EXPR_TRY) == 0 { return; }
    const READ: u8 = 1;
    const TEST: u8 = 4;
    const OWN: u8 = 2;
    const RETURN: u8 = 3;
    let arena = &c.program.arena;
    let mut uses = vec![0; cfg.places.len()];
    let mut direct = FxSet::default();
    let mut seen = FxSet::default();
    let mut sites = Vec::new();
    for op in cfg.ops.iter().rev() {
        let id = ExprId(op.origin_expr);
        let expr = arena.exprs.get(id.0 as usize).map(|v| &v.0);
        // The IR does not reserve operand slots for interpolation or membership tests.
        match (op.kind, expr) {
            (SC_CALL, Some(Expr::FStr(parts))) => {
                for part in parts { if let crate::ast::FPart::Expr(e, _) = part { direct.insert(*e); } }
                continue;
            }
            (SC_ASSIGN, Some(Expr::InList { val, items })) => {
                direct.insert(*val);
                direct.extend(items.iter().copied());
                continue;
            }
            (SC_ASSIGN, Some(Expr::Binary { op: bin, lhs, rhs })) if bin.is_cmp() && arena.presence_operand(*lhs, *rhs).is_none() => {
                for p in [op.src, op.place] { if let Some(v) = uses.get_mut(p as usize) { *v = READ; } }
                continue;
            }
            _ => {}
        }
        if !cfg.places.get(op.src as usize).is_some_and(|p| p.root_kind == SC_ROOT_TEMP) { continue; }
        let dest = uses.get(op.dst as usize).copied().unwrap_or(0);
        let needed = dest == READ || direct.contains(&id);
        let edge = match (op.kind, expr) {
            (SC_CALL, _) if op.subkind == 3 => READ,
            (SC_CALL, Some(Expr::Call { .. })) if takes_receiver(c, facts, sum, op) => OWN,
            (SC_EXIT, _) if op.subkind == SC_BRANCH && op.flags == SC_GUARD
                && matches!(arena.exprs.get(op.aux as usize), Some((Expr::Cast { .. }, _))) => READ,
            // A statement records its scrutinee. An expression records the entire match.
            (SC_EXIT, Some(Expr::Cast { .. } | Expr::MatchExpr { .. })) if op.subkind == SC_BRANCH && op.flags == 0 => TEST,
            (SC_EXIT, _) if op.subkind == SC_RETURN => RETURN,
            // Implicit return views transfer the operand. Explicit borrows still read it.
            (SC_BORROW, _) if dest == RETURN && expr_ty(c, id.0).is_some_and(|ty| facts.owns(ty)) => continue,
            (SC_BORROW, _) if expr_ty(c, id.0).is_some_and(|ty| matches!(c.types.get(ty), Ty::Array { .. })) => continue,
            (SC_BORROW, _) => READ,
            (SC_COPY, Some(Expr::Field { .. } | Expr::Deref(_) | Expr::Index { .. })) if dest != OWN => READ,
            (SC_ASSIGN, Some(Expr::Cast { .. })) if needed || dest == TEST => READ,
            (SC_COPY, Some(Expr::IfExpr { .. } | Expr::MatchExpr { .. } | Expr::Trust { .. } | Expr::Catch { .. } | Expr::Coalesce { .. })) if needed => READ,
            (SC_COPY, Some(Expr::Try(inner))) if needed => {
                if matches!(c.expr_res.get(&id), Some(ExprRes::OptTry)) && facts.moves(c.ty_of(id))
                    && !temp_receiver::computed_owner(c, *inner)
                    && seen.insert(id) { sites.push(op); }
                READ
            }
            _ => continue,
        };
        uses[op.src as usize] = edge;
    }
    // Deferred expressions may be lowered on multiple exits. Nested unwraps can share a span.
    sites.sort_unstable_by_key(|op| op.span.start);
    for op in sites {
        out.push(diag(DIAG_OPTIONAL_PLACE, cfg, place_key(cfg, op.src), op.span, ScfgSpan::default(), ScfgSpan::default()));
    }
}
