use super::{
    AliasPlace, Checked, Expr, ExprId, Scfg, State, Ty, expr_key, is_view_ty, namespace_expr, reach, ref_ty, write,
};

// Copying a slice into owned storage retains access through its elements.
fn copied_elements(c: &Checked, eid: ExprId) -> Option<bool> {
    let (sid, false, elem) = c.vec_buf_elem(c.ty_of(eid))? else { return None };
    let fid = crate::check::scfg::summary::direct_call_id(c, eid.0)?;
    let sig = c.fns.get(fid as usize)?;
    let [(_, arg, _)] = sig.params.as_slice() else { return None };
    if sig.recv.is_some() || sig.recv_enum.is_some() || sig.ret != c.ty_of(eid)
        || sig.module != c.types.structs[sid.0 as usize].module
        || !matches!(c.types.get(*arg), Ty::Slice { is_const: true, inner } if *inner == elem)
        || !is_view_ty(c, elem) { return None; }
    Some(crate::check::safety_arena::has_ext_mut_ptr(&c.types, &c.program.modules, elem, &mut Vec::new()))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn push_expr_borrows(
    c: &Checked, cfg: &Scfg, st: &State, group: usize, eid: ExprId, mutable: bool, out: &mut Vec<AliasPlace>, depth: u8,
) {
    if depth >= 8 { return; }
    match c.program.arena.get_expr(eid).0 {
        Expr::StructLit { fields, .. } => {
            for f in fields { push_expr_borrows(c, cfg, st, group, f.value, mutable, out, depth + 1); }
            return;
        }
        Expr::ArrayLit(items) => {
            for &item in items { push_expr_borrows(c, cfg, st, group, item, mutable, out, depth + 1); }
            return;
        }
        Expr::Call { callee, args, .. } => {
            if let [arg] = args.as_slice() && let Some(exclusive) = copied_elements(c, eid) {
                push_expr_borrows(c, cfg, st, group, arg.value, exclusive, out, depth + 1);
            } else if let Expr::Field { base, .. } = c.program.arena.get_expr(*callee).0 && !namespace_expr(c, *base) {
                push_expr_borrows(c, cfg, st, group, *base, mutable, out, depth + 1);
            }
            return;
        }
        _ => {}
    }
    let key = expr_key(c, cfg, eid, 0);
    if key == u64::MAX { return; }
    let ty = c.ty_of(eid);
    let add = |out: &mut Vec<AliasPlace>, key, slot_address, direct| out.push(AliasPlace { key, group, mutable,
        expr: Some(eid), slot_address, direct });
    add(out, key, matches!(c.program.arena.get_expr(eid).0, Expr::AddrOf(_)), false);
    if ref_ty(c, ty) {
        for d in st.deps.iter().filter(|d| d.place == key && d.physical()) {
            add(out, d.target, write::direct_slot_dep(c, eid, d), false);
            for key in reach::targets(&st.deps, d.target, reach::Edges::Exact) { add(out, key, false, false); }
        }
    }
}
