//! Distinguish a copied string from the receiver fields that store it.
use super::*;
use crate::types::TyId;

// Recover the selected table through single bindings. A whole receiver
// dependency alone cannot show where the argument came from.
fn input(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, mut id: ExprId, root: u64, receiver: TyId,
) -> Option<u64> {
    let mut indexed = false;
    let mut field = None;
    for _ in 0..16 {
        match *c.program.arena.get_expr(id).0 {
            Expr::Ident(_) if matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) => {
                if expr_key(c, cfg, id, 0) == root { return if indexed { field } else { None }; }
                id = slot::value_binding(c, cfg, st, id, indexed)?;
            }
            Expr::Index { base, idx, .. } => {
                let ty = c.ty_of(base);
                if indexed || !matches!(c.types.get(ty), Ty::Struct(_))
                    || c.vec_buf_elem(ty).is_none() || !scalar_read(c, facts, idx) { return None; }
                indexed = true;
                id = base;
            }
            Expr::Field { base, .. } => {
                let ExprRes::FieldAccess(_, ix) = c.expr_res.get(&id)? else { return None };
                match *c.types.get(c.ty_of(base)) {
                    Ty::Ptr { inner, .. } => {
                        if !indexed || !matches!(c.types.get(inner), Ty::Struct(_)) || c.vec_buf_elem(inner).is_some() {
                            return None;
                        }
                        if inner == receiver && (!matches!(c.expr_res.get(&base), Some(ExprRes::Local(_)))
                            || expr_key(c, cfg, base, 0) != root) { return None; }
                    }
                    // An inline receiver can be the target of the outer pointer.
                    Ty::Struct(_) if c.ty_of(base) != receiver => {}
                    _ => return None,
                }
                field = (*ix < 63).then(|| 1u64 << *ix);
                id = base;
            }
            _ => return None,
        }
    }
    None
}

// An index or copied scalar may read another table. Its evaluation must preserve the source.
fn scalar_read(c: &Checked, facts: &Facts, id: ExprId) -> bool {
    scalar_leaf(c, id) || is_scalar_ty(c, c.ty_of(id)) && read::expr(c, facts, id, 0, &mut 64, true)
}

// A table element may retain a string, but a write through a pointer,
// a byte buffer or a nested owner can change its backing storage.
fn stores_text(c: &Checked, facts: &Facts, ty: TyId, mut writes: u64) -> Option<TyId> {
    if !table::text_fields(c, ty, writes) { return None; }
    let Ty::Ptr { inner, .. } = *c.types.get(ty) else { return None };
    let Ty::Struct(sid) = *c.types.get(inner) else { return None };
    let record = &c.types.structs[sid.0 as usize];
    while writes != 0 {
        let t = record.fields[writes.trailing_zeros() as usize].ty;
        if facts.owns(t) && c.vec_buf_elem(t).is_none_or(|(_, _, elem)| facts.owns(elem)) { return None; }
        writes &= writes - 1;
    }
    Some(inner)
}

fn source(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, eid: ExprId, dst: &AliasPlace,
) -> Option<(ExprId, u64)> {
    let root = dst.key;
    if st.saturated || !sum.converged || root_kind(root) != SC_ROOT_PARAM || root != root_only(root) { return None; }
    let recv = dst.expr?;
    if !matches!(c.program.arena.get_expr(recv).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&recv), Some(ExprRes::Local(_))) { return None; }
    let Expr::Call { callee, .. } = c.program.arena.get_expr(eid).0 else { return None };
    let ExprRes::MethodCall { func, .. } = c.expr_res.get(callee)? else { return None };
    let f = c.fns.get(func.0 as usize)?;
    let cs = sum.fns.get(func.0 as usize)?;
    if f.has_trust || f.has_arena_trust || f.fallible || f.params.is_empty() || f.params.len() >= 63 { return None; }
    let effects = crate::types::Effects::MEM.0 | crate::types::Effects::STATE.0;
    if (f.declared_effects.0 | f.inferred_effects.0) & effects != 0 || f.params[0].1 != c.types.str_ { return None; }
    if cs.has_defer || cs.ret_all || cs.glob_all || cs.is_arena || cs.wide != 0 || cs.mut_p != 1
        || cs.scalar_mut & !3 != 0 || cs.close_p | cs.reset_p | cs.close_borrow | cs.must_close | cs.cleanup_reads
        | cs.invoke_p | cs.glob_p | cs.glob_mut | cs.ret_a | cs.ret_b != 0 || cs.mut_self_fmask == 0
        || cs.scalar_mut & 1 != 0 && cs.scalar_self_fmask == 0 { return None; }
    if sum.indexed_stores != sum.stores.len() { return None; }
    let [edge] = super::super::super::summary::call_store_edges(c, sum, eid.0) else { return None };
    if edge.dst_slot != 0 || edge.src_slot != 1 || edge.dst_path != SC_NO || edge.src_path != SC_NO
        || edge.borrow_src || edge.arena_src || edge.order != 0
        || !super::super::super::summary::call_intra_edges(c, sum, eid.0).is_empty() { return None; }
    if f.params[1..].iter().any(|p| !is_scalar_ty(c, p.1)) { return None; }
    let mut text = None;
    for arg in actual_args(c, eid.0) {
        if arg.param == Some(0) {
            if text.is_some() || c.ty_of(arg.expr) != c.types.str_ { return None; }
            text = Some(arg.expr);
        } else if !scalar_read(c, facts, arg.expr) { return None; }
    }
    let writes = cs.mut_self_fmask | cs.scalar_self_fmask;
    let receiver = stores_text(c, facts, c.ty_of(recv), writes)?;
    if !table::stable_input(c, cfg, root) { return None; }
    let field = input(c, cfg, st, facts, text?, root, receiver)?;
    (field & writes == 0).then_some((text?, field))
}

pub(super) fn disjoint(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, eid: ExprId, vals: &[AliasPlace],
) -> bool {
    let Some(dst) = vals.first() else { return false };
    if dst.group != 0 || !dst.direct || !dst.mutable { return false; }
    let Some((arg, field)) = source(c, cfg, st, facts, sum, eid, dst) else { return false };
    let mut found = false;
    for v in vals {
        if v.group == 0 {
            if v.expr != dst.expr || v.key != dst.key { return false; }
        } else if v.mutable || v.expr != Some(arg) || root_only(v.key) != dst.key || v.key & (1 << 52) != 0 {
            return false;
        } else if v.key != dst.key {
            if first_field_bit(v.key) != field { return false; }
            found = true;
        }
    }
    found
}
