//! Addresses borrowed from by-value parameter slots.
use super::*;

// An explicit address or a view into an inline array borrows the parameter slot.
// Stop at any indirection. Copied descriptors still refer to the caller's storage.
pub(in super::super) fn frame_array(c: &Checked, cfg: &Scfg, d: &Dep) -> bool {
    if !d.lifetime() || root_kind(d.target) != SC_ROOT_PARAM { return false; }
    let slot = (d.target & 0x00ff_ffff) as usize;
    let Some(mut ty) = slot.checked_sub(1).and_then(|i| cfg.function(c)?.params.get(i)).map(|p| p.1)
        else { return false };
    let Some(op) = cfg.ops.iter().find(|op| op.kind == SC_BORROW && op.subkind == 0 && op.span == d.origin
        && place_key(cfg, op.place) == d.target) else { return false };
    let place = cfg.places[op.place as usize];
    let start = place.projection_start as usize;
    for pr in &cfg.projections[start..start + place.projection_len as usize] {
        ty = match (pr.kind, c.types.get(ty)) {
            (SC_PROJ_FIELD, Ty::Struct(id)) => {
                let Some(field) = c.types.structs[id.0 as usize].fields.get(pr.value as usize) else { return false };
                field.ty
            }
            (SC_PROJ_INDEX, Ty::Array { inner, .. }) => *inner,
            _ => return false,
        };
    }
    if matches!(c.types.get(ty), Ty::Array { .. }) { return true; }
    matches!(c.program.arena.exprs.get(op.origin_expr as usize), Some((Expr::AddrOf(_), _)))
        && (d.place == place_key(cfg, op.dst) || !is_view_ty(c, ty) || address_copy(c, cfg, d, op.dst))
}

// Indexing clears exact address identity. Follow plain copies back to the
// borrow, stopping at a load, a projection or a call that can change the value.
fn address_copy(c: &Checked, cfg: &Scfg, d: &Dep, src: u32) -> bool {
    let mut key = d.place;
    let target = place_key(cfg, src);
    for op in cfg.ops.iter().rev() {
        if key == u64::MAX || key != root_only(key) { return false; }
        if place_key(cfg, op.dst) != key { continue; }
        let pid = match op.kind {
            SC_ASSIGN => op.src,
            SC_COPY | SC_MOVE if matches!(c.program.arena.exprs.get(op.origin_expr as usize),
                Some((Expr::Ident(_), _))) => op.src,
            SC_CALL if op.target == 1 && identity_arg(c, op.origin_expr) => cfg.values[op.aux as usize],
            _ => return false,
        };
        key = place_key(cfg, pid);
        if key == target { return true; }
    }
    false
}

// A recursive field can have the same pointer type as its parent.
fn identity_arg(c: &Checked, eid: u32) -> bool {
    use crate::ast::Stmt;
    use crate::check::scfg::summary::direct_call_id;
    let Some(fid) = direct_call_id(c, eid) else { return false };
    let f = &c.fns[fid as usize];
    let [(name, ty, _)] = f.params.as_slice() else { return false };
    if f.ret != *ty || f.recv.is_some() || f.recv_enum.is_some() || f.fallible { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    let [stmt] = body.as_slice() else { return false };
    let arena = &c.program.arena;
    let (Stmt::Expr(e) | Stmt::Return(Some(e))) = arena.get_stmt(*stmt).0 else { return false };
    id.0 == fid && reqs.is_empty() && ens.is_empty() && matches!(arena.get_expr(*e).0, Expr::Ident(_))
        && matches!(c.expr_res.get(e), Some(ExprRes::Local(n)) if n == name)
}
