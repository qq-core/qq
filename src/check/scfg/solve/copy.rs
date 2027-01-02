//! Temporary copy provenance for fields, dereferences and indexed values.
use super::*;
#[cfg(test)]
mod tests;

impl State {
    pub(super) fn copied_deps(&self, dst: u64, src: u64, strip_self: bool) -> Vec<Dep> {
        self.deps.iter().filter(|d| !strip_self || d.target != dst).filter_map(|d| {
            copy_dep_place(d.place, dst, src).map(|place| copied_dep(*d, place, dst, src))
        }).collect()
    }
    pub(super) fn reborrow(&mut self, dst: u64, src: u64) {
        if dst == u64::MAX || src == u64::MAX || dst == src { return; }
        let copy = self.copied_deps(dst, src, true);
        self.clear_deps(dst); for d in copy { let _ = add_dep(self, d); }
    }
    pub(super) fn reborrow_or_anchor(&mut self, dst: u64, src: u64, target: u64, origin: ScfgSpan, kind: u8) {
        if dst == u64::MAX || src == u64::MAX { return; }
        let copy = self.copied_deps(dst, src, true);
        self.clear_deps(dst);
        if copy.is_empty() {
            if target != dst { let _ = add_dep(self, Dep { place: dst, target, origin, kind, ..Dep::default() }); }
        } else { for d in copy { let _ = add_dep(self, d); } }
    }
    pub(super) fn copy_deps(&mut self, dst: u64, src: u64) {
        if dst == u64::MAX || src == u64::MAX || dst == src { return; }
        let copy = self.copied_deps(dst, src, false);
        self.clear_deps(dst);
        for d in copy { let _ = add_dep(self, d); }
    }
}

fn has_deps(st: &State, key: u64) -> bool {
    st.deps.iter().any(|d| d.place == key || (field_tag(key) == 0 && root_only(d.place) == root_only(key)))
}

// An incoming table carries only its synthetic slice or vector pointer loan until a store adds backing.
fn table_anchor(c: &Checked, cfg: &Scfg, st: &State, src: u64, base: ExprId) -> bool {
    let (expr, span) = c.program.arena.get_expr(base);
    if !matches!(expr, Expr::Ident(_)) { return false; }
    let mut deps = st.source_deps(src);
    let Some(d) = deps.next() else { return false };
    let target = d.target;
    let address = matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. });
    let kind = if !address && d.kind == TABLE { TABLE } else { u8::from(address) };
    root_kind(target) == SC_ROOT_PARAM && target == root_only(target)
        && d.origin.file == span.file.0 && d.origin.start == span.start
        && *d == Dep { place: src, target, origin: d.origin, kind, address, ..Dep::default() }
        && deps.next().is_none() && target == alias::expr_key(c, cfg, base, 0) && !has_deps(st, target)
}

// A named descriptor copy completes its table read before the next expression.
// Keep the table loan on direct call operands, borrowed slots and stored backing.
fn named_vector_copy(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, src: u64) -> bool {
    if st.saturated || op.flags != 0 { return false; }
    let Some((Expr::Index { base, checked, .. }, _)) = c.program.arena.exprs.get(op.origin_expr as usize)
        else { return false };
    let ty = c.ty_of(ExprId(op.origin_expr));
    let checked_str = *checked && matches!(c.types.get(ty), Ty::Opt(inner) if *inner == c.types.str_);
    let Some(mut next) = cfg.ops.get(st.current_op as usize) else { return false };
    if next.block != op.block || next.src != op.dst || next.origin_expr != op.origin_expr {
        if !checked_str { return false; }
        let Some(consumer) = checked::default_consumer(c, cfg, st.current_op, op) else { return false };
        next = consumer;
    }
    let assigned = next.kind == SC_ASSIGN && next.subkind == 1;
    let declared = next.kind == SC_COPY && next.subkind == 0 && next.place == SC_NO
        && (ty == c.types.str_ || checked_str);
    if !(assigned || declared) || next.flags != 0 { return false; }
    let Some(p) = cfg.places.get(next.dst as usize) else { return false };
    if p.root_kind != SC_ROOT_LOCAL || p.projection_len != 0 { return false; }
    let Some((_, true, elem)) = c.vec_buf_elem(c.ty_of(*base)) else { return false };
    (elem == ty || (checked_str && elem == c.types.str_)) && !facts.owns(elem) && reach::string_element(c, elem, true)
        && table_anchor(c, cfg, st, src, *base)
        && incoming_parameter(c, cfg, st, *base, alias::expr_key(c, cfg, *base, 0))
}

mod checked;

// A read-only indexing getter copies the string descriptor out of the slot.
pub(super) fn copied_slot(c: &Checked, cfg: &Scfg, st: &State, eid: u32, src: u32, arg: ExprId) -> bool {
    use crate::ast::Stmt;
    let string = c.types.str_;
    let table = |ty| matches!(c.types.get(ty), Ty::Slice { inner, .. } if *inner == string);
    if c.ty_of(ExprId(eid)) != string || !table(c.ty_of(arg)) { return false; }
    let Some(ExprRes::Fn(fid)) = super::super::summary::resolved_call(c, eid) else { return false };
    let sig = &c.fns[fid.0 as usize];
    let [(name, ty, _)] = sig.params.as_slice() else { return false };
    if !table(*ty) || sig.ret != string || sig.recv.is_some() || sig.recv_enum.is_some() || sig.fallible
        || sig.has_trust || sig.has_arena_trust || sig.effective_effects().0 != 0 { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    let [stmt] = body.as_slice() else { return false };
    let arena = &c.program.arena;
    let (Stmt::Expr(value) | Stmt::Return(Some(value))) = arena.get_stmt(*stmt).0 else { return false };
    let Expr::Index { base, idx, .. } = arena.get_expr(*value).0 else { return false };
    id == fid && reqs.is_empty() && ens.is_empty() && c.ty_of(*value) == string && c.ty_of(*base) == *ty
        && matches!(c.expr_res.get(base), Some(ExprRes::Local(n)) if n == name)
        && matches!(arena.get_expr(*idx).0, Expr::Int(_)) && table_anchor(c, cfg, st, place_key(cfg, src), arg)
}

// Receiver paths may reach arrays through a pointer. A copied value only includes inline fields.
pub(super) fn inline_storage(c: &Checked, ty: crate::types::TyId, depth: u8, pointers: bool) -> bool {
    if depth >= 8 { return pointers; }
    let ty = match *c.types.get(ty) { Ty::Ptr { inner, .. } if pointers => inner, _ => ty };
    match *c.types.get(ty) {
        Ty::Array { .. } => true,
        Ty::Struct(s) => c.types.structs[s.0 as usize].fields.iter().any(|f| inline_storage(c, f.ty, depth + 1, pointers)),
        _ => false,
    }
}

fn anchor(c: &Checked, facts: &Facts, expr: u32, key: u64) -> bool {
    match root_kind(key) {
        SC_ROOT_PARAM | SC_ROOT_GLOBAL => true,
        SC_ROOT_LOCAL => expr_ty(c, expr).is_some_and(|ty|
            !facts.owns(ty) && !is_view_ty(c, ty) && inline_storage(c, ty, 0, false)),
        _ => false,
    }
}

fn add_anchor(st: &mut State, dst: u64, target: u64, span: ScfgSpan) {
    let _ = add_dep(st, Dep { place: dst, target, origin: span, ..Dep::default() });
}

// A root with the receiver type can supply matching fields through a whole-record copy.
fn retained_target(c: &Checked, cfg: &Scfg, base: ExprId, field: u32, target: u64) -> bool {
    let Some(ty) = (match root_kind(target) {
        SC_ROOT_PARAM => (target as usize & 0x00ff_ffff).checked_sub(1)
            .and_then(|i| cfg.function(c)?.params.get(i)).map(|p| p.1),
        SC_ROOT_LOCAL => cfg.ops.iter().find_map(|o| {
            (o.kind == SC_COPY && root_key(cfg, o.src) == target && cfg.places[o.src as usize].projection_len == 0
                && matches!(c.program.arena.exprs.get(o.origin_expr as usize), Some((Expr::Ident(_), _))))
                .then(|| c.ty_of(ExprId(o.origin_expr)))
        }),
        _ => None,
    }) else { return false };
    let Some(value) = expr_ty(c, field) else { return false };
    let Ty::Ptr { inner, .. } = *c.types.get(c.ty_of(base)) else { return false };
    ty == value && !matches!(c.types.get(ty), Ty::Ptr { inner: item, .. } if *item == inner)
}

// An incoming pointer can retain another object's backing without pointing to that object.
// Rebinding its slot or taking its address leaves the possible pointees unknown.
pub(super) fn incoming_parameter(c: &Checked, cfg: &Scfg, st: &State, base: ExprId, key: u64) -> bool {
    if root_kind(key) != SC_ROOT_PARAM || key != root_only(key) || st.is_addressed(key)
        || !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_)) { return false; }
    let slot = (key & 0x00ff_ffff) as usize;
    if slot == 0 || cfg.function(c).is_none_or(|f| slot > f.params.len()) { return false; }
    !cfg.ops.iter().any(|o| {
        (root_key(cfg, o.dst) == key && cfg.places[o.dst as usize].projection_len == 0)
            || (o.kind == SC_SWAP && (root_key(cfg, o.src) == key || root_key(cfg, o.place) == key))
    })
}

// A literal's field address is also carried on its root for whole-value reads.
// Narrow only unambiguous copies with a matching loan on a disjoint field.
pub(super) fn siblings(st: &State, key: u64) -> bool { sibling_loans(st, key, false) }

fn sibling_loans(st: &State, key: u64, boolean: bool) -> bool {
    let root = root_only(key);
    if key == root || key & (1 << 52) != 0 || !local_temp(root) { return false; }
    let mut found = false;
    for &d in &st.deps {
        if root_only(d.place) != root { continue; }
        if d.place != root {
            if overlap(d.place, key) { return false; }
            continue;
        }
        // A Boolean cannot carry an address. Only skip a parameter loan duplicated on a disjoint field.
        let anchor = boolean && root_kind(d.target) == SC_ROOT_PARAM && root_only(d.target) == d.target
            && d == Dep { place: root, target: d.target, origin: d.origin, ..Dep::default() };
        if !anchor && (!d.address || d.kind != 1 || d.conditional || d.epoch || d.carried || d.storage.is_some()) {
            return false;
        }
        // A write through a field can stale the record before a second write stales the field.
        // Only a Boolean read can ignore which write invalidated each copy of the same address.
        if !st.deps.iter().any(|p| {
            if p.place == root || root_only(p.place) != root { return false; }
            let mut expected = Dep { place: p.place, ..d };
            if boolean && !st.saturated && p.generation != 0 && d.generation != 0 {
                expected.reset_op = p.reset_op;
            }
            *p == expected
        }) { return false; }
        found |= !anchor;
    }
    found
}

// Selecting r.x first copies r, then reads the copy. A method lookup also has
// a projection, but observes the entire receiver.
pub(super) fn sibling_read(select: Option<&Checked>, cfg: &Scfg, st: &State, pid: u32) -> bool {
    if st.deps.len() < 2 { return false; }
    let Some(index) = st.current_op.checked_sub(1).map(|i| i as usize) else { return false };
    let Some(op) = cfg.ops.get(index) else { return false };
    let Some(p) = cfg.places.get(pid as usize) else { return false };
    if p.projection_len != 0 {
        if op.place != pid || !matches!(op.kind, SC_COPY | SC_CALL) || p.root_kind != SC_ROOT_LOCAL { return false; }
        let start = p.projection_start as usize;
        let Some(path) = cfg.projections.get(start..start + p.projection_len as usize) else { return false };
        let boolean = op.kind == SC_COPY && op.subkind == 1 && op.src == pid
            && select.is_some_and(|c| expr_ty(c, op.origin_expr) == Some(c.types.bool_));
        return path.iter().all(|pr| pr.kind == SC_PROJ_FIELD) && sibling_loans(st, place_key(cfg, pid), boolean);
    }
    let Some(c) = select else { return false };
    if op.kind != SC_COPY || op.src != pid { return false; }
    let field = if op.src == op.place && p.root_kind == SC_ROOT_LOCAL {
        let Some(next) = cfg.ops.get(index + 1) else { return false };
        if next.block != op.block || next.kind != SC_COPY || next.src != op.dst { return false; }
        next
    } else if p.root_kind == SC_ROOT_TEMP { op } else { return false };
    let id = ExprId(field.origin_expr);
    let Some(ExprRes::FieldAccess(_, i)) = c.expr_res.get(&id) else { return false };
    let Expr::Field { base, .. } = c.program.arena.get_expr(id).0 else { return false };
    let Some(slot) = cfg.places.get(field.place as usize) else { return false };
    if slot.root_kind != SC_ROOT_LOCAL || slot.projection_len != 1 || !matches!(c.types.get(c.ty_of(*base)), Ty::Struct(_)) { return false; }
    let projected = place_key(cfg, field.place);
    projected == compose_field(root_only(projected), *i as u64)
        && siblings(st, compose_field(root_key(cfg, pid), *i as u64)) && !is_view_expr(c, field.origin_expr)
}

fn field(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, op: ScfgOp, keys: (u64, u64), base: ExprId) {
    let (dst, src) = keys;
    let projected = place_key(cfg, op.place);
    // A rejected take can carry projected or whole-record loans, but never
    // creates a borrow of the field itself.
    let take = op.flags == SC_TAKE_FIELD;
    if projected != u64::MAX && projected != src && (take || has_deps(st, projected)) {
        st.copy_deps(dst, projected);
        if !take || has_deps(st, dst) { return; }
    }
    let index = match c.expr_res.get(&ExprId(op.origin_expr)) {
        Some(ExprRes::FieldAccess(_, i) | ExprRes::SelfField(_, i) | ExprRes::WithField(_, _, i)) => *i as u64,
        _ => 0,
    };
    let pointer = matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. });
    let sibling = !pointer && sibling_read(Some(c), cfg, st, op.src);
    let indexed = matches!(c.program.arena.get_expr(base).0, Expr::Index { .. });
    let base_key = alias::expr_key(c, cfg, base, 0);
    let mut incoming = None;
    let record = expr_ty(c, op.origin_expr).is_some_and(|t| matches!(c.types.get(t), Ty::Struct(_)));
    // A field store can leave a record with child loans and no loan on the record itself.
    let mut copy = if record && !pointer && projected != u64::MAX && projected != src {
        st.copied_deps(dst, projected, true)
    } else { Vec::new() };
    for d in &st.deps {
        if sibling || d.place != src { continue; }
        if !d.physical() { copy.push(Dep { place: dst, ..*d }); continue; }
        if !indexed && (pointer || (base_key != u64::MAX && d.target == base_key)) {
            let target = compose_field(d.target, index);
            let start = copy.len();
            if record && d.address && d.generation == 0 {
                record_deps(st, dst, target, d.conditional, &mut copy);
            } else {
                copy.extend(st.deps.iter().filter(|child| child.place == target && child.target != dst)
                    .map(|child| Dep { place: dst, ..*child }));
            }
            if copy.len() != start { continue; }
            // Keep a retained root intact unless its address supplied an explicit loan.
            if !d.address && d.target != base_key && d.target == root_only(d.target)
                && (root_kind(d.target) == SC_ROOT_LOCAL || (root_kind(d.target) == SC_ROOT_PARAM && !st.is_addressed(d.target)))
                && *incoming.get_or_insert_with(|| incoming_parameter(c, cfg, st, base, base_key))
                && retained_target(c, cfg, base, op.origin_expr, d.target) {
                copy.push(Dep { place: dst, origin: op.span, ..*d });
            } else if target != dst && !(take && target == projected) {
                // Stale backing loans with an uncertain path already overlap the whole owner.
                let target = if d.generation != 0 && !d.address && target & (1 << 52) != 0 {
                    root_only(target) | (1 << 52)
                } else { target };
                copy.push(Dep { place: dst, target, generation: d.generation, reset_op: d.reset_op, conditional: d.conditional, origin: op.span, ..Dep::default() });
            }
        } else if d.target != dst {
            copy.push(Dep { place: dst, origin: op.span, ..*d });
        }
    }
    st.clear_deps(dst);
    if !take && copy.is_empty() && projected != u64::MAX && anchor(c, facts, op.origin_expr, projected) {
        add_anchor(st, dst, projected, op.span);
    } else {
        for d in copy { let _ = add_dep(st, d); }
    }
}

// A join can supply multiple addresses. Each contributes its own conditional subtree.
fn record_deps(st: &State, dst: u64, src: u64, conditional: bool, out: &mut Vec<Dep>) {
    let uncertain = conditional || src & (1 << 52) != 0;
    out.extend(st.copied_deps(dst, src, true).into_iter().map(|mut d| {
        d.conditional |= uncertain;
        d
    }));
}

fn deref(c: &Checked, st: &mut State, facts: &Facts, op: ScfgOp, dst: u64, src: u64, exact: bool) {
    let mut copy = Vec::new();
    let mut found = false;
    let ty = expr_ty(c, op.origin_expr);
    let record = ty.is_some_and(|t| matches!(c.types.get(t), Ty::Struct(_)));
    let pointer_value = ty.is_some_and(|t| matches!(c.types.get(t), Ty::Ptr { .. }));
    for d in &st.deps {
        if d.place != src { continue; }
        if !d.physical() { copy.push(Dep { place: dst, ..*d }); continue; }
        found = true;
        let start = copy.len();
        let precise = exact && d.address && !d.conditional && d.generation == 0 && d.target & (1 << 52) == 0;
        if exact && record && d.address && d.generation == 0 {
            record_deps(st, dst, d.target, d.conditional, &mut copy);
            if copy.len() != start { continue; }
        }
        copy.extend(st.deps.iter().copied().filter(|child| child.target != dst && if !pointer_value || precise {
            child.place == d.target
        } else { root_only(child.place) == root_only(d.target) })
            .map(|child| if !pointer_value { Dep { place: dst, ..child } } else { Dep {
                place: dst,
                target: if precise { child.target } else { child.target | (1 << 52) },
                generation: child.generation.max(d.generation), reset_op: child.reset_from(*d),
                conditional: child.conditional || d.conditional || !precise, ..child
            } }));
        if copy.len() == start && d.target != dst && (anchor(c, facts, op.origin_expr, d.target)
            || !pointer_value && ty.is_some_and(|t| facts.owns(t)) && call::element_address::load_source(st, *d)) {
            let target = if pointer_value && !precise { d.target | (1 << 52) } else { d.target };
            copy.push(Dep { place: dst, target, generation: d.generation, reset_op: d.reset_op,
                conditional: d.conditional || (pointer_value && !precise), origin: op.span, ..Dep::default() });
        }
    }
    if found {
        st.clear_deps(dst);
        for d in copy { let _ = add_dep(st, d); }
    } else { st.copy_deps(dst, src); }
}

// A pointer cast to uint can cross a branch or a direct binding before a caller
// reinterprets it. Preserve concrete backing only, without anchoring plain numbers.
pub(super) fn address_bits(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, src: u64) -> bool {
    if expr_ty(c, op.origin_expr) != Some(c.types.u64_) { return false; }
    let Some((expr, _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { return false };
    let direct = match expr {
        Expr::Ident(_) => true,
        Expr::Cast { inner, .. } => matches!(c.program.arena.get_expr(*inner).0, Expr::Ident(_)),
        _ => false,
    };
    direct
        && cfg.places.get(op.dst as usize).is_some_and(|p| p.projection_len == 0)
        && (op.kind == SC_ASSIGN || op.subkind == 0)
        && st.deps.iter().any(|d| d.place == src)
}

// A const optional binding borrows the pointer slot. A dereference also
// borrows the pointee even when its scalar payload has no other dependencies.
fn optional_loans(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, dst: u64) {
    let Some((expr, _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { return };
    let (Expr::Deref(base) | Expr::Field { base, .. }) = *expr else { return };
    if !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) { return; }
    let src = alias::expr_key(c, cfg, base, 0);
    if src == u64::MAX { return; }
    add_anchor(st, dst, src, op.span);
    if !matches!(expr, Expr::Deref(_)) { return; }
    for i in 0..st.deps.len() {
        let d = st.deps[i];
        if d.place == src && d.physical() { add_anchor(st, dst, d.target, op.span); }
    }
}

mod record;
fn ended_receiver(cfg: &Scfg, st: &State, place: u32) -> bool {
    if place == SC_NO || (st.moved.is_empty() && st.closed.is_empty()) { return false; }
    let key = place_key(cfg, place); if key == u64::MAX { return false; }
    let root = root_only(key);
    event(&st.moved, key).is_some() || event(&st.closed, key).is_some() || (key != root
        && (event(&st.moved, root).is_some() || event(&st.closed, root).is_some()))
}

pub(super) fn transfer(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, op: ScfgOp) {
    let dst = place_key(cfg, op.dst); let src = place_key(cfg, op.src);
    if dst == u64::MAX { return; }
    let ty = expr_ty(c, op.origin_expr);
    // A borrowed payload retains its slot even when its value contains only a scalar handle.
    let payload = matches!(op.flags, SC_BIND_PAYLOAD | SC_BIND_INTERIOR);
    let view = payload || ty.is_some_and(|t| is_view_ty(c, t));
    if view && root_kind(dst) == SC_ROOT_TEMP
        && (named_vector_copy(c, cfg, st, facts, op, src) || record::completed(c, cfg, st, op, src)) {
        st.clear_deps(dst);
        return;
    }
    let bits = address_bits(c, cfg, st, op, src);
    // A branch can write a new owned result to the same temporary on each iteration.
    let temp = root_kind(dst) == SC_ROOT_TEMP;
    if !temp || (dst == root_only(dst) && root_only(src) != dst && ty.is_some_and(|t| facts.owns(t))) {
        st.clear_moved_closed(dst);
    }
    if !temp {
        if bits { st.reborrow(dst, src); }
        else if ty.is_some() && !view { st.clear_deps(dst); }
        else { st.reborrow_or_anchor(dst, src, if root_kind(src) != SC_ROOT_TEMP { src } else { u64::MAX }, op.span, 0); }
        if payload { optional_loans(c, cfg, st, op, dst); }
        if !view { st.inval(dst, op.span, false); }
        st.update_split(c, cfg, dst, src, op.origin_expr);
    } else if bits { st.copy_deps(dst, src); }
    else if ty.is_some_and(|t| is_scalar_ty(c, t)) || (op.subkind == 1 && !view) {
        let call = c.expr_res.get(&ExprId(op.origin_expr));
        if matches!(call, Some(ExprRes::MethodCall { .. })) && ended_receiver(cfg, st, op.place) {
            st.copy_deps(dst, src);
        } else if !matches!(call, Some(ExprRes::MethodCall { .. } | ExprRes::IfaceCall { .. })) {
            st.clear_deps(dst);
        } else {
            temporary(c, cfg, st, facts, op);
        }
    } else { temporary(c, cfg, st, facts, op); }
}

fn copied_element(c: &Checked, facts: &Facts, inner: crate::types::TyId) -> bool {
    !facts.owns(inner) && (inner == c.types.str_ || matches!(c.types.get(inner), Ty::Struct(sid)
        if c.types.structs[sid.0 as usize].fields.iter().all(|f| f.ty == c.types.str_ || is_scalar_ty(c, f.ty))))
}

fn temporary(c: &Checked, cfg: &Scfg, st: &mut State, facts: &Facts, op: ScfgOp) {
    let (dst, src, root) = (place_key(cfg, op.dst), place_key(cfg, op.src), root_key(cfg, op.dst));
    let ty = expr_ty(c, op.origin_expr);
    if dst != root && expr_ty(c, op.origin_expr).is_some_and(|ty| !is_view_ty(c, ty) && !facts.owns(ty)) {
        st.clear_deps(dst);
        return;
    }
    let Some((expr, _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { st.copy_deps(dst, src); return };
    match expr {
        Expr::Field { base, name } => {
            let id = ExprId(op.origin_expr);
            let storage = alias::storage_pointer(c, id, *base, name);
            let method = matches!(c.expr_res.get(&id), Some(ExprRes::MethodCall { .. } | ExprRes::IfaceCall { .. }));
            if storage && matches!(c.types.get(c.ty_of(*base)), Ty::Ptr { .. }) {
                // A pointer to the descriptor stays valid when its backing changes. A pointer into it does not.
                st.clear_deps(dst);
                prop_slot(cfg, st, dst, op.src, op.span, 0, false, false);
            } else if storage || method { st.copy_deps(dst, src); }
            else { field(c, cfg, st, facts, op, (dst, src), *base); }
            // An untracked allocation pointer remains tied to the owning receiver.
            let owner = facts.owns(c.ty_of(*base));
            if (storage && c.vec_buf_elem(c.ty_of(*base)).is_some())
                || (owner && (method || matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. })) && !has_deps(st, dst)) {
                let key = alias::expr_key(c, cfg, *base, 0);
                let target = if key != u64::MAX && root_kind(key) != SC_ROOT_TEMP { key } else { src };
                add_anchor(st, dst, target, op.span);
            } else if (method && owner && root_kind(src) == SC_ROOT_TEMP)
                || ((method || storage) && !has_deps(st, dst) && root_kind(src) != SC_ROOT_TEMP) {
                add_anchor(st, dst, src, op.span);
            }
        }
        Expr::Deref(_) => deref(c, st, facts, op, dst, src, true),
        Expr::Index { base, idx, .. } => {
            if matches!(c.types.get(c.ty_of(*base)), Ty::Ptr { .. })
                && ty.is_some_and(|t| matches!(c.types.get(t), Ty::Ptr { .. })) {
                let exact = matches!(c.program.arena.get_expr(*idx).0, Expr::Int(0));
                deref(c, st, facts, op, dst, src, exact);
                return;
            }
            if let Ty::Slice { inner, .. } = *c.types.get(c.ty_of(*base))
                && copied_element(c, facts, inner)
                && table_anchor(c, cfg, st, src, *base) {
                st.clear_deps(dst);
                return;
            }
            if matches!(c.types.get(c.ty_of(*base)), Ty::Slice { .. }) && st.source_deps(src).any(|d| d.kind == TABLE) {
                st.clear_deps(dst);
                projection::copy_elements(st, dst, src, true);
                return;
            }
            st.copy_deps(dst, src);
            let descriptor = matches!(c.types.get(c.ty_of(*base)), Ty::Slice { inner, .. }
                if is_view_ty(c, *inner) && !facts.owns(*inner));
            if !descriptor && !has_deps(st, dst) && root_kind(src) != SC_ROOT_TEMP { add_anchor(st, dst, src, op.span); }
            if is_view_expr(c, op.origin_expr) {
                let whole: Vec<_> = st.deps.iter().copied().filter(|d|
                    d.place == dst && field_tag(d.target) != 0 && root_kind(d.target) == SC_ROOT_PARAM).collect();
                for d in whole { let _ = add_dep(st, Dep { target: root_only(d.target), ..d }); }
            }
        }
        // A copied table still names the same slots after its elements acquire backing.
        Expr::Ident(_) if dst == root && root_kind(src) == SC_ROOT_PARAM
            && ty.is_some_and(|ty| matches!(c.types.get(ty), Ty::Slice { inner, .. }
                if copied_element(c, facts, *inner) && is_view_ty(c, *inner)))
            && incoming_parameter(c, cfg, st, ExprId(op.origin_expr), src) => {
            st.clear_deps(dst);
            projection::borrow_table(st, dst, src, op.span);
        }
        _ => {
            st.copy_deps(dst, src);
            // Retained strings do not replace the address of the vector itself.
            if op.origin_expr != SC_NO && reach::string_vector(c, cfg, st, ExprId(op.origin_expr), src).is_some()
                && incoming_parameter(c, cfg, st, ExprId(op.origin_expr), src) {
                let _ = add_dep(st, Dep { place: dst, target: src, origin: op.span, kind: 1, address: true, ..Dep::default() });
            } else if !has_deps(st, dst) && anchor(c, facts, op.origin_expr, src) {
                projection::anchor_external(c, st, dst, src, op);
                if !has_deps(st, dst) { add_anchor(st, dst, src, op.span); }
            }
            if dst != root {
                let copy: Vec<_> = st.deps.iter().copied().filter(|d| d.place == dst).collect();
                for d in copy { let _ = add_dep(st, Dep { place: root, ..d }); }
            }
        }
    }
}
