//! Reachable physical storage for call effects, aliases and escapes.
use super::*;

#[derive(Clone, Copy)]
pub(super) enum Edges { Exact, Fields, Address, Backing, Pointee, Pointer, Operand }

// A join can visit the inputs of one invalidated value in either order.
// Prefer the earliest binding for that reset without changing the loan set.
pub(super) fn stale_origin<'a>(cfg: &Scfg, st: &'a State, mut best: &'a Dep) -> &'a Dep {
    let eligible = |d: &Dep| root_kind(d.target) == SC_ROOT_PARAM && root_only(d.target) == d.target
        && (!d.lifetime() || event(&st.closed, d.target).is_none() && event(&st.moved, d.target).is_none());
    if best.reset_op == 0 || best.reset_op as usize > cfg.ops.len() || !eligible(best) { return best; }
    for d in &st.deps {
        if d.place != best.place || d.kind != best.kind || d.generation == 0 || d.reset_op != best.reset_op
            || d.epoch != best.epoch || d.origin.file != best.origin.file || d.origin.line == 0
            || (d.origin.line, d.origin.col) >= (best.origin.line, best.origin.col) { continue; }
        if eligible(d) { best = d; }
    }
    best
}

pub(super) fn matches(place: u64, key: u64) -> bool {
    key != u64::MAX && (place == key || field_tag(key) == 0 && root_only(place) == root_only(key))
}

pub(super) fn follow(deps: &[Dep], keys: &mut Vec<u64>, key: u64, edges: Edges) {
    if key == u64::MAX { return; }
    let operand = matches!(edges, Edges::Operand);
    for d in deps {
        if d.place != key && !(operand && overlap(d.place, key) || matches!(edges, Edges::Fields) && matches(d.place, key)) { continue; }
        if !d.physical() || matches!(edges, Edges::Address) && !matches!(d.kind, 1 | 2) { continue; }
        if matches!(edges, Edges::Pointer) && d.kind > 2 { continue; }
        if matches!(edges, Edges::Pointee | Edges::Operand) && !d.address { continue; }
        if matches!(edges, Edges::Backing) && d.kind != 1 { continue; }
        // Stale payloads can select fields of the same owner but no new external slot.
        if matches!(edges, Edges::Pointer) && d.kind == 0 && d.generation != 0 && !d.address
            && root_only(d.target) != root_only(key) { continue; }
        if operand && !d.conditional && !saturated_path(key) && d.place & (1 << 52) == 0 && field_tag(d.place) < field_tag(key)
            && deps.iter().any(|p| !overlap(p.place, key) && overlap(p.place, d.place) && *p == Dep { place: p.place, ..*d }) { continue; }
        let target = if operand { copy_dep_place(key, d.target, d.place).unwrap_or(d.target) } else { d.target };
        if !keys.contains(&target) { keys.push(target); }
    }
}

// A direct array address can overwrite descriptors but cannot write through their strings.
pub(super) fn string_array(c: &Checked, key: u64, expr: ExprId) -> bool {
    if root_kind(key) != SC_ROOT_LOCAL || root_only(key) != key { return false; }
    let Expr::AddrOf(inner) = *c.program.arena.get_expr(expr).0 else { return false };
    matches!(c.program.arena.get_expr(inner).0, Expr::Ident(_))
        && matches!(c.types.get(c.ty_of(inner)), Ty::Array { inner, .. } if *inner == c.types.str_)
}

// The queue doubles as the visited set. A cycle can enqueue each place only once.
pub(super) fn extend(deps: &[Dep], keys: &mut Vec<u64>, mut head: usize, edges: Edges) {
    while head < keys.len() {
        let key = keys[head];
        head += 1;
        follow(deps, keys, key, edges);
    }
}

pub(super) fn targets(deps: &[Dep], key: u64, edges: Edges) -> Vec<u64> {
    let mut keys = Vec::new();
    follow(deps, &mut keys, key, edges);
    extend(deps, &mut keys, 0, edges);
    keys
}

pub(super) fn string_element(c: &Checked, elem: crate::types::TyId, scalar_fields: bool) -> bool {
    if elem == c.types.str_ { return true; }
    let Ty::Struct(sid) = *c.types.get(elem) else { return false };
    let fields = &c.types.structs[sid.0 as usize].fields;
    let mut has_string = false;
    for field in fields {
        if field.ty == c.types.str_ { has_string = true; continue; }
        if !scalar_fields || !(is_scalar_ty(c, field.ty)
            || matches!(c.types.get(field.ty), Ty::Enum(e) if !c.types.enums[e.0 as usize].is_tagged)) {
            return false;
        }
    }
    has_string || fields.is_empty()
}

// A copied record can contain inline records or pointers to records. Follow the
// selected prefix, then visit each reachable storage key once, including cycles.
pub(super) fn record_backing(c: &Checked, st: &mut State, ty: crate::types::TyId, key: u64, dst: u64, fields: u64) {
    let Ty::Struct(sid) = *c.types.get(ty) else { return };
    if key == u64::MAX || st.deps.is_empty() { return; }
    let precise = fields != 0 && fields >> 63 == 0;
    let mut keys = Vec::new();
    let mut seed = |owner| {
        let mut mask = if precise && fields & (1 << 31) == 0 { fields >> 32 } else { 0 };
        if mask == 0 && !keys.contains(&owner) { keys.push(owner); }
        while mask != 0 {
            let child = compose_field(owner, mask.trailing_zeros() as u64);
            if !keys.contains(&child) { keys.push(child); }
            mask &= mask - 1;
        }
    };
    for (index, field) in c.types.structs[sid.0 as usize].fields.iter().enumerate() {
        if precise && (index >= 31 || fields & (1 << index) == 0) { continue; }
        let source = compose_field(key, index as u64);
        let ty = c.types.unwrap_opts(field.ty);
        match *c.types.get(ty) {
            Ty::Struct(_) if is_view_ty(c, ty) => seed(source),
            Ty::Ptr { inner, .. } if matches!(c.types.get(inner), Ty::Struct(_)) && is_view_ty(c, inner) => {
                for d in st.source_deps(source).filter(|d| d.physical() && d.address) { seed(d.target); }
            }
            _ => {}
        }
    }
    let mut head = 0;
    let mut rows = Vec::new();
    while head < keys.len() {
        let slot = keys[head];
        head += 1;
        let start = rows.len();
        for d in &st.deps {
            if d.place == slot || field_tag(d.place) > field_tag(slot) && overlap(d.place, slot) { rows.push(*d); }
        }
        if rows.len() == start { rows.extend(st.source_deps(slot).copied()); }
        for d in &rows[start..] {
            if d.physical() && d.address && !keys.contains(&d.target) { keys.push(d.target); }
        }
    }
    for d in rows { let _ = add_dep(st, Dep { place: dst, address: false, ..d }); }
}

// Follow the unique view in an aggregate. A second view could occupy an unrelated field.
pub(super) fn vector_payload(c: &Checked, source: crate::types::TyId, mut dst: crate::types::TyId,
        returned: bool) -> bool {
    let Some((_, true, elem)) = c.vec_buf_elem(source) else { return false };
    if !is_view_ty(c, elem) { return false; }
    if returned && dst == elem { return true; }
    while dst != c.types.str_ {
        match *c.types.get(dst) {
            Ty::Opt(inner) | Ty::Array { inner, len: 1 } => dst = inner,
            Ty::Struct(sid) => {
                let mut fields = c.types.structs[sid.0 as usize].fields.iter().filter(|f| is_view_ty(c, f.ty));
                let Some(f) = fields.next() else { return false };
                if fields.next().is_some() { return false; }
                dst = f.ty;
            }
            _ => return false,
        }
    }
    true
}

// For &local, earlier stores into the vector can also attach the input bytes
// to the argument temporary. Only its direct address selects the vector.
fn direct_vector(c: &Checked, cfg: &Scfg, deps: &[Dep], key: u64, expr: ExprId) -> Option<u64> {
    if root_kind(key) != SC_ROOT_TEMP || key != root_only(key) { return None; }
    let Expr::AddrOf(id) = *c.program.arena.get_expr(expr).0 else { return None };
    if !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_)) { return None; }
    let ty = c.ty_of(id);
    if !matches!(c.types.get(c.ty_of(expr)), Ty::Ptr { inner, .. } if *inner == ty) { return None; }
    let Some((_, false, elem)) = c.vec_buf_elem(ty) else { return None };
    if !string_element(c, elem, false) { return None; }
    let local = alias::expr_key(c, cfg, id, 0);
    if root_kind(local) != SC_ROOT_LOCAL || root_only(local) != local { return None; }
    let mut found = false;
    for d in deps {
        if root_only(d.place) == local && d.place != local { return None; }
        if d.place != key || !d.physical() { continue; }
        if d.storage.is_some() || d.kind > 1 { return None; }
        if d.address {
            if d.conditional || d.kind != 1 || d.target != local { return None; }
            found = true;
        }
    }
    found.then_some(local)
}

// A receiver can be a field reached through a caller's pointer.
// Check the pointer loan on the path to the element storage.
pub(super) fn projected_receiver(
    c: &Checked, cfg: &Scfg, deps: &[Dep], dst: u32, recv: Option<ExprId>, stored: &[Dep],
) -> bool {
    let Some(p) = cfg.places.get(dst as usize) else { return false };
    if p.projection_len == 0 { return false; }
    // A stale projection alone cannot identify local storage. A whole owner loan
    // still names the backing when this call invalidates its address.
    if !stored.is_empty() && !stored.iter().any(|d| d.lifetime() && local_temp(d.target)
        && (d.generation == 0 || d.target == root_only(d.target))) { return false; }
    let pointer = recv.is_some_and(|id| matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. } | Ty::Slice { .. }));
    if !pointer && assign::local_store(c, cfg, deps, dst) { return false; }
    // Nested fields of a by-value record still belong to this frame.
    let start = p.projection_start as usize;
    let indirect = cfg.projections[start..start + p.projection_len as usize].iter().any(|pr| {
        let Some((Expr::Field { base, .. } | Expr::Index { base, .. }, _)) =
            c.program.arena.exprs.get(pr.origin_expr as usize) else { return true };
        !matches!(c.types.get(c.ty_of(*base)), Ty::Struct(_) | Ty::Array { .. })
    });
    if !pointer && !indirect { return false; }
    if p.root_kind == SC_ROOT_PARAM { return true; }
    let key = place_key(cfg, dst);
    deps.iter().any(|d| d.place != key && d.physical() && overlap(d.place, key)
        && external(deps, d.place, Some(d.place), false))
}

// A local vector of strings or string records can retain input bytes in its elements.
// Keep all content dependencies for later reads and for stores out of this function.
pub(super) fn direct_text_vector(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, deps: &[Dep], dst: (u64, Option<ExprId>), stored: &[Dep],
) -> bool {
    let (key, Some(expr)) = dst else { return false };
    let [src] = stored else { return false };
    if st.saturated || !src.address || src.kind != 1 || src.storage.is_some()
        || src.conditional || src.carried || src.epoch || root_kind(src.target) != SC_ROOT_LOCAL
        || src.target != root_only(src.target) || src.generation != 0 && src.reset_op != st.current_op {
        return false;
    }
    let Some(local) = direct_vector(c, cfg, deps, key, expr) else { return false };
    if src.target == local { return false; }
    let Some((_, true, elem)) = c.vec_buf_elem(c.ty_of(expr)) else { return false };
    if !facts.escape(elem) || facts.owns(elem) { return false; }
    for &d in deps {
        if root_only(d.place) != key && root_only(d.place) != local { continue; }
        if d.conditional || d.carried || d.epoch || (d.place != local && d.place != key) { return false; }
        // This call can invalidate its own output address before processing the store.
        if d.place == key && d.address && d.target == local {
            if d.generation != 0 && d.reset_op != st.current_op { return false; }
            continue;
        }
        if d.generation != 0 || d.kind != 0 || !input_string(c, cfg, d) || st.is_addressed(d.target) {
            return false;
        }
    }
    true
}

pub(super) fn incoming_string_table(c: &Checked, cfg: &Scfg, st: &State, recv: ExprId, key: u64) -> Option<crate::types::StructId> {
    string_vector(c, cfg, st, recv, key).filter(|_| alias::expr_key(c, cfg, recv, 0) == key
        && copy::incoming_parameter(c, cfg, st, recv, key))
}

// A pointer returned by a helper can lose its exact address. Follow its possible
// pointees for each typed dereference. A retained view past the last dereference
// keeps storage alive but does not make it a destination for the store.
pub(super) fn store_targets(c: &Checked, cfg: &Scfg, deps: &[Dep], key: u64, expr: Option<ExprId>) -> Vec<u64> {
    let mut keys = Vec::new();
    let mut ty = expr.map(|e| c.types.get(c.ty_of(e)));
    let first = if matches!(ty, Some(Ty::Ptr { .. })) { Edges::Pointer } else { Edges::Address };
    follow(deps, &mut keys, key, first);
    if keys.len() > 1 && let Some(local) = expr.and_then(|e| direct_vector(c, cfg, deps, key, e)) {
        keys.retain(|&target| target == local);
    }
    // A string retained by an earlier element store only supplies bytes.
    // Keep explicit addresses and all possible array pointers.
    if let Some(Ty::Ptr { inner, .. }) = ty
        && let Ty::Array { inner, .. } = c.types.get(*inner)
        && matches!(c.types.get(*inner), Ty::Str)
        && let Some(f) = cfg.function(c)
    {
        keys.retain(|&target| {
            if root_kind(target) != SC_ROOT_PARAM || target != root_only(target) { return true; }
            let Some(i) = (target as u32 & 0x00ff_ffff).checked_sub(1) else { return true };
            !f.params.get(i as usize).is_some_and(|p| matches!(c.types.get(p.1), Ty::Str))
                || deps.iter().any(|d| d.place == key && d.target == target && (d.address || d.kind != 0))
        });
    }
    let mut head = 0;
    while let Some(Ty::Ptr { inner, .. }) = ty {
        ty = Some(c.types.get(*inner));
        if head == keys.len() || !matches!(ty, Some(Ty::Ptr { .. })) { break; }
        let end = keys.len();
        while head < end {
            let next = keys[head];
            head += 1;
            follow(deps, &mut keys, next, Edges::Pointer);
        }
    }
    extend(deps, &mut keys, head, Edges::Pointee);
    keys
}

// A store through one dereference replaces the descriptor itself. Its previous
// target cannot make a local pointer slot part of the caller's storage.
pub(super) fn external(deps: &[Dep], key: u64, root: Option<u64>, replace_slot: bool) -> bool {
    let mut keys = Vec::new();
    for d in deps {
        let selected = root.map_or_else(|| matches(d.place, key), |r| d.place == r || d.place == key);
        if selected && d.physical() && d.target != key && !keys.contains(&d.target) { keys.push(d.target); }
    }
    if !replace_slot { extend(deps, &mut keys, 0, Edges::Exact); }
    keys.into_iter().any(|k| matches!(root_kind(k), SC_ROOT_PARAM | SC_ROOT_GLOBAL))
}

// When evaluating a later operand invalidates an earlier temporary, report the
// conflicting operands. A saved loan from another statement remains a view error.
pub(super) fn operand_conflict(cfg: &Scfg, st: &State, d: Dep) -> bool {
    if root_kind(d.place) != SC_ROOT_TEMP || d.reset_op == 0 || d.reset_op >= st.current_op { return false; }
    let Some(reset) = cfg.ops.get(d.reset_op as usize - 1) else { return false };
    let Some(op) = cfg.ops.get(st.current_op as usize - 1) else { return false };
    if reset.kind != SC_CALL || reset.dst == SC_NO || reset.block != op.block { return false; }
    if op.kind == SC_COPY { return op.place == reset.dst && place_key(cfg, op.src) == d.place; }
    if op.kind != SC_CALL { return false; }
    let mut earlier = false;
    for &pid in cfg.values.iter().skip(op.aux as usize).take(op.target as usize) {
        if pid == reset.dst { return earlier; }
        earlier |= place_key(cfg, pid) == d.place;
    }
    false
}

// Stored strings supply bytes to the elements. A slice of the vector
// still reads the table through the incoming pointer.
pub(super) fn string_vector(c: &Checked, cfg: &Scfg, st: &State, recv: ExprId, key: u64) -> Option<crate::types::StructId> {
    retained_string_vector(c, cfg, st, recv, key, false)
}

fn retained_string_vector(c: &Checked, cfg: &Scfg, st: &State, recv: ExprId, key: u64, scalar_fields: bool) -> Option<crate::types::StructId> {
    if root_kind(key) != SC_ROOT_PARAM || key != root_only(key) || !matches!(c.program.arena.get_expr(recv).0, Expr::Ident(_)) { return None; }
    let i = (key as usize & 0x00ff_ffff).checked_sub(1)?;
    let ty = c.ty_of(recv);
    if cfg.function(c).and_then(|f| f.params.get(i)).is_none_or(|p| p.1 != ty) { return None; }
    let Some((sid, true, elem)) = c.vec_buf_elem(ty) else { return None };
    if !string_element(c, elem, scalar_fields) { return None; }
    let mut found = false;
    for &d in st.source_deps(key).filter(|d| d.physical()) {
        if d.place != key || d.generation != 0 || !input_string(c, cfg, d) { return None; }
        found = true;
    }
    found.then_some(sid)
}

mod map_keys;

// The addressed table stays writable. Only its retained strings are shared.
pub(super) fn string_address(c: &Checked, cfg: &Scfg, st: &State, expr: ExprId, d: Dep) -> bool {
    if !d.address || d.kind != 1 || d.generation != 0 { return false; }
    if root_kind(d.target) == SC_ROOT_LOCAL { return map_keys::retained(c, cfg, st, expr, d); }
    string_vector(c, cfg, st, expr, d.target).is_some() && copy::incoming_parameter(c, cfg, st, expr, d.target)
}

// An incoming vector can lose its table loan when a view sees only the
// retained element bytes. For mixed rows, require every use of the pointer to
// be the receiver of a direct SDK write that cannot return a table view.
fn write_only_vector(c: &Checked, cfg: &Scfg, key: u64, sid: crate::types::StructId) -> bool {
    if cfg.failed || cfg.values.iter().any(|&p| root_key(cfg, p) == key) { return false; }
    let mut reads = Vec::new();
    for op in &cfg.ops {
        if op.kind != SC_CALL || root_key(cfg, op.place) != key { continue; }
        if op.subkind != 0 || place_key(cfg, op.place) != key { return false; }
        let Some((Expr::Call { callee, .. }, _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { return false; };
        let Expr::Field { base, .. } = *c.program.arena.get_expr(*callee).0 else { return false; };
        let Some(f) = super::super::summary::direct_call_id(c, op.origin_expr).and_then(|id| c.fns.get(id as usize)) else { return false; };
        if f.recv != Some(sid) || f.module != c.types.structs[sid.0 as usize].module
            || !matches!(f.name.split('$').next(), Some("push" | "reserve"))
            || !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_)) { return false; }
        reads.extend([base.0, callee.0]);
    }
    cfg.ops.iter().all(|op| root_key(cfg, op.dst) != key &&
        (root_key(cfg, op.src) != key && root_key(cfg, op.place) != key
            || op.kind == SC_CALL && root_key(cfg, op.place) == key && root_key(cfg, op.src) != key
            || op.kind == SC_COPY && reads.contains(&op.origin_expr)))
}

// A direct push copies a string descriptor into the incoming vector. The
// retained bytes do not describe writable storage for a later push.
pub(super) fn copied_text_push(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, recv: ExprId, key: u64) -> bool {
    if st.saturated || root_kind(key) != SC_ROOT_PARAM || key != root_only(key) { return false; }
    let Some((sid, true, elem)) = c.vec_buf_elem(c.ty_of(recv)) else { return false; };
    if elem != c.types.str_ { return false; }
    let Some(caller) = cfg.function(c) else { return false; };
    if caller.has_trust || caller.has_arena_trust { return false; }
    let mut record = false;
    for &d in st.source_deps(key).filter(|d| d.physical()) {
        if d.place != key || d.generation != 0 || d.address || d.conditional || d.carried || d.storage.is_some() {
            return false;
        }
        if input_string(c, cfg, d) { continue; }
        if d.kind > 1 || d.target == key || root_kind(d.target) != SC_ROOT_PARAM || d.target != root_only(d.target) {
            return false;
        }
        let Some(slot) = (d.target as usize & 0x00ff_ffff).checked_sub(1) else { return false; };
        let Some((_, ty, _)) = caller.params.get(slot) else { return false; };
        if !matches!(c.types.get(*ty), Ty::Ptr { inner, is_const: true }
            if matches!(c.types.get(*inner), Ty::Struct(_))) { return false; }
        record = true;
    }
    if !record || alias::expr_key(c, cfg, recv, 0) != key || !copy::incoming_parameter(c, cfg, st, recv, key) {
        return false;
    }
    let Some(fid) = super::super::summary::direct_call_id(c, op.origin_expr) else { return false; };
    let f = &c.fns[fid as usize];
    f.recv == Some(sid) && f.module == c.types.structs[sid.0 as usize].module
        && f.name.split('$').next() == Some("push") && write_only_vector(c, cfg, key, sid)
}

pub(super) fn retained_table(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, recv: ExprId, key: u64, push: bool) -> bool {
    let Some(sid) = retained_string_vector(c, cfg, st, recv, key, push) else {
        return push && copied_text_push(c, cfg, st, op, recv, key);
    };
    let Some(fid) = super::super::summary::direct_call_id(c, op.origin_expr) else { return false };
    let f = &c.fns[fid as usize];
    if f.recv != Some(sid) || f.module != c.types.structs[sid.0 as usize].module { return false; }
    if !push { return true; }
    if f.name.split('$').next() != Some("push") || alias::expr_key(c, cfg, recv, 0) != key
        || !copy::incoming_parameter(c, cfg, st, recv, key) { return false; }
    c.vec_buf_elem(c.ty_of(recv)).is_some_and(|(_, _, elem)| string_element(c, elem, false))
        || !st.saturated && write_only_vector(c, cfg, key, sid)
}
