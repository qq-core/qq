//! Conservative mutation and close effects for call operands.
use super::*;

fn scalar_ptr(c: &Checked, eid: u32) -> bool {
    let Some(&ty) = c.expr_ty.get(&ExprId(eid)) else { return false };
    is_scalar_ty(c, ty) || matches!(c.types.get(ty), Ty::Ptr { inner, .. } if is_scalar_ty(c, *inner))
}
#[allow(clippy::too_many_arguments)]
pub(super) fn effect(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, pid: u32, eid: u32, span: ScfgSpan,
          mutates: bool, closes: bool, arena: bool, direct_write: bool, emit_it: bool, out: &mut Vec<Diag>) {
    if pid == SC_NO || pid as usize >= cfg.places.len() || (!closes && scalar_ptr(c, eid)) { return; }
    let pk = place_key(cfg, pid); let rk = root_key(cfg, pid);
    let ek = if eid == SC_NO { u64::MAX } else { expr_key(c, cfg, ExprId(eid), 0) };
    let except = if ek == u64::MAX { pk } else { ek };
    let ty = expr_ty(c, eid).map(|ty| c.types.get(ty));
    let direct_ptr = matches!(ty, Some(Ty::Ptr { .. }));
    let iface_ptr = matches!(ty, Some(Ty::Ptr { inner, .. }) if c.types.is_iface(*inner));
    let pointer = direct_ptr || matches!(ty, Some(Ty::Iface(_))) || receiver::has_ptr_base(c, eid);
    // Replacing an owning element can drop its storage even through a slice alias.
    let owner_slice = matches!(ty, Some(Ty::Slice { is_const: false, inner }) if facts.owns(*inner));
    if root_kind(rk) != SC_ROOT_TEMP {
        if closes { close_effects::close_slot(cfg, st, pk, span, emit_it, out); }
        else if mutates && !direct_ptr { st.inval(pk, span, arena); }
    }
    if !pointer && !owner_slice && !closes { return; }
    let vector = !closes && expr_ty(c, eid).is_some_and(|ty| receiver::direct_vector_field(c, pk, ty));
    let strings = !closes && eid != SC_NO && reach::string_array(c, ek, ExprId(eid));
    // A scalar vector field is the whole mutation target, including through a saved pointer.
    let inline_field = !closes && !st.saturated && ek == pk && root_kind(rk) == SC_ROOT_LOCAL
        && (1..=31).contains(&field_tag(pk)) && pk & (1 << 52) == 0
        && expr_ty(c, eid).and_then(|ty| c.vec_buf_elem(ty)).is_some_and(|(_, ptr, elem)| !ptr && is_scalar_ty(c, elem))
        && receiver::slot_base(&st.deps, pk).is_none()
        && assign::selection(c, cfg, &st.deps, pid, false, false).is_some_and(|(keys, first, _)| first == 1 && keys[0] == rk);
    let mut frontier = if pk == rk || inline_field { vec![pk] } else { vec![pk, rk] };
    let initial = frontier.len();
    let mut index = 0;
    while index < frontier.len() {
        if closes && direct_ptr && !iface_ptr && index >= initial { break; }
        let current = frontier[index]; index += 1;
        if strings && current == ek { continue; }
        let base = receiver::slot_base(&st.deps, current);
        for j in 0..st.deps.len() {
            let d = st.deps[j];
            if d.target == current || d.target == pk || d.target == rk
                || (!pointer && !owner_slice && d.kind == 0) { continue; }
            if vector && index <= initial && root_only(d.place) == rk && string_field(c, cfg, d) { continue; }
            let Some(tgt) = receiver::slot_target(current, d, base) else { continue };
            if frontier.contains(&tgt) { continue; }
            frontier.push(tgt);
            if closes { close_effects::close_slot(cfg, st, tgt, span, emit_it, out); }
            else if mutates {
                st.inval_active(tgt, except, if direct_write { pk } else { u64::MAX }, span, arena);
            }
        }
    }
}
