//! Direct field paths and indexed table reads at operand evaluation.
use super::*;
use crate::ast::Stmt;
mod value;
use crate::check::scfg::summary::{VecOp, direct_call_id, vec_op};

pub(in super::super) fn slice_call(c: &Checked, id: u32) -> bool {
    direct_call_id(c, id).is_some_and(|fid| vec_op(c, &c.fns[fid as usize]) == VecOp::Slice)
}

// Alias checks read the evaluated slice even across a branch. Use the same
// places for liveness so a rebound receiver cannot change the table identity.
pub(in super::super) fn places(
    c: &Checked,
    cfg: &Scfg,
    before: usize,
    id: ExprId,
    mut read: impl FnMut(u32),
) {
    value::visit(c, id, &mut |base| {
        if let Some(call) = cfg
            .ops
            .iter()
            .take(before)
            .rev()
            .find(|o| o.kind == SC_CALL && o.origin_expr == base.0)
        {
            read(call.dst);
        }
    });
}

pub(super) fn reads(
    c: &Checked,
    cfg: &Scfg,
    st: &State,
    id: ExprId,
    group: usize,
    out: &mut Vec<AliasPlace>,
) {
    places(c, cfg, st.current_op as usize, id, |dst| {
        let table = place_key(cfg, dst);
        for d in st
            .deps
            .iter()
            .filter(|d| d.place == table && d.kind == TABLE && d.physical())
        {
            out.push(AliasPlace {
                key: d.target,
                group,
                mutable: false,
                expr: Some(id),
                slot_address: false,
                direct: false,
            });
        }
    });
}

pub(super) struct FieldPath {
    leaf: ExprId,
    depth: usize,
}

// A compact key can lose field boundaries. Recover them only on the actual
// slot, never on a loaded pointer or a transitive backing dependency.
pub(super) fn fields(c: &Checked, mut id: ExprId) -> Option<FieldPath> {
    let arena = &c.program.arena;
    if let Expr::AddrOf(inner) = *arena.get_expr(id).0 { id = inner; }
    if let Expr::Index { base, .. } = *arena.get_expr(id).0
        && matches!(c.vec_buf_elem(c.ty_of(base)), Some((_, false, elem)) if elem == c.types.str_) {
        id = base;
    }
    let leaf = id;
    let mut depth = 0;
    while let Expr::Field { base, ref name } = *arena.get_expr(id).0 {
        let Some(ExprRes::FieldAccess(..)) = c.expr_res.get(&id) else { return None };
        if storage_pointer(c, id, base, name) { return None; }
        match c.types.get(c.ty_of(base)) {
            Ty::Struct(_) => {}
            Ty::Ptr { inner, .. } if matches!(c.types.get(*inner), Ty::Struct(_))
                && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) => {}
            _ => return None,
        }
        depth += 1;
        id = base;
    }
    // An unqualified receiver or use field is the first path component.
    match c.expr_res.get(&id)? {
        ExprRes::Local(_) | ExprRes::Global(_) => {}
        ExprRes::SelfField(..) | ExprRes::WithField(..) => depth += 1,
        _ => return None,
    }
    Some(FieldPath { leaf, depth })
}

impl FieldPath {
    fn pop(&mut self, c: &Checked) -> Option<usize> {
        self.depth = self.depth.checked_sub(1)?;
        let field = c.expr_res.get(&self.leaf)?;
        if let Expr::Field { base, .. } = *c.program.arena.get_expr(self.leaf).0 { self.leaf = base; }
        match field {
            ExprRes::FieldAccess(_, i) | ExprRes::SelfField(_, i) | ExprRes::WithField(_, _, i) => Some(*i),
            _ => None,
        }
    }
}

// Compare fields at equal depth. A prefix still overlaps.
fn disjoint_fields(c: &Checked, left: ExprId, right: ExprId) -> Option<bool> {
    let mut x = fields(c, left)?;
    let mut y = fields(c, right)?;
    while x.depth > y.depth { x.pop(c)?; }
    while y.depth > x.depth { y.pop(c)?; }
    while x.depth != 0 {
        if x.pop(c)? != y.pop(c)? { return Some(true); }
    }
    Some(false)
}

// The bounded expression walk can miss a deep address. Its borrow
// already records the precise place before the compact key saturates.
pub(super) fn deep_slot(c: &Checked, cfg: &Scfg, st: &State, id: ExprId, pid: u32) -> u64 {
    if pid == SC_NO || fields(c, id).is_none() { return u64::MAX; }
    cfg.ops.iter().take(st.current_op as usize).rev()
        .find(|o| o.kind == SC_BORROW && o.origin_expr == id.0 && o.dst == pid)
        .map(|o| place_key(cfg, o.place))
        .filter(|&k| root_kind(k) != SC_ROOT_TEMP && saturated_path(k))
        .unwrap_or(u64::MAX)
}

// Two different pointer fields may still select the same record. Only
// compare terminal members when the selected types agree. Otherwise one
// member could contain the other.
fn address(c: &Checked, expr: ExprId) -> (u8, Option<ExprId>) {
    let arena = &c.program.arena;
    let leaf = match *arena.get_expr(expr).0 {
        Expr::AddrOf(id) | Expr::Slice { base: id, .. } => id,
        _ => expr,
    };
    let mut id = leaf;
    loop {
        match *arena.get_expr(id).0 {
            Expr::Field { base, .. } => {
                if matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. })
                    && !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_) | ExprRes::Global(_))) {
                    if id != leaf { return (write::EXTERNAL, None); }
                    return (write::storage(c, c.ty_of(leaf), &mut 64), Some(leaf));
                }
                id = base;
            }
            // An array can itself live behind a pointer field.
            Expr::Index { base, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Array { .. })
                || matches!(c.vec_buf_elem(c.ty_of(base)), Some((_, false, _))) => id = base,
            Expr::Ident(_) => break,
            _ => return (write::EXTERNAL, None),
        }
    }
    (write::storage(c, c.ty_of(leaf), &mut 64), None)
}

// A store into a string table need not change the buffer beside it.
// Only a precise first-formal write with matching record types qualifies.
fn table_write(c: &Checked, left: ExprId, right: ExprId, mut fields: u64) -> bool {
    if fields == 0 || fields & (1 << 63) != 0 || c.ty_of(left) != c.ty_of(right) { return false; }
    let Ty::Ptr { inner, .. } = c.types.get(c.ty_of(left)) else { return false };
    let Ty::Struct(sid) = c.types.get(*inner) else { return false };
    let record = &c.types.structs[sid.0 as usize];
    while fields != 0 {
        let Some(f) = record.fields.get(fields.trailing_zeros() as usize) else { return false };
        if write::storage(c, f.ty, &mut 64) & (write::BYTE | write::EXTERNAL) != 0 { return false; }
        fields &= fields - 1;
    }
    true
}

fn shared_target(c: &Checked, left: ExprId, right: ExprId, writes: u64) -> bool {
    let (a, x) = address(c, left);
    let (b, y) = address(c, right);
    if (a | b) & write::EXTERNAL != 0 { return true; }
    let mixed = write::STRING | write::BYTE;
    if a & b & mixed == mixed {
        if !table_write(c, left, right, writes) { return true; }
    } else if (a & write::STRING != 0 && b & write::BYTE != 0)
        || (b & write::STRING != 0 && a & write::BYTE != 0) { return true; }
    if x.is_none() && y.is_none() { return false; }
    let Some((x, y)) = x.zip(y) else { return true };
    if c.ty_of(x) != c.ty_of(y) { return true; }
    match (c.expr_res.get(&x), c.expr_res.get(&y)) {
        (Some(ExprRes::FieldAccess(s, i)), Some(ExprRes::FieldAccess(t, j))) => s == t && i == j,
        _ => true,
    }
}

// Operands can carry a pointer to a sibling. Only explicit projections
// supply a field path here. The receiver, a nested initializer and a
// projected operand's backing are checked separately.
fn projected(c: &Checked, id: ExprId) -> bool {
    if arena_ty(c, c.ty_of(id)) { return false; }
    match *c.program.arena.get_expr(id).0 {
        Expr::AddrOf(inner) => matches!(c.program.arena.get_expr(inner).0, Expr::Field { .. } | Expr::Index { .. })
            || matches!(c.types.get(c.ty_of(inner)), Ty::Bytes | Ty::Slice { .. }),
        Expr::Field { .. } => matches!(c.types.get(c.ty_of(id)), Ty::Str | Ty::Bytes | Ty::Slice { .. }),
        Expr::Slice { .. } => true,
        Expr::Index { base, .. } => matches!(c.vec_buf_elem(c.ty_of(base)),
            Some((_, false, elem)) if elem == c.types.str_),
        _ => false,
    }
}

// The inner scalar call finishes before the outer call uses its first
// operand. Only a direct parameter or the address of a scalar local is stable.
pub(super) fn stable_slot(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, call: ExprId, vals: &[AliasPlace],
) -> bool {
    let Some((effect, prior)) = vals.split_last() else { return false };
    if effect.group != 1 || effect.expr.is_some() || !effect.mutable || prior.is_empty() { return false; }
    let key = effect.key;
    if st.saturated || key != root_only(key) || c.ty_of(call) != c.types.void { return false; }
    let arena = &c.program.arena;
    let Expr::Call { args, .. } = arena.get_expr(call).0 else { return false };
    let [slot, scalar] = args.as_slice() else { return false };
    if prior.iter().any(|v| v.group != 0 || v.key != key || v.expr != Some(slot.value)) { return false; }
    let Expr::Call { args, .. } = arena.get_expr(scalar.value).0 else { return false };
    let [other] = args.as_slice() else { return false };
    let ty = c.ty_of(slot.value);
    if ty != c.ty_of(other.value) || !matches!(c.types.get(ty),
        Ty::Ptr { inner, is_const: false } if is_scalar_ty(c, *inner)) { return false; }
    let stable = |id| {
        let local = match *arena.get_expr(id).0 {
            Expr::AddrOf(x) if root_kind(key) == SC_ROOT_LOCAL => x,
            Expr::Ident(_) if root_kind(key) == SC_ROOT_PARAM => id,
            _ => return false,
        };
        matches!(arena.get_expr(local).0, Expr::Ident(_))
            && matches!(c.expr_res.get(&local), Some(ExprRes::Local(_))) && expr_key(c, cfg, local, 0) == key
    };
    stable(slot.value) && stable(other.value) && !st.deps.iter().any(|d| d.place == key)
        && (root_kind(key) != SC_ROOT_PARAM || copy::incoming_parameter(c, cfg, st, slot.value, key))
        && write::reservation_call(c, sum, call, 2) && write::reservation_call(c, sum, scalar.value, 1)
}

// A local slice field can already have an exact backing loan. Those
// targets participate in the same pairwise checks as the descriptors.
fn local_slice(c: &Checked, st: &State, id: ExprId, key: u64) -> bool {
    if root_kind(key) != SC_ROOT_LOCAL || key == root_only(key) || key & (1 << 52) != 0
        || !matches!(c.program.arena.get_expr(id).0, Expr::Field { .. })
        || !matches!(c.types.get(c.ty_of(id)), Ty::Slice { inner, .. } if is_scalar_ty(c, *inner)) {
        return false;
    }
    let mut deps = st.deps.iter().filter(|d| d.place == key);
    let Some(d) = deps.next() else { return false };
    deps.next().is_none() && d.kind == 1 && d.generation == 0 && !d.address && !d.conditional
        && !d.epoch && !d.carried && d.storage.is_none() && root_kind(d.target) == SC_ROOT_LOCAL
        && d.target == root_only(d.target) && !st.deps.iter().any(|s| root_only(s.place) == d.target)
}

pub(super) fn may_overlap(c: &Checked, st: &State, a: &AliasPlace, b: &AliasPlace, checks: &Checks) -> bool {
    let hit = overlap(a.key, b.key);
    if !a.direct || !b.direct || root_only(a.key) != root_only(b.key) { return hit; }
    let Some((left, right)) = a.expr.zip(b.expr) else { return hit };
    if hit {
        let index_root = |key, id| key == root_only(key)
            && matches!(c.program.arena.get_expr(id).0, Expr::Index { .. });
        if (a.key | b.key) & (1 << 52) == 0 && !index_root(a.key, left) && !index_root(b.key, right) {
            return true;
        }
        if disjoint_fields(c, left, right) != Some(true) { return true; }
    }
    if !(hit || projected(c, left) && projected(c, right)) { return false; }
    if checks.returns && matches!(c.program.arena.get_expr(left).0, Expr::Slice { .. })
        && matches!(c.program.arena.get_expr(right).0, Expr::Slice { .. }) { return true; }
    shared_target(c, left, right, if hit { 0 } else { checks.writes })
        && (hit || !(local_slice(c, st, left, a.key) && local_slice(c, st, right, b.key)))
}

// An indexed view copy records the projected input and its whole parameter.
// Both anchors describe the same projection only if there are no other
// sources. Keep both for checks against aliases and nested writes.
pub(super) fn indexed_strings(
    c: &Checked, cfg: &Scfg, st: &State, id: ExprId, temp: u64, field: u64,
) -> bool {
    let root = root_only(field);
    if st.saturated || root_kind(root) != SC_ROOT_PARAM || field == root || root_kind(temp) != SC_ROOT_TEMP
        || temp != root_only(temp) || c.ty_of(id) != c.types.str_ { return false; }
    let arena = &c.program.arena;
    let Expr::Index { base, .. } = *arena.get_expr(id).0 else { return false };
    let (Expr::Field { base: param, .. }, span) = arena.get_expr(base) else { return false };
    if !matches!(c.vec_buf_elem(c.ty_of(base)), Some((_, false, elem)) if elem == c.types.str_)
        || !matches!(c.expr_res.get(&base), Some(ExprRes::FieldAccess(..))) { return false; }
    let mut seen = 0;
    for &d in &st.deps {
        if root_only(d.place) == root { return false; }
        if root_only(d.place) != temp { continue; }
        if d.origin.file != span.file.0 || d.origin.start != span.start
            || d != (Dep { place: temp, target: d.target, origin: d.origin, ..Dep::default() }) { return false; }
        if d.target == root { seen |= 1; }
        else if d.target == field { seen |= 2; }
        else { return false; }
    }
    seen == 3 && matches!(arena.get_expr(*param).0, Expr::Ident(_)) && stable_input(c, cfg, root)
}

fn stable_input(c: &Checked, cfg: &Scfg, root: u64) -> bool {
    let slot = (root & 0x00ff_ffff) as usize;
    if slot == 0 || cfg.function(c).is_none_or(|f| slot > f.params.len()) { return false; }
    // Taking a sibling's address also marks the root addressed. Only an
    // address of the parameter itself exposes the entire slot.
    let whole = |pid| root_key(cfg, pid) == root && cfg.places[pid as usize].projection_len == 0;
    !cfg.ops.iter().any(|o| whole(o.dst) || (o.kind == SC_BORROW && whole(o.place))
        || (o.kind == SC_SWAP && (root_key(cfg, o.src) == root || root_key(cfg, o.place) == root)))
}

// Only the caller's two direct operands may overlap. A different backing
// dependency or nested mutation requires the normal alias check.
pub(super) fn inline_projection(
    c: &Checked, facts: &Facts, call: ExprId, cs: super::super::super::summary::FnSummary, vals: &[AliasPlace],
) -> bool {
    let (Some(l), Some(r)) = (vals.first(), vals.last()) else { return false };
    let (dst, src) = if l.mutable { (l, r) } else { (r, l) };
    // A scalar store can also record a shared read of the same pointer.
    if l.group != 0 || r.group != 1 || vals.iter().any(|v| {
        let x = if v.group == 0 { l } else { r };
        v.key != x.key || v.expr != x.expr || v.mutable && v.group != dst.group
    }) { return false; }
    let root = dst.key;
    if !matches!(root_kind(root), SC_ROOT_PARAM | SC_ROOT_LOCAL) || (root | src.key) & (1 << 52) != 0
        || cs.ret_a | cs.ret_b != 0 || cs.ret_all || cs.glob_all
        || cs.close_p | cs.reset_p | cs.invoke_p | cs.close_borrow | cs.must_close | cs.glob_mut != 0 { return false; }
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else { return false };
    let Some(sig) = call_sig(c, *callee) else { return false };
    if sig.params.len() != args.len() || sig.has_trust || sig.has_arena_trust || sig.fallible
        || sig.declared_effects.0 | sig.inferred_effects.0 != 0 { return false; }
    // Both sides must select the same inline record. A loaded pointer
    // can refer to a different record even with matching field numbers.
    let inline = |id| matches!(c.expr_res.get(&id), Some(ExprRes::Local(_)))
        || matches!(c.types.get(c.ty_of(id)), Ty::Struct(_)) && fields(c, id).is_some();
    let (sid, owner, slot, pi, ai, writes) = if let Some(sid) = sig.recv {
        if args.len() != 1 || dst.group != 0 { return false; }
        match *arena.get_expr(*callee).0 {
            Expr::Ident(_) => {}
            Expr::Field { base, .. } if inline(base) => {}
            _ => return false,
        }
        let mask = cs.mut_self_fmask | cs.scalar_self_fmask;
        if mask == 0 || mask & (1 << 63) != 0 { return false; }
        (sid, "self", 0, 0, 0, mask)
    } else {
        if args.len() != 2 || sig.recv_enum.is_some() || root != root_only(root) { return false; }
        let param = |i| actual_args(c, call.0).nth(i)?.param;
        let Some((w, p)) = param(dst.group).zip(param(src.group)) else { return false };
        if w >= 2 || p >= 2 || w == p { return false; }
        let (name, ty, use_fields) = &sig.params[w];
        let id = args[dst.group].value;
        if *use_fields || c.ty_of(id) != *ty || !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_)))
            || !matches!(c.types.get(*ty), Ty::Ptr { is_const: false, .. }) { return false; }
        let Some((sid, true)) = c.types.struct_id_of(*ty) else { return false };
        // There is no field mask for every formal. Require a direct store
        // through this exact parameter on every statement below.
        (sid, name.as_str(), w + 1, p, src.group, 0)
    };
    let (_, ty, use_fields) = sig.params[pi];
    if (cs.mut_p | cs.scalar_mut) != 1 << slot || use_fields
        || !matches!(c.types.get(ty), Ty::Slice { is_const: true, .. }) { return false; }
    let Expr::Slice { base, start, end } = *arena.get_expr(args[ai].value).0 else { return false };
    let Some(ExprRes::SelfField(s, index) | ExprRes::FieldAccess(s, index)) = c.expr_res.get(&base)
        else { return false };
    if let Expr::Field { base: parent, .. } = *arena.get_expr(base).0
        && !inline(parent) { return false; }
    if *s != sid || *index >= 63 || writes & (1 << index) != 0 || src.key != compose_field(root, *index as u64)
        || !matches!(c.types.get(c.ty_of(base)), Ty::Array { inner, .. } if is_scalar_ty(c, *inner)) { return false; }
    let Some((fid, _, req, ens, body)) = c.fn_bodies.get(sig.id.0 as usize) else { return false };
    if *fid != sig.id || !req.is_empty() || !ens.is_empty() || body.is_empty() { return false; }
    let mut budget = 384;
    let mut read = |e| read::expr(c, facts, e, 0, &mut budget, true);
    [start, end].into_iter().flatten().all(&mut read) && body.iter().all(|&stmt| {
        let lhs = match *arena.get_stmt(stmt).0 {
            Stmt::Assign { target, value, .. } if read(value) => target,
            Stmt::IncDec { target, .. } => target,
            _ => return false,
        };
        if !is_scalar_ty(c, c.ty_of(lhs)) { return false; }
        let field = match *arena.get_expr(lhs).0 {
            Expr::Index { base, idx, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Array { .. })
                && read(idx) => base,
            _ => lhs,
        };
        let member = match c.expr_res.get(&field) {
            Some(ExprRes::SelfField(_, i)) if slot == 0 => *i,
            Some(ExprRes::FieldAccess(_, i)) if matches!(*arena.get_expr(field).0, Expr::Field { base, .. }
                if matches!(c.expr_res.get(&base), Some(ExprRes::Local(n)) if n == owner)) => *i,
            _ => return false,
        };
        member < 63 && member != *index && (slot != 0 || writes & (1 << member) != 0)
    })
}

// A by-value receiver may itself contain a view into an inline array.
// The array's own dependencies describe its contents, not this borrow.
pub(super) fn receiver_borrows(
    c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, id: ExprId, key: u64,
) -> bool {
    let recv = place_key(cfg, op.place);
    if root_kind(key) != SC_ROOT_LOCAL || key != root_only(key)
        || root_kind(recv) != SC_ROOT_LOCAL || recv != root_only(recv) { return false; }
    let Some(receiver) = call::receiver(c, op) else { return false };
    let Expr::Slice { base, .. } = *c.program.arena.get_expr(id).0 else { return false };
    matches!(c.types.get(c.ty_of(receiver)), Ty::Struct(_)) && matches!(c.types.get(c.ty_of(base)), Ty::Array { .. })
        && [base, receiver].into_iter().all(|e| matches!(c.expr_res.get(&e), Some(ExprRes::Local(_))))
        && st.deps.iter().any(|d| d.physical() && root_only(d.place) == recv && overlap(d.target, key))
}

// Keep the exclusive slot against other pointers. A copied string or
// plain record only needs a shared read when the entire call reads.
pub(super) fn read_pair(
    c: &Checked, cfg: &Scfg, facts: &Facts, call: ExprId, a: &AliasPlace, b: &AliasPlace,
    verified: &mut Option<bool>,
) -> bool {
    if a.mutable == b.mutable { return false; }
    let (ptr, read) = if a.mutable { (a, b) } else { (b, a) };
    let Some((p, r)) = ptr.expr.zip(read.expr) else { return false };
    let ty = c.ty_of(p);
    let value = c.ty_of(r);
    if !matches!(c.types.get(ty), Ty::Ptr { inner, .. } if matches!(c.types.get(*inner), Ty::Struct(_)))
        || !matches!(c.expr_res.get(&p), Some(ExprRes::Local(_)))
        || !matches!(c.program.arena.get_expr(p).0, Expr::Ident(_))
        || !matches!(c.program.arena.get_expr(r).0, Expr::Ident(_) | Expr::Field { .. } | Expr::Index { .. })
        || !matches!(c.types.get(value), Ty::Str | Ty::Struct(_)) { return false; }
    let key = expr_key(c, cfg, p, 0);
    if root_kind(key) != SC_ROOT_PARAM || key != root_only(key) || key & 0x00ff_ffff == 0 { return false; }
    let exact = |arg: &AliasPlace, ty| actual_args(c, call.0).nth(arg.group).is_some_and(|x|
        Some(x.expr) == arg.expr && super::super::super::args::parameter_ty(c, call.0, x.param) == Some(ty));
    exact(ptr, ty) && exact(read, value)
        && write::storage(c, value, &mut 64) & !(write::STRING | write::BYTE) == 0
        && *verified.get_or_insert_with(|| read::expr(c, facts, call, 0, &mut 384, true))
}

// Recover a saved element address only for a stable incoming array or slice.
// In particular, a function returning a pointer need not return its input.
pub(super) fn saved_slot(c: &Checked, cfg: &Scfg, st: &State, mut id: ExprId, key: u64) -> Option<ExprId> {
    let arena = &c.program.arena;
    if st.saturated || root_kind(key) != SC_ROOT_PARAM || key != root_only(key) { return None; }
    for _ in 0..8 {
        if matches!(arena.get_expr(id).0, Expr::Ident(_)) {
            let local = expr_key(c, cfg, id, 0);
            if root_kind(local) != SC_ROOT_LOCAL || st.is_addressed(local) || !write::local_copy(cfg, local) {
                return None;
            }
            let mut binding = None;
            for o in &cfg.ops {
                if o.kind == SC_SWAP && (root_key(cfg, o.src) == local || root_key(cfg, o.place) == local) {
                    return None;
                }
                if root_key(cfg, o.dst) != local { continue; }
                let typed = o.kind == SC_COPY && o.subkind == 0 && o.place == SC_NO && o.flags == 0;
                if !typed && (o.kind != SC_ASSIGN || o.subkind != op_code(crate::ast::AssignOp::Set))
                    || o.origin_expr == SC_NO || binding.is_some() || cfg.places[o.dst as usize].projection_len != 0 {
                    return None;
                }
                let source = ExprId(o.origin_expr);
                if c.ty_of(source) != c.ty_of(id) { return None; }
                binding = Some(source);
            }
            id = binding?;
            continue;
        }
        if let Expr::Call { callee, args, .. } = arena.get_expr(id).0 {
            let ExprRes::Fn(fid) = c.expr_res.get(callee)? else { return None };
            let sig = c.fns.get(fid.0 as usize)?;
            let [(name, ty, false)] = sig.params.as_slice() else { return None };
            let [arg] = args.as_slice() else { return None };
            let (f, _, req, ens, body) = c.fn_bodies.get(fid.0 as usize)?;
            if f != fid || sig.recv.is_some() || sig.recv_enum.is_some() || sig.fallible || sig.has_trust
                || sig.has_arena_trust || sig.declared_effects.0 | sig.inferred_effects.0 != 0
                || sig.ret != *ty || c.ty_of(arg.value) != *ty
                || !req.is_empty() || !ens.is_empty() || body.len() != 1 { return None; }
            let (Stmt::Expr(e) | Stmt::Return(Some(e))) = arena.get_stmt(body[0]).0 else { return None };
            if !matches!(c.expr_res.get(e), Some(ExprRes::Local(n)) if n == name) { return None; }
            id = arg.value;
            continue;
        }
        break;
    }
    let Expr::AddrOf(elem) = *arena.get_expr(id).0 else { return None };
    let Expr::Index { base, .. } = *arena.get_expr(elem).0 else { return None };
    if !matches!(arena.get_expr(base).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) || expr_key(c, cfg, base, 0) != key
        || !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. } | Ty::Slice { .. })
        || write::storage(c, c.ty_of(elem), &mut 64) & !write::BYTE != 0 { return None; }
    stable_input(c, cfg, key).then_some(id)
}
