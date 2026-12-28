//! Conservative mutation and close effects for call operands.
use super::*;
use crate::types::{StructId, TyId};

// A reflected field pointer lowers to a direct typed address expression.
fn addressed_record_type(c: &Checked, cfg: &Scfg, eid: u32, key: u64) -> Option<TyId> {
    if root_kind(key) != SC_ROOT_PARAM || !(1..=31).contains(&field_tag(key)) || key & (1 << 52) != 0 {
        return None;
    }
    let (Expr::AddrOf(field), _) = c.program.arena.exprs.get(eid as usize)? else { return None };
    let Expr::Field { base, .. } = c.program.arena.get_expr(*field).0 else { return None };
    if !matches!(c.expr_res.get(field), Some(ExprRes::FieldAccess(..)))
        || !matches!(c.program.arena.get_expr(*base).0, Expr::Ident(_))
        || expr_key(c, cfg, *base, 0) != root_only(key) { return None; }
    let Ty::Ptr { is_const: false, inner } = *c.types.get(c.ty_of(*base)) else { return None };
    matches!(c.types.get(inner), Ty::Struct(_)).then_some(inner)
}

// Copied descriptors in siblings or subfields retain immutable input bytes.
// Keep the exact selected field and actual address edges in the effect walk.
fn projected_input_string(c: &Checked, cfg: &Scfg, st: &State, ty: TyId, key: u64, d: Dep) -> bool {
    d.place != key && d.kind == 0 && !d.epoch && !d.carried
        && d.place & (1 << 52) == 0 && root_only(d.place) == root_only(key)
        && input_string(c, cfg, d) && !st.is_addressed(d.target)
        && inline_field_type(c, ty, field_tag(d.place)) == Some(c.types.str_)
}

// Follow inline fields only. A pointer field may name separate mutable storage.
fn inline_field_type(c: &Checked, ty: TyId, tag: u64) -> Option<TyId> {
    if tag == 0 { return Some(ty); }
    let Ty::Struct(sid) = *c.types.get(inline_field_type(c, ty, parent_tag(tag))?) else { return None };
    c.types.structs[sid.0 as usize].fields.get(last_field(tag) as usize).map(|field| field.ty)
}

fn scalar_ptr(c: &Checked, eid: u32) -> bool {
    let Some(&ty) = c.expr_ty.get(&ExprId(eid)) else { return false };
    is_scalar_ty(c, ty) || matches!(c.types.get(ty), Ty::Ptr { inner, .. } if is_scalar_ty(c, *inner))
}
#[allow(clippy::too_many_arguments)]
pub(super) fn effect(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, pid: u32, eid: u32, span: ScfgSpan,
          mutates: bool, closes: bool, arena: bool, direct_write: bool,
          record: Option<StructId>, emit_it: bool, out: &mut Vec<Diag>) {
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
        && assign::selection(c, cfg, &st.deps, pid, false, false)
            .is_some_and(|(keys, first, _)| first == 1 && keys[0] == rk);
    let mut frontier = if pk == rk || inline_field { vec![pk] } else { vec![pk, rk] };
    let initial = frontier.len();
    let mut index = 0;
    let record_ty = if mutates && !closes && !st.saturated { addressed_record_type(c, cfg, eid, ek) } else { None };
    while index < frontier.len() {
        if closes && direct_ptr && !iface_ptr && index >= initial { break; }
        let current = frontier[index]; index += 1;
        if !closes && current == ek && (strings || addressed_scalar_vector(c, cfg, st, eid, ek)) { continue; }
        let base = receiver::slot_base(&st.deps, current);
        for j in 0..st.deps.len() {
            let d = st.deps[j];
            if current == ek && record.is_some_and(|sid| input_string_field(c, cfg, st, sid, current, d)) {
                continue;
            }
            if current == ek && record_ty.is_some_and(|ty| projected_input_string(c, cfg, st, ty, current, d)) {
                continue;
            }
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

// Accept only the address of a single record with the exact callback parameter type.
pub(super) fn record_arg(c: &Checked, id: ExprId, ty: TyId) -> Option<(ExprId, StructId)> {
    let Ty::Closure { params, .. } = c.types.get(ty) else { return None };
    let [param] = &params[..] else { return None };
    let Ty::Ptr { is_const: true, inner } = *c.types.get(*param) else { return None };
    let Ty::Struct(sid) = *c.types.get(inner) else { return None };
    let addr = match *c.program.arena.get_expr(id).0 {
        Expr::Cast { inner, .. } if c.ty_of(id) == *param => inner,
        _ => id,
    };
    let Expr::AddrOf(base) = *c.program.arena.get_expr(addr).0 else { return None };
    (matches!(c.program.arena.get_expr(base).0, Expr::Ident(_)) && c.ty_of(base) == inner).then_some((base, sid))
}

// A matching callback can retain the view even without global writes.
pub(super) fn input_record(c: &Checked, sum: &Summary, op: ScfgOp, expr: ExprId) -> Option<StructId> {
    let Expr::Call { callee, .. } = c.program.arena.get_expr(ExprId(op.origin_expr)).0 else { return None };
    let ty = c.ty_of(*callee);
    if !sum.read_records.contains(&ty) { return None; }
    record_arg(c, expr, ty).map(|(_, sid)| sid)
}

// A copied string field retains bytes without exposing the caller's descriptor.
fn input_string_field(c: &Checked, cfg: &Scfg, st: &State, sid: StructId, key: u64, d: Dep) -> bool {
    let field = field_tag(d.place);
    d.kind == 0 && d.generation == 0 && !d.epoch && !d.carried && !st.saturated
        && (1..=31).contains(&field) && d.place & (1 << 52) == 0 && root_only(d.place) == key
        && root_kind(key) == SC_ROOT_LOCAL && input_string(c, cfg, d) && !st.is_addressed(d.target)
        && c.types.structs[sid.0 as usize].fields.get(field as usize - 1).is_some_and(|f| f.ty == c.types.str_)
}

// The evaluated address reaches the field itself. The remaining loans name siblings.
fn addressed_scalar_vector(c: &Checked, cfg: &Scfg, st: &State, eid: u32, key: u64) -> bool {
    if st.saturated || root_kind(key) != SC_ROOT_LOCAL || field_tag(key) == 0 || saturated_path(key) { return false; }
    let Some((Expr::AddrOf(field), _)) = c.program.arena.exprs.get(eid as usize) else { return false; };
    let Expr::Field { base, .. } = c.program.arena.get_expr(*field).0 else { return false; };
    if !matches!(c.program.arena.get_expr(*base).0, Expr::Ident(_))
        || !matches!(c.types.get(c.ty_of(*base)), Ty::Struct(_)) { return false; }
    let Some((sid, true, elem)) = expr_ty(c, eid).and_then(|ty| c.vec_buf_elem(ty)) else { return false; };
    is_scalar_ty(c, elem) && c.types.structs[sid.0 as usize].name != "Buf"
        && parameter::sibling_backing(cfg, st, key, Some(c))
}
