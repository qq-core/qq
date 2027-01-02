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
    let Ty::Struct(sid) = *c.types.get(ty) else { return None };
    record_field(c, sid, tag)
}

pub(in super::super) fn record_field(c: &Checked, root: StructId, tag: u64) -> Option<TyId> {
    if tag == 0 { return None; }
    let sid = if parent_tag(tag) == 0 { root } else {
        let Ty::Struct(sid) = *c.types.get(record_field(c, root, parent_tag(tag))?) else { return None };
        sid
    };
    c.types.structs[sid.0 as usize].fields.get(last_field(tag) as usize).map(|field| field.ty)
}

// Only a loan on the allocation follows a moved owner. An inline array
// or the address of the descriptor itself still points into the source.
fn moved_backing(c: &Checked, cfg: &Scfg, st: &State, owner: Option<TyId>, d: Dep) -> bool {
    if d.carried { return true; }
    let key = d.storage.map_or(d.target, |s| s.prefix(cfg, d.target));
    if key & (1 << 52) != 0 || saturated_path(key) { return false; }
    let mut tag = field_tag(key);
    if d.address {
        // An element address denotes the storage region only with a matching length epoch.
        if !element_address::load_source(st, d) { return false; }
        tag = parent_tag(tag);
    } else if !d.payload && d.kind < TABLE && d.storage.is_none() { return false; }
    owner.and_then(|ty| inline_field_type(c, ty, tag))
        .and_then(|ty| c.vec_buf_elem(ty)).is_some_and(|(_, ptr, _)| !ptr)
}

impl State {
    pub(in super::super) fn reparent(&mut self, c: &Checked, cfg: &Scfg, op: ScfgOp, old: u64, new: u64) {
        if cfg.places[op.src as usize].projection_len != 0 || cfg.places[op.dst as usize].projection_len != 0 {
            return;
        }
        let owner = expr_ty(c, op.origin_expr);
        let mut epochs = self.deps.len();
        for i in 0..self.deps.len() {
            let d = self.deps[i];
            if root_only(d.target) != old { continue; }
            if d.target == old && d.storage.is_none() {
                // Reusing the source binding cannot refresh its lifetime anchors.
                if d.kind == 3 && d.address { self.deps[i].invalidate(self.current_op); }
                continue;
            }
            if d.epoch { epochs = epochs.min(i); continue; }
            if moved_backing(c, cfg, self, owner, d) {
                self.deps[i].target = new | (d.target ^ old);
            }
        }
        // Region addresses consult their original length epoch in either dependency order.
        for d in &mut self.deps[epochs..] {
            if d.epoch && root_only(d.target) == old && d.target != old { d.target = new | (d.target ^ old); }
        }
        for closed in &mut self.partial_closed { if closed.owner == old { closed.owner = new; } }
    }
}

// An incoming pointer field can stand for its pointee, but a vector's
// storage projection and an implicit receiver access cannot prove a field load.
fn incoming_field(c: &Checked, cfg: &Scfg, st: &State, mut id: ExprId, root: u64) -> bool {
    for _ in 0..16 {
        let Expr::Field { base, name } = c.program.arena.get_expr(id).0 else { return false };
        let Some(ExprRes::FieldAccess(owner, _)) = c.expr_res.get(&id) else { return false };
        if alias::storage_pointer(c, id, *base, name) { return false; }
        match *c.types.get(c.ty_of(*base)) {
            Ty::Struct(sid) if sid == *owner => id = *base,
            Ty::Ptr { inner, .. } if matches!(c.types.get(inner), Ty::Struct(sid) if sid == owner) => {
                return expr_key(c, cfg, *base, 0) == root && copy::incoming_parameter(c, cfg, st, *base, root);
            }
            _ => return false,
        }
    }
    false
}

// Only the checked result is fresh. Earlier copies still observe the call's write.
// A store through the result field must also reach the original dependency.
pub(super) fn returned_pointer(
    c: &Checked, cfg: &Scfg, st: &mut State, sum: &Summary, op: ScfgOp,
    cs: &super::super::super::summary::FnSummary, dst: u64,
) -> bool {
    if st.saturated || st.trust != 0 || st.current_op == 0 || cs.wide != 0 || cs.glob_all || cs.is_arena
        || cs.ret_b != cs.mut_p || cs.ret_b & 1 != 0 || !cs.ret_b.is_power_of_two()
        || cs.ret_a | cs.scalar_mut != 0 { return false; }
    let slot_id = cs.ret_b.trailing_zeros();
    if sum.call_field_writes(c, op.origin_expr, slot_id).paths().is_empty() { return false; }
    let (src, Some(expr)) = slot(c, cfg, op, slot_id) else { return false };
    let key = place_key(cfg, src);
    let ty = c.ty_of(expr);
    if root_kind(key) != SC_ROOT_TEMP || key != root_only(key) || !matches!(c.types.get(ty), Ty::Ptr { .. }) {
        return false;
    }
    let selected = expr_key(c, cfg, expr, 0);
    let root = root_only(selected);
    if selected == root || selected & (1 << 52) != 0 || root_kind(root) != SC_ROOT_PARAM { return false; }
    // An intervening argument write would have set the first invalidation to a different operation.
    let origin = {
        let mut deps = st.source_deps(key);
        let Some(d) = deps.next() else { return false };
        let (_, span) = c.program.arena.get_expr(expr);
        let expected = Dep { place: key, target: selected, origin: d.origin, generation: 1,
            reset_op: st.current_op, ..Dep::default() };
        if *d != expected || deps.next().is_some() || d.origin.file != span.file.0 || d.origin.start != span.start {
            return false;
        }
        d.origin
    };
    if !incoming_field(c, cfg, st, expr, root) { return false; }
    let Some(ret) = expr_ty(c, op.origin_expr) else { return false };
    let fresh = Dep { place: dst, target: selected, origin, ..Dep::default() };
    if ret != ty {
        let Ty::Struct(sid) = *c.types.get(ret) else { return false };
        if c.vec_buf_elem(ret).is_some() { return false; }
        let mut fields = c.types.structs[sid.0 as usize].fields.iter().enumerate()
            .filter(|(_, f)| !is_scalar_ty(c, f.ty));
        let Some((i, field)) = fields.next() else { return false };
        if i >= 31 || field.ty != ty || fields.next().is_some() { return false; }
        let _ = add_dep(st, Dep { place: compose_field(dst, i as u64), ..fresh });
    }
    let _ = add_dep(st, fresh);
    true
}

fn scalar_ptr(c: &Checked, eid: u32) -> bool {
    let Some(&ty) = c.expr_ty.get(&ExprId(eid)) else { return false };
    is_scalar_ty(c, ty) || matches!(c.types.get(ty), Ty::Ptr { inner, .. } if is_scalar_ty(c, *inner))
}
#[allow(clippy::too_many_arguments)]
pub(super) fn effect(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, pid: u32, eid: u32, span: ScfgSpan,
          mutates: bool, closes: bool, arena: bool, direct_write: bool,
          record: Option<StructId>, saved: &[u64], owner: u64, vec: VecOp, emit_it: bool, out: &mut Vec<Diag>) {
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
        else if mutates && !direct_ptr {
            let saved = if root_kind(rk) == SC_ROOT_PARAM && !arena && ek == pk {
                assign::field_pointer::descendant_pointer_copies(c, cfg, st, pid, pk)
            } else { Vec::new() };
            st.inval_preserving(pk, u64::MAX, u64::MAX, span, arena, &saved);
        }
    } else if mutates && !direct_ptr && ek != u64::MAX
        && cfg.ops.get(st.current_op.wrapping_sub(1) as usize).is_some_and(|op| op.place == pid)
        && matches!(c.program.arena.get_expr(ExprId(eid)).0, Expr::Index { checked: false, .. }) {
        // A separately stored element retains its own inputs. A write through
        // the receiver still invalidates outstanding views of the container.
        st.inval_except(ek, ek, span, arena);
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
    // A saved pointer already projects this field onto the backing. Visiting
    // its root again would turn the field write into a whole-record write.
    let projected = owner != u64::MAX && ek == pk && root_kind(pk) == SC_ROOT_LOCAL
        && field_tag(pk) != 0 && pk & (1 << 52) == 0 && receiver::slot_base(&st.deps, pk).is_none();
    let mut frontier = if pk == rk || inline_field || projected { vec![pk] } else { vec![pk, rk] };
    // Growing a row changes its storage but keeps the enclosing handle active.
    let indexed = if !closes && !arena && matches!(vec, VecOp::Push | VecOp::Extend)
        && let Some((Expr::Index { base, .. }, _)) = c.program.arena.exprs.get(eid as usize)
        && c.vec_buf_elem(c.ty_of(*base))
            .is_some_and(|(_, ptr, item)| !ptr && matches!(c.types.get(item), Ty::Struct(_)))
        && let key = loans::field_handle(c, Some(*base), ek) && key != u64::MAX {
        assign::field_pointer::projected_owner(c, cfg, st, *base, Some(key))
    } else { None };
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
                let operand = if direct_write { pk } else { u64::MAX };
                st.inval_receiver(tgt, except, [operand, owner], span, arena,
                    if tgt == ek { saved } else { indexed.as_slice() });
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

// A trailing argument cannot supply another pointer to the record or its storage.
fn flat_argument(c: &Checked, facts: &Facts, sum: &Summary, ty: TyId) -> bool {
    let ty = match *c.types.get(ty) {
        Ty::Ptr { inner, .. } if sum.stable(c, ty).is_some() => inner,
        _ => ty,
    };
    matches!(c.types.get(ty), Ty::Struct(_)) && !facts.escape(ty) && facts.plain_value(c, ty, 2)
}

// An isolated vector write cannot reach the element of a different vector.
// Require exactly the two fresh loans through the saved pointer and its incoming field.
fn indexed_copies(c: &Checked, st: &State, item: StructId, field: u64, saved: &mut Vec<u64>) {
    if saved.len() != 1 { return; }
    let copy = saved[0];
    let plain = |d: &Dep| d.kind == 1 && d.generation == 0 && d.storage.is_none() && !d.address
        && !d.conditional && !d.epoch && !d.carried;
    for (i, d) in st.deps.iter().enumerate() {
        if root_only(d.target) != copy || d.target & (1 << 52) != 0 || !plain(d)
            || root_kind(d.place) != SC_ROOT_LOCAL || root_only(d.place) != d.place { continue; }
        let tag = field_tag(d.target);
        if !(1..=31).contains(&tag) { continue; }
        let Some(f) = c.types.structs[item.0 as usize].fields.get(tag as usize - 1) else { continue };
        let Some((_, false, elem)) = c.vec_buf_elem(f.ty) else { continue };
        if elem == c.types.u8_ || !is_scalar_ty(c, elem) { continue; }
        let mut rest = st.deps.iter().enumerate().filter(|(j, a)| *j != i && a.place == d.place);
        let Some((_, other)) = rest.next() else { continue };
        if rest.next().is_none() && plain(other) && other.origin == d.origin
            && other.target == compose_field(field, tag - 1) { saved.push(d.place); }
    }
}

// General calls preserve only the copied pointer, leaving derived loans subject to mutation.
pub(super) fn incoming_copies(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, fid: u32, expr: ExprId,
) -> Vec<u64> {
    let cs = &sum.fns[fid as usize];
    let isolated = !matches!(cs.mut_p0_wide_vec, 0 | u32::MAX) && cs.mut_p0_fmask == 0;
    if st.saturated || st.trust != 0 || (!isolated && !st.addressed.is_empty()) { return Vec::new(); }
    let Some(sid) = sum.stable(c, c.ty_of(expr)) else { return Vec::new() };
    let f = &c.fns[fid as usize];
    if f.recv.is_some() || f.recv_enum.is_some() || !(1..=63).contains(&f.params.len())
        || f.has_trust || f.has_arena_trust || f.params[0].1 != c.ty_of(expr) { return Vec::new(); }
    for p in &f.params[1..] {
        if is_scalar_ty(c, p.1) { continue; }
        if !isolated || !flat_argument(c, facts, sum, p.1) { return Vec::new(); }
    }
    let key = expr_key(c, cfg, expr, 0);
    if root_kind(key) != SC_ROOT_PARAM || root_only(key) != key { return Vec::new(); }
    let record = &c.types.structs[sid.0 as usize];
    for d in &st.deps {
        if root_kind(d.place) != SC_ROOT_LOCAL || root_only(d.place) != d.place || d.generation != 0
            || root_only(d.target) != key || d.kind > 1 || d.address || d.conditional || !d.physical() {
            continue;
        }
        let tag = field_tag(d.target);
        if !(1..=31).contains(&tag) || d.target & (1 << 52) != 0 { continue; }
        let Some(f) = record.fields.get(tag as usize - 1) else { continue };
        let Some(item) = sum.stable(c, f.ty).filter(|&item| item != sid) else { continue };
        if !copy::incoming_parameter(c, cfg, st, expr, key) { break; }
        let mut saved = assign::field_pointer::copied_field_pointers(c, cfg, st, d.target, f.ty, isolated);
        if isolated { indexed_copies(c, st, item, d.target, &mut saved); }
        return saved;
    }
    Vec::new()
}
