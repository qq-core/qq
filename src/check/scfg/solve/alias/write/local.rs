//! Writes to local copies and direct buffer reallocations.
use super::*;

// The left side names the local slot itself. A sibling string or slice
// can borrow from a table without putting this scalar inside the table.
pub(in super::super) fn inline_slot(
    c: &Checked, cfg: &Scfg, st: &State, dst: &ScfgPlace, root: u64, key: u64,
) -> bool {
    if dst.root_kind != SC_ROOT_LOCAL || dst.projection_len != 1 || st.saturated || st.is_addressed(root) {
        return false;
    }
    if key == root || saturated_path(key) || st.deps.iter().any(|d| d.physical()
        && (d.place == key || d.place == root && (d.kind != 0 || d.address))) { return false; }
    let Some(pr) = cfg.projections.get(dst.projection_start as usize) else { return false };
    if pr.kind != SC_PROJ_FIELD || pr.origin_expr == SC_NO { return false; }
    let field = ExprId(pr.origin_expr);
    let Expr::Field { base, .. } = *c.program.arena.get_expr(field).0 else { return false };
    matches!(c.expr_res.get(&field), Some(ExprRes::FieldAccess(_, i)) if *i as u32 == pr.value)
        && is_scalar_ty(c, c.ty_of(field)) && matches!(c.types.get(c.ty_of(base)), Ty::Struct(_))
        && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_)))
        && matches!(c.program.arena.get_expr(base).0, Expr::Ident(_)) && expr_key(c, cfg, base, 0) == root
        && storage(c, c.ty_of(base), &mut 64) & (OWNED | EXTERNAL) == 0
        && local_copy(cfg, root)
}

pub(in super::super) fn local_copy(cfg: &Scfg, root: u64) -> bool {
    // Method receivers can produce a loan without an explicit address.
    !cfg.ops.iter().any(|op| op.kind == SC_CALL && root_key(cfg, op.place) == root
        || matches!(op.kind, SC_COPY | SC_MOVE) && matches!(op.flags, SC_BIND_PAYLOAD | SC_BIND_INTERIOR)
            && root_key(cfg, op.dst) == root)
}

// Only Vec and Buf have a checked storage pointer whose copies stay tied to the owner.
// Their direct realloc replaces the backing without moving the receiver's pointer slot.
pub(in super::super) fn direct_reallocation(c: &Checked, cfg: &Scfg, dst: &ScfgPlace, rhs: ExprId) -> bool {
    if dst.projection_len != 1 || dst.root_kind != SC_ROOT_PARAM || dst.root != 0 {
        return false;
    }
    let Some(field) = cfg.projections.get(dst.projection_start as usize) else { return false };
    if field.kind != SC_PROJ_FIELD || field.value != 0 {
        return false;
    }
    let Some(ExprRes::SelfField(owner, 0)) = c.expr_res.get(&ExprId(field.origin_expr)) else { return false };
    let a = &c.program.arena;
    let Expr::Trust { body, .. } = a.get_expr(rhs).0 else { return false };
    let [stmt] = body.as_slice() else { return false };
    let crate::ast::Stmt::Expr(result) = *a.get_stmt(*stmt).0 else { return false };
    let uncast = |id| match *a.get_expr(id).0 {
        Expr::Cast { inner, .. } => inner,
        _ => id,
    };
    let call = uncast(result);
    let Expr::Call { args, .. } = a.get_expr(call).0 else { return false };
    let [ptr, size] = args.as_slice() else { return false };
    if !matches!(
        crate::check::scfg::summary::resolved_call(c, call.0),
        Some(ExprRes::Builtin(Builtin::Rt(crate::mir::RuntimeFn::Realloc)))
    ) {
        return false;
    }
    if !matches!(c.expr_res.get(&uncast(ptr.value)), Some(ExprRes::SelfField(s, 0)) if s == owner) {
        return false;
    }
    let modules = &c.program.modules;
    if crate::check::vec_buf_record(&c.types, *owner, |i| &modules[i].name, |i| modules[i].is_std).is_none() {
        return false;
    }
    // Blocks, nested calls and unknown size computations retain the full alias check.
    match *a.get_expr(size.value).0 {
        Expr::Binary { lhs, rhs, .. } => scalar_leaf(c, lhs) && scalar_leaf(c, rhs),
        _ => scalar_leaf(c, size.value),
    }
}
