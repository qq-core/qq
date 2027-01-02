use super::*;
use super::super::args::actual_args;
pub(super) mod table;
mod expr_borrows;
use expr_borrows::push_expr_borrows;
mod key;
pub(super) mod proof;
mod read;
mod read_fields;
mod reservation;
mod write;
mod operand;
mod text;
pub(super) use key::{expr_key, reported_view, storage_pointer};
use operand::Effects;
use write::nested_mutations;
mod slot;
use slot::{distinct_slots, indexed_slot};
use operand::AliasPlace;
pub(super) use read_fields::capture_fields;

fn ref_ty(c: &Checked, ty: crate::types::TyId) -> bool {
    matches!(c.types.get(ty), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Str | Ty::Bytes | Ty::Array { .. })
}

fn mutable_ref_ty(c: &Checked, ty: crate::types::TyId) -> bool {
    matches!(c.types.get(ty), Ty::Ptr { is_const: false, .. } | Ty::Slice { is_const: false, .. } | Ty::Bytes)
}

#[derive(Default)]
struct Checks<'a> {
    dynamic: Option<bool>, // None forbids a split, Some(false) allows only fixed array bounds.
    overlap_copy: bool,
    guarded: Option<u64>,
    writes: u64,
    returns: bool,
    read: Option<ExprId>,
    read_fields: Option<(ExprId, &'a Summary)>,
}

fn conflicts(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, vals: &[AliasPlace], checks: Checks<'_>,
) -> Option<bool> {
    let Checks { dynamic, overlap_copy, guarded, .. } = checks;
    let mut verified = None;
    vals.iter().enumerate().find_map(|(i, a)| vals.iter().skip(i + 1).any(|b| {
        // A direct implicit receiver has no expression. It still conflicts with a nested write.
        let direct_copy_pair = overlap_copy && a.group == 0 && b.group == 1 && a.expr.is_some() && b.expr.is_some();
        a.group != b.group && (a.mutable || b.mutable)
            && (a.expr.is_some() || b.expr.is_some() || a.direct || b.direct)
            && !direct_copy_pair
            && table::may_overlap(c, st, facts, a, b, &checks)
            // A guard on s[i] and s[j] says nothing about other dependency keys.
            && !(guarded == Some(a.key) && a.key == b.key && a.expr.is_some() && b.expr.is_some())
            && !(a.slot_address && b.slot_address && distinct_slots(c, cfg, st, a, b))
            && !dynamic.is_some_and(|allow| split::disjoint_exprs(c, cfg, st, a.expr, b.expr, allow))
            && !checks.read.is_some_and(|call| table::read_pair(c, cfg, facts, call, a, b, &mut verified))
    }).then_some(a.group == 0 && (a.direct || a.expr.is_some())))
}

fn call_sig(c: &Checked, callee: ExprId) -> Option<&crate::check::FnSig> {
    let fid = match c.expr_res.get(&callee)? {
        ExprRes::Fn(fid) | ExprRes::FnVal(fid) => *fid,
        ExprRes::MethodCall { func, .. } => *func,
        _ => return None,
    };
    c.fns.get(fid.0 as usize)
}

fn implicit_receiver(c: &Checked, callee: ExprId) -> bool {
    matches!(c.program.arena.get_expr(callee).0, Expr::Ident(_))
        && call_sig(c, callee).is_some_and(|f| f.recv.is_some() || f.recv_enum.is_some())
}

// A retained string can alias an operand that exposes its bytes.
fn byte_operand(c: &Checked, ty: crate::types::TyId) -> bool {
    let ty = match *c.types.get(ty) {
        Ty::Ptr { inner, .. } if write::byte_backing(c, inner) => return true,
        Ty::Ptr { inner, .. } => inner,
        _ => ty,
    };
    match *c.types.get(ty) {
        Ty::Bytes => true,
        Ty::Slice { inner, .. } | Ty::Array { inner, .. } => write::byte_backing(c, inner),
        Ty::Struct(_) => c.vec_buf_elem(ty).is_some_and(|(_, _, t)| write::byte_backing(c, t)),
        _ => false,
    }
}

fn scalar_leaf(c: &Checked, mut id: ExprId) -> bool {
    if !is_scalar_ty(c, c.ty_of(id)) { return false; }
    while let Expr::Field { base, .. } = c.program.arena.get_expr(id).0 { id = *base; }
    matches!(c.program.arena.get_expr(id).0, Expr::Ident(_) | Expr::Int(_) | Expr::Float(_) | Expr::Bool(_))
}

fn split_contract(
    c: &Checked, sum: &Summary, eid: ExprId, callee: ExprId, cs: super::super::summary::FnSummary,
) -> bool {
    if !matches!(c.expr_res.get(&callee), Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. })) { return false; }
    let Some(sig) = call_sig(c, callee) else { return false };
    sum.converged && sum.indexed_stores == sum.stores.len() && (sig.id.0 as usize) < sum.fns.len()
        && sig.params.len() < 64 && (cs.ret_b | cs.ret_a | cs.glob_p) == 0
        && super::super::summary::call_store_edges(c, sum, eid.0).is_empty()
}

// A computed scalar can accompany a split with one destination and read-only sources.
fn scalar_inputs(c: &Checked, callee: ExprId, count: usize) -> bool {
    let Some(sig) = call_sig(c, callee) else { return false };
    if sig.params.len() != count || sig.has_trust || sig.has_arena_trust
        || sig.defaults.iter().any(Option::is_some) { return false; }
    let Some((fid, _, req, ens, _)) = c.fn_bodies.get(sig.id.0 as usize) else { return false };
    if *fid != sig.id || !req.is_empty() || !ens.is_empty() { return false; }
    let (mut dst, mut src) = (false, false);
    for &(_, ty, _) in &sig.params {
        match c.types.get(ty) {
            Ty::Slice { is_const: true, .. } => src = true,
            Ty::Slice { is_const: false, .. } | Ty::Bytes if !dst => dst = true,
            _ if is_scalar_ty(c, ty) => {}
            _ => return false,
        }
    }
    dst && src
}

fn dynamic_split_ok(c: &Checked, cfg: &Scfg, facts: &Facts, eid: ExprId, implicit_self: bool) -> bool {
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(eid).0 else { return false };
    let mut budget = 64;
    let mut computed = false;
    for a in actual_args(c, eid.0) {
        match c.program.arena.get_expr(a.expr).0 {
            Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_)
            | Expr::None | Expr::Ident(_) => continue,
            Expr::Field { .. } if scalar_leaf(c, a.expr) => continue,
            Expr::Slice { .. } | Expr::Cast { .. } => if !cfg.cutover { continue; },
            _ => {
                if !cfg.cutover || !is_scalar_ty(c, c.ty_of(a.expr)) { return false; }
                if !computed && !scalar_inputs(c, *callee, args.len()) { return false; }
                computed = true;
            }
        }
        if !read::scalar_operand(c, facts, a.expr, &mut budget) { return false; }
    }
    if matches!(c.expr_res.get(callee), Some(ExprRes::MethodCall { .. })) {
        let Some(sig) = call_sig(c, *callee) else { return false };
        if implicit_self { return false; }
        let Expr::Field { base, .. } = c.program.arena.get_expr(*callee).0 else { return false };
        if !matches!(c.expr_res.get(base), Some(ExprRes::Local(_))) { return false; }
        let ty = c.ty_of(*base);
        if ty == c.types.error || facts.owns(ty) || is_view_ty(c, ty)
            || matches!(c.types.get(ty), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes | Ty::Str)
            || sig.has_trust || sig.has_arena_trust
            || sig.effective_effects().0 & crate::types::Effects::MEM.0 != 0 { return false; }
    }
    true
}

pub(super) fn literal_alias(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, eid: ExprId) -> bool {
    let e = c.program.arena.get_expr(eid).0;
    let (vals, field_types): (Vec<ExprId>, Vec<crate::types::TyId>) = match e {
        Expr::ArrayLit(items) => {
            let elem = match c.types.get(c.ty_of(eid)) {
                Ty::Array { inner, .. } | Ty::Slice { inner, .. } => *inner,
                _ => c.types.error,
            };
            (items.clone(), vec![elem; items.len()])
        }
        Expr::StructLit { fields, .. } => {
            let vals = fields.iter().map(|f| f.value).collect();
            let types = fields.iter().enumerate().map(|(i, f)| {
                let Ty::Struct(sid) = c.types.get(c.ty_of(eid)) else { return c.types.error };
                let Some(info) = c.types.structs.get(sid.0 as usize) else { return c.types.error };
                let index = f.name.as_deref().and_then(|name| info.field_index(name)).unwrap_or(i);
                info.fields.get(index).map_or(c.types.error, |field| field.ty)
            }).collect();
            (vals, types)
        }
        _ => return false,
    };
    if vals.len() < 2 { return false; }
    let mut places = Vec::new();
    let mut nested = Effects::operands();
    for (group, value) in vals.into_iter().enumerate() {
        let ty = c.ty_of(value);
        nested_mutations(c, cfg, st, sum, value, &mut nested, 0);
        if nested.merge(&mut places, group) { return true; }
        if matches!(c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. }) { continue; }
        let field_ty = field_types.get(group).copied().unwrap_or(c.types.error);
        if field_ty != c.types.error && !facts.escape(field_ty) && !facts.owns(field_ty) { continue; }
        let mutable = mutable_ref_ty(c, if field_ty != c.types.error { field_ty } else { ty });
        push_expr_borrows(c, cfg, st, group, value, mutable, &mut places, 0);
    }
    conflicts(c, cfg, st, facts, &places, Checks::default()).is_some()
}

pub(super) fn lhs_alias(c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, dst: u32, rhs: ExprId) -> bool {
    let Some(p) = cfg.places.get(dst as usize) else { return false };
    if p.projection_len == 0 { return false; }
    let key = place_key(cfg, dst);
    let root = root_key(cfg, dst);
    let mut lhs = Vec::new();
    if root_kind(root) != SC_ROOT_TEMP { lhs.push(key); }
    let start = lhs.len();
    lhs.extend(st.deps.iter().filter(|d| (d.place == key || d.place == root) && d.physical()).map(|d| d.target));
    reach::extend(&st.deps, &mut lhs, start, reach::Edges::Exact);
    if lhs.len() == 1 && write::direct_reallocation(c, cfg, p, rhs) { return false; }
    let mut muts = Effects::default();
    nested_mutations(c, cfg, st, sum, rhs, &mut muts, 0);
    if proof::reserved_store(c, cfg, p, key, &muts.writes) { return true; }
    let hit = |a: &u64| muts.writes.iter().any(|b| overlap(*a, *b));
    lhs.iter().any(hit) && (hit(&key) || !write::inline_slot(c, cfg, st, p, root, key))
        && !(lhs.len() == 1 && muts.writes == [root] && reservation::scalar_store(c, cfg, st, p, root, rhs))
}

// A scalar view cannot supply a whole writable record. It can still be
// read through the record, so the shared dependency stays in the list.
fn scalar_backing(c: &Checked, cfg: &Scfg, key: u64) -> bool {
    if root_kind(key) != SC_ROOT_PARAM || key != root_only(key) { return false; }
    let i = (key & 0x00ff_ffff) as usize;
    let Some(f) = cfg.function(c) else { return false };
    if i == 0 || i > f.params.len() { return false; }
    match c.types.get(f.params[i - 1].1) {
        Ty::Str | Ty::Bytes => true,
        Ty::Slice { inner, .. } | Ty::Ptr { inner, .. } => is_scalar_ty(c, *inner),
        _ => false,
    }
}

// Only a live descriptor edge may reach an immutable input through this address.
fn retained_input(c: &Checked, cfg: &Scfg, st: &State, owner: u64, key: u64) -> bool {
    if st.saturated || root_kind(key) != SC_ROOT_PARAM || key != root_only(key) || st.is_addressed(key) {
        return false;
    }
    let Some(f) = cfg.function(c) else { return false };
    if f.has_trust || f.has_arena_trust || f.effective_effects().0 & crate::types::Effects::MEM.0 != 0 {
        return false;
    }
    let mut found = false;
    for &d in st.deps.iter().filter(|d| d.physical()) {
        if root_only(d.place) == key { return false; }
        if root_only(d.target) != key { continue; }
        if d.kind != 0 || d.generation != 0 || d.conditional || d.carried || !input_string(c, cfg, d) {
            return false;
        }
        found |= d.place == owner;
    }
    found
}

pub(super) fn check_alias(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary,
    (op, cs): (ScfgOp, super::super::summary::FnSummary), recv: &mut bool,
) -> bool {
    if op.origin_expr == SC_NO { return false; }
    let eid = ExprId(op.origin_expr);
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(eid).0 else { return false };
    let resolved = super::super::summary::resolved_call(c, op.origin_expr);
    if matches!(resolved, Some(ExprRes::Builtin(Builtin::Assert | Builtin::Trap | Builtin::ComptimeError
        | Builtin::Load | Builtin::VolatileLoad | Builtin::Cast(_)
        | Builtin::Rt(crate::mir::RuntimeFn::Exit)))) { return false; }
    let implicit_self = op.place == SC_NO && implicit_receiver(c, *callee);
    let total = op.target as usize + usize::from(op.place != SC_NO || implicit_self) + usize::from(cs.glob_mut != 0);
    if total < 2 { return false; }
    let contract = split_contract(c, sum, eid, *callee, cs);
    let dynamic = contract.then(|| dynamic_split_ok(c, cfg, facts, eid, implicit_self))
        .filter(|allowed| *allowed || matches!(resolved, Some(ExprRes::Fn(_))));
    let mut nested = Effects::operands();
    let bytes = !st.deps.is_empty() && args.iter().any(|a| byte_operand(c, c.ty_of(a.value)));
    let mut vals = Vec::with_capacity(total * 3);
    let retained_call = sum.converged && !cs.glob_all && (cs.close_p | cs.close_borrow | cs.reset_p | cs.invoke_p) == 0
        && matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. }))
        && call_sig(c, *callee).is_some_and(|f| !f.has_trust && !f.has_arena_trust
            && f.effective_effects().0 & crate::types::Effects::MEM.0 == 0);
    let mut group = 0;
    let mutable = (cs.mut_p | cs.scalar_mut | cs.close_p) & 1 != 0;
    if implicit_self || op.place != SC_NO {
        let key = if implicit_self { (SC_ROOT_PARAM as u64) << 56 } else { place_key(cfg, op.place) };
        let recv = call::receiver(c, op);
        let receiver = AliasPlace { key, group, mutable, expr: recv, slot_address: false, direct: true };
        if key != u64::MAX && root_kind(key) != SC_ROOT_TEMP { vals.push(receiver); }
        // An unqualified method can have a receiver place but no receiver expression.
        let sid = recv.and_then(|r| c.types.struct_id_of(c.ty_of(r))).map(|(sid, _)| sid)
            .or_else(|| call_sig(c, *callee).and_then(|sig| sig.recv));
        if let Some(sid) = sid {
            let mut store = None;
            for d in &st.deps {
                if !d.physical() { continue; }
                let access = write::field_storage(c, cfg, st, sid, key, *d, bytes);
                if access == 0 { continue; }
                let mutable = mutable && access & write::EXTERNAL != 0
                    && !*store.get_or_insert_with(|| !st.saturated && write::record_store(c, facts, eid, None));
                vals.push(AliasPlace { key: d.target, mutable, direct: recv.is_none(), ..receiver });
            }
        }
        if recv.is_some_and(|r| matches!(c.types.get(c.ty_of(r)),
            Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Str | Ty::Bytes)
            && !reach::retained_table(c, cfg, st, op, r, key, true)) {
            for d in st.deps.iter().filter(|d| d.place == key && d.physical() && d.kind == 1) {
                vals.push(AliasPlace { key: d.target, direct: false, ..receiver });
            }
        }
        if let Some(recv) = recv {
            nested_mutations(c, cfg, st, sum, recv, &mut nested, 0);
            if nested.merge(&mut vals, group) { return true; }
        }
        group += 1;
    }
    for (i, arg) in actual_args(c, op.origin_expr).enumerate().take(op.target as usize) {
        let pid = cfg.values.get(op.aux as usize + i).copied().unwrap_or(SC_NO);
        let pi = arg.param.unwrap_or(i);
        let slot = sum.slot_facts(cs, pi + 1);
        let ty = c.ty_of(arg.expr);
        nested_mutations(c, cfg, st, sum, arg.expr, &mut nested, 0);
        if nested.merge(&mut vals, group) { *recv = overlap(nested.hit, place_key(cfg, op.place)); return true; }
        if i == 1 && total == 2 && contract && is_scalar_ty(c, ty)
            && reservation::stable_slot(c, cfg, st, sum, eid, &vals) { return false; }
        if matches!(c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. }) { group += 1; continue; }
        let expected_ty = super::super::args::parameter_ty(c, op.origin_expr, Some(pi));
        let param_ty = expected_ty.unwrap_or(ty);
        if expected_ty.is_some() && param_ty != c.types.error && !facts.escape(param_ty) && !facts.owns(param_ty) {
            group += 1;
            continue;
        }
        let read_only = matches!(c.types.get(param_ty),
            Ty::Str | Ty::Ptr { is_const: true, .. } | Ty::Slice { is_const: true, .. });
        let mutable = !read_only && !arena_ty(c, ty) && (slot.mut_p || slot.scalar_mut || slot.close_p
            || (facts.owns(ty) && facts.owns(param_ty)) || mutable_ref_ty(c, param_ty));
        let expr = c.program.arena.get_expr(arg.expr).0;
        if contract && !st.saturated && !mutable && op.place == SC_NO && matches!(expr, Expr::Index { .. })
            && table::indexed_scalar_row(c, facts, sum, op, arg) {
            group += 1;
            continue;
        }
        let mut direct = expr_key(c, cfg, arg.expr, 0);
        if direct == u64::MAX && matches!(expr, Expr::AddrOf(_)) {
            direct = table::deep_slot(c, cfg, st, arg.expr, pid);
        }
        let ptr_field = direct != u64::MAX && matches!(expr, Expr::Field { .. })
            && matches!(c.types.get(ty), Ty::Ptr { .. });
        let non_owning_str_field = matches!(c.types.get(ty), Ty::Str) && match expr {
            Expr::Field { base, .. } => !facts.owns(c.ty_of(*base)),
            Expr::Index { base, .. } => matches!(c.types.get(c.ty_of(*base)), Ty::Slice { .. }),
            _ => false,
        };
        let direct = if ptr_field { u64::MAX } else { direct };
        if mutable && direct != u64::MAX && matches!(expr, Expr::Slice { .. })
            && let Some(cell) = proof::indexed_receiver(c, op)
        {
            let owner = expr_key(c, cfg, cell, 0);
            if owner != u64::MAX && root_only(owner) == root_only(direct)
                && (overlap(owner, direct) || !contract || facts.escape(c.ty_of(cell))) { return true; }
        }
        let temp = place_key(cfg, pid);
        let key = if direct != u64::MAX { direct } else { temp };
        let address = matches!(expr, Expr::AddrOf(_));
        if !ptr_field && !non_owning_str_field && key != u64::MAX
            && (direct != u64::MAX || root_kind(key) != SC_ROOT_TEMP) {
            vals.push(AliasPlace { key, group, mutable, expr: Some(arg.expr),
                direct: direct != u64::MAX, slot_address: address });
        }
        let scalar_slot_write = slot.scalar_mut && !slot.mut_p && !slot.close_p;
        let dep_mut = mutable && !scalar_slot_write;
        let strings = dep_mut && !slot.close_p && reach::string_array(c, direct, arg.expr);
        table::reads(c, cfg, st, arg.expr, group, &mut vals);
        if dep_mut && op.place != SC_NO && matches!(expr, Expr::Slice { .. })
            && table::receiver_borrows(c, cfg, st, op, arg.expr, direct) { return true; }
        if (ref_ty(c, ty) || is_view_ty(c, ty)) && key != u64::MAX
            && (mutable || !proof::scalar_copy(c, cfg, st, facts, sum, op, arg)) {
            let bytes_only = if contract && read_only && !mutable && !cs.ret_all && !cs.glob_all
                && cs.glob_mut == 0 && matches!(c.types.get(param_ty), Ty::Str | Ty::Slice { .. }) {
                proof::scalar_bytes(c, cfg, st, sum, op, pi, arg.expr)
            } else { None };
            let indexed = table::indexed_strings(c, cfg, st, arg.expr, temp, direct);
            let owner = c.types.struct_id_of(ty).filter(|(_, ptr)| *ptr);
            let record = owner.is_some();
            let mut store = None;
            for d in st.deps.iter().filter(|d| d.physical()) {
                // A slice expression can also resolve directly to its backing array.
                let plain = bytes_only.is_some() && proof::plain_slice(d);
                if plain && bytes_only == Some(d.place) && d.place == direct { continue; }
                let hit = reach::matches(d.place, temp);
                let field = owner.map_or(0, |(sid, _)|
                    write::field_storage(c, cfg, st, sid, if hit { temp } else { direct }, *d, bytes));
                if !hit && field == 0 && !reach::matches(d.place, direct) { continue; }
                let dep_mut = dep_mut && (slot.close_p || !retained_param(c, cfg, temp, direct, arg.expr.0, *d))
                    && !(strings && d.place == direct) && !(d.kind == 0 && record);
                let pointer = matches!(c.types.get(ty), Ty::Ptr { .. });
                let saved = pointer && matches!(expr, Expr::Ident(_) | Expr::Call { .. })
                    && (d.place == temp || d.place == direct);
                let slot_address = write::direct_slot_dep(c, arg.expr, d)
                    || d.kind == 1 && (scalar_slot_write || saved);
                // The borrow temporary describes the same slot. Its backing edges do not.
                let same_slot = d.place == temp && root_kind(temp) == SC_ROOT_TEMP && d.target == direct
                    && ((address && d.kind == 1 && d.address) || (non_owning_str_field && d.kind == 0 && !d.address));
                // Only the evaluated pointer selects the scalar destination. A returned
                // pointer can lose its address flag, so keep its possible targets too.
                let selected = mutable && scalar_slot_write && pointer
                    && d.place == temp && root_kind(temp) == SC_ROOT_TEMP;
                let through = mutable && field & write::EXTERNAL != 0
                    && !*store.get_or_insert_with(|| !st.saturated && write::record_store(c, facts, eid, Some(pi)));
                let write = dep_mut || selected || through;
                let dep_mut = dep_mut && !(retained_call && record && same_slot && d.address
                    && !cs.has_defer && !cs.has_cleanup_or_dispatch && !d.conditional && !d.carried
                    && d.generation == 0 && d.storage.is_none()
                    && table::retained_text_backing(c, st, facts, arg.expr, direct, temp));
                vals.push(AliasPlace { key: d.target, group, mutable: write, expr: Some(arg.expr),
                    slot_address, direct: same_slot || indexed });
                if plain && bytes_only == Some(d.target) { continue; }
                let table = dep_mut && !slot.close_p && reach::string_address(c, cfg, st, arg.expr, *d);
                let record_address = retained_call && record && d.kind == 1 && d.address
                    && !d.conditional && !d.carried && d.generation == 0 && d.storage.is_none();
                for key in reach::targets(&st.deps, d.target, reach::Edges::Fields) {
                    let retained = table
                        && st.deps.iter().any(|s| s.place == d.target && s.target == key && s.physical());
                    let indirect = selected && !d.address && !(record && scalar_backing(c, cfg, key));
                    let retained = retained || record_address && dep_mut && retained_input(c, cfg, st, d.target, key);
                    let mutable = indirect || dep_mut && !retained && !(strings && d.target == direct);
                    vals.push(AliasPlace { key, group, mutable, expr: Some(arg.expr),
                        slot_address: false, direct: false });
                }
            }
        }
        if matches!(expr, Expr::ArrayLit(_) | Expr::StructLit { .. } | Expr::Call { .. })
            && (cs.glob_mut != 0 || !proof::literal_choice(c, facts, sum, op, arg.expr)) {
            push_expr_borrows(c, cfg, st, group, arg.expr, mutable, &mut vals, 0);
        }
        group += 1;
    }
    for gi in 0..63 {
        if cs.glob_mut & (1 << gi) != 0 {
            vals.push(AliasPlace::write((SC_ROOT_GLOBAL as u64) << 56 | gi, group));
        }
    }
    let overlap_copy = matches!(resolved, Some(ExprRes::Builtin(Builtin::MemCopy))) && args.len() == 3;
    let guarded = if vals.len() > 1 && contract && cs.glob_mut == 0 && op.place == SC_NO && !implicit_self {
        split::guarded_pair(c, cfg, st, facts, *callee, args)
    } else { None };
    let returns = cs.ret_a | cs.ret_b != 0 || cs.ret_all;
    let writes = if contract && args.len() == 2 && total == 2 && cs.mut_p == 2 && !returns && !cs.glob_all
        && (cs.scalar_mut | cs.close_p | cs.reset_p | cs.invoke_p | cs.close_borrow) == 0 {
        cs.mut_p0_fmask
    } else { 0 };
    let read = (contract && op.place == SC_NO && !implicit_self && !cs.glob_all && !returns
        && (cs.mut_p | cs.scalar_mut | cs.close_p | cs.reset_p | cs.invoke_p | cs.glob_mut | cs.must_close
            | cs.close_borrow) == 0 && matches!(resolved, Some(ExprRes::Fn(_)))).then_some(eid);
    let read_fields = (contract && !st.saturated && !returns && !cs.glob_all && !cs.is_arena
        && (cs.close_p | cs.reset_p | cs.invoke_p | cs.glob_mut | cs.must_close | cs.close_borrow) == 0
        && !implicit_self && op.place == SC_NO && matches!(resolved, Some(ExprRes::Fn(_))))
        .then_some((eid, sum));
    let checks = Checks { dynamic, overlap_copy, guarded, writes, returns, read, read_fields };
    // Only name the receiver when the reported pair involves it.
    *recv = match conflicts(c, cfg, st, facts, &vals, checks) { Some(hit) => hit, None => return false };
    if total == 2 && (read_fields.is_some() && reservation::completed_scalar(c, cfg, st, facts, eid)
        || contract && reservation::receiver::completed(c, cfg, st, facts, op, cs)
        || contract && !st.saturated && table::inline_projection(c, facts, eid, cs, &vals))
        || op.place != SC_NO && nested.writes.is_empty() && text::disjoint(c, cfg, st, facts, sum, eid, &vals)
    { return false; }
    !(total == 2 && args.len() == 2 && cs.mut_p == 2 && !returns && !cs.glob_all
        && vals.iter().all(|v| v.expr.is_some()) && proof::byte_windows(c, cfg, st, op))
}

pub(super) fn index_alias(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, base: u32, base_eid: ExprId, index: ExprId,
) -> bool {
    let mut muts = Effects::default();
    nested_mutations(c, cfg, st, sum, index, &mut muts, 0);
    if muts.writes.is_empty() { return false; }
    let bk = place_key(cfg, base); let brk = root_key(cfg, base); let bpk = expr_key(c, cfg, base_eid, 0);
    if proof::reserved_sibling(c, bpk, base_eid, &muts.writes) { return true; }
    let mut keys = Vec::new();
    if bk != u64::MAX && root_kind(brk) != SC_ROOT_TEMP { keys.push(bk); }
    if bpk != u64::MAX { keys.push(bpk); }
    let start = keys.len();
    keys.extend(st.deps.iter().filter(|d| d.physical()
        && (d.place == bk || d.place == brk || (bpk != u64::MAX && d.place == bpk))).map(|d| d.target));
    reach::extend(&st.deps, &mut keys, start, reach::Edges::Exact);
    keys.iter().any(|a| muts.writes.iter().any(|b| overlap(*a, *b)))
}

#[cfg(test)]
mod tests;
