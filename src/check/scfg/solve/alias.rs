use super::*;
use super::super::args::actual_args;
pub(super) mod table;
mod proof;
mod write;
use write::nested_mutations;

#[derive(Clone, Copy)]
struct AliasPlace {
    key: u64,
    group: usize,
    mutable: bool,
    expr: Option<ExprId>,
    slot_address: bool,
    direct: bool,
}

impl AliasPlace {
    fn write(key: u64, group: usize) -> Self {
        Self { key, group, mutable: true, expr: None, slot_address: false, direct: false }
    }
}

fn place_for_expr(cfg: &Scfg, eid: ExprId) -> u32 {
    if let Some(&place) = cfg.expr_places.get(&eid.0) { return place; }
    cfg.ops.iter().find_map(|op| {
        if op.origin_expr != eid.0 { return None; }
        let pid = match op.kind {
            SC_BORROW => op.place,
            SC_COPY | SC_MOVE | SC_ASSIGN => if op.place != SC_NO { op.place } else { op.src },
            _ => SC_NO,
        };
        (pid != SC_NO).then_some(pid)
    }).unwrap_or(SC_NO)
}

fn local_key(c: &Checked, cfg: &Scfg, eid: ExprId, name: &str) -> u64 {
    let root = root_key(cfg, place_for_expr(cfg, eid));
    if root != u64::MAX { return root; }
    if name == "self" { return (SC_ROOT_PARAM as u64) << 56; }
    if let Some(sig) = cfg.function(c)
        && let Some(i) = sig.params.iter().position(|p| p.0 == name) {
        return (SC_ROOT_PARAM as u64) << 56 | (i as u64 + 1);
    }
    u64::MAX
}

fn field_index(c: &Checked, cfg: &Scfg, eid: ExprId) -> Option<u64> {
    if let Some(ExprRes::FieldAccess(_, index)) = c.expr_res.get(&eid) { return Some(*index as u64); }
    let pid = place_for_expr(cfg, eid);
    let p = cfg.places.get(pid as usize)?;
    let start = p.projection_start as usize;
    let end = start.checked_add(p.projection_len as usize)?.min(cfg.projections.len());
    cfg.projections[start..end].iter().rev().find_map(|pr| {
        (pr.origin_expr == eid.0 && pr.kind == SC_PROJ_FIELD).then_some(pr.value as u64)
    })
}

// A storage pointer projects its backing. An ordinary field keeps its own index.
pub(super) fn storage_pointer(c: &Checked, eid: ExprId, base: ExprId, name: &str) -> bool {
    name == "ptr" && match c.expr_res.get(&eid) {
        Some(ExprRes::SlicePtr) => true,
        Some(ExprRes::FieldAccess(_, 0)) => c.vec_buf_elem(c.ty_of(base)).is_some(),
        _ => false,
    }
}

/// Build a canonical key from the resolved root and field path.
pub(super) fn expr_key(c: &Checked, cfg: &Scfg, eid: ExprId, _depth: u8) -> u64 {
    let mut cur = eid;
    let mut fields = [0; 16];
    let mut n = 0;
    for _ in 0..fields.len() {
        let expr = c.program.arena.get_expr(cur).0;
        match expr {
            Expr::AddrOf(inner) | Expr::Deref(inner) | Expr::Try(inner) => cur = *inner,
            Expr::Cast { inner, .. } => cur = *inner,
            Expr::Slice { base, .. } | Expr::Index { base, .. } => { n = 0; cur = *base; }
            Expr::Field { base, name } => {
                if storage_pointer(c, cur, *base, name) { n = 0; cur = *base; continue; }
                let Some(index) = field_index(c, cfg, cur) else { return u64::MAX };
                fields[n] = index; n += 1; cur = *base;
            }
            Expr::Ident(_) => {
                let root = match c.expr_res.get(&cur) {
                    Some(ExprRes::Global(g)) => (SC_ROOT_GLOBAL as u64) << 56 | g.0 as u64,
                    Some(ExprRes::Local(name)) => local_key(c, cfg, cur, name),
                    Some(ExprRes::SelfField(_, index)) => {
                        fields[n] = *index as u64;
                        n += 1;
                        (SC_ROOT_PARAM as u64) << 56
                    }
                    Some(ExprRes::WithField(name, _, index)) => {
                        fields[n] = *index as u64;
                        n += 1;
                        local_key(c, cfg, cur, name)
                    }
                    _ => return u64::MAX,
                };
                return fields[..n].iter().rev().fold(root, |key, &index| compose_field(key, index));
            }
            _ => return u64::MAX,
        }
    }
    u64::MAX
}

// Distinct slot addresses can be disjoint even when references loaded from them alias.
fn indexed_slot(c: &Checked, cfg: &Scfg, eid: ExprId) -> Option<(u64, u64)> {
    let Expr::AddrOf(mut id) = *c.program.arena.get_expr(eid).0 else { return None };
    for _ in 0..16 {
        match *c.program.arena.get_expr(id).0 {
            Expr::Field { base, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Struct(_))
                && matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) => id = base,
            Expr::Index { base, idx, .. } => {
                let Expr::Int(n) = *c.program.arena.get_expr(idx).0 else { return None };
                if !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. } | Ty::Slice { .. } | Ty::Bytes)
                    && c.vec_buf_elem(c.ty_of(base)).is_none() { return None; }
                // An index or dereference in the base can select another descriptor.
                let mut root = base;
                while let Expr::Field { base, .. } = *c.program.arena.get_expr(root).0 {
                    if !matches!(c.types.get(c.ty_of(base)), Ty::Struct(_))
                        || !matches!(c.expr_res.get(&root), Some(ExprRes::FieldAccess(..))) { return None; }
                    root = base;
                }
                if !matches!(c.expr_res.get(&root), Some(ExprRes::Local(_) | ExprRes::Global(_))) { return None; }
                let key = expr_key(c, cfg, base, 0);
                return (key & (1 << 52) == 0).then_some((key, n));
            }
            _ => return None,
        }
    }
    None
}

fn distinct_slots(c: &Checked, cfg: &Scfg, left: Option<ExprId>, right: Option<ExprId>) -> bool {
    let Some((a, b)) = left.zip(right) else { return false };
    indexed_slot(c, cfg, a).zip(indexed_slot(c, cfg, b)).is_some_and(|((a, i), (b, j))| a == b && i != j)
}

fn ref_ty(c: &Checked, ty: crate::types::TyId) -> bool {
    matches!(c.types.get(ty), Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Str | Ty::Bytes | Ty::Array { .. })
}

fn mutable_ref_ty(c: &Checked, ty: crate::types::TyId) -> bool {
    matches!(c.types.get(ty), Ty::Ptr { is_const: false, .. } | Ty::Slice { is_const: false, .. } | Ty::Bytes)
}

#[derive(Default)]
struct Checks {
    dynamic: bool,
    overlap_copy: bool,
    guarded: Option<u64>,
    writes: u64,
    returns: bool,
    read: Option<ExprId>,
}

fn conflicts(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, vals: &[AliasPlace], checks: Checks,
) -> bool {
    let Checks { dynamic, overlap_copy, guarded, .. } = checks;
    let mut verified = None;
    vals.iter().enumerate().any(|(i, a)| vals.iter().skip(i + 1).any(|b| {
        // Records follow argument order. Nested writes have no expression ID.
        let direct_copy_pair = overlap_copy && a.group == 0 && b.group == 1 && a.expr.is_some() && b.expr.is_some();
        a.group != b.group && (a.mutable || b.mutable)
            && (a.expr.is_some() || b.expr.is_some())
            && !direct_copy_pair
            && table::may_overlap(c, st, a, b, &checks)
            // A guard on s[i] and s[j] says nothing about other dependency keys.
            && !(guarded == Some(a.key) && a.key == b.key && a.expr.is_some() && b.expr.is_some())
            && !(a.slot_address && b.slot_address && distinct_slots(c, cfg, a.expr, b.expr))
            && !split::disjoint_exprs(c, cfg, st, a.expr, b.expr, dynamic)
            && !checks.read.is_some_and(|call| table::read_pair(c, cfg, facts, call, a, b, &mut verified))
    }))
}

// Copying a slice into owned storage retains access through its elements.
fn copied_elements(c: &Checked, eid: ExprId) -> Option<bool> {
    let (sid, false, elem) = c.vec_buf_elem(c.ty_of(eid))? else { return None };
    let fid = super::super::summary::direct_call_id(c, eid.0)?;
    let sig = c.fns.get(fid as usize)?;
    let [(_, arg, _)] = sig.params.as_slice() else { return None };
    if sig.recv.is_some() || sig.recv_enum.is_some() || sig.ret != c.ty_of(eid)
        || sig.module != c.types.structs[sid.0 as usize].module
        || !matches!(c.types.get(*arg), Ty::Slice { is_const: true, inner } if *inner == elem)
        || !is_view_ty(c, elem) { return None; }
    Some(super::super::super::safety_arena::has_ext_mut_ptr(&c.types, &c.program.modules, elem, &mut Vec::new()))
}

#[allow(clippy::too_many_arguments)]
fn push_expr_borrows(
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

fn dynamic_split_ok(c: &Checked, facts: &Facts, eid: ExprId, implicit_self: bool) -> bool {
    let Expr::Call { callee, .. } = c.program.arena.get_expr(eid).0 else { return false };
    if actual_args(c, eid.0).any(|a| !matches!(c.program.arena.get_expr(a.expr).0,
        Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_)
        | Expr::None | Expr::Ident(_) | Expr::Slice { .. } | Expr::Cast { .. }) && !scalar_leaf(c, a.expr)) {
        return false;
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
    for (group, value) in vals.into_iter().enumerate() {
        let ty = c.ty_of(value);
        let mut nested = Vec::new();
        nested_mutations(c, cfg, st, sum, value, &mut nested, 0);
        for key in nested { places.push(AliasPlace::write(key, group)); }
        if matches!(c.types.get(ty), Ty::Bool | Ty::Int { .. } | Ty::Float { .. }) { continue; }
        let field_ty = field_types.get(group).copied().unwrap_or(c.types.error);
        if field_ty != c.types.error && !facts.escape(field_ty) && !facts.owns(field_ty) { continue; }
        let mutable = mutable_ref_ty(c, if field_ty != c.types.error { field_ty } else { ty });
        push_expr_borrows(c, cfg, st, group, value, mutable, &mut places, 0);
    }
    conflicts(c, cfg, st, facts, &places, Checks::default())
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
    let mut muts = Vec::new();
    nested_mutations(c, cfg, st, sum, rhs, &mut muts, 0);
    let hit = |a: &u64| muts.iter().any(|b| overlap(*a, *b));
    lhs.iter().any(hit) && (hit(&key) || !write::inline_slot(c, cfg, st, p, root, key))
}

pub(super) fn check_alias(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, op: ScfgOp, cs: super::super::summary::FnSummary,
) -> bool {
    if op.origin_expr == SC_NO { return false; }
    let eid = ExprId(op.origin_expr);
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(eid).0 else { return false };
    let resolved = super::super::summary::resolved_call(c, op.origin_expr);
    if matches!(resolved, Some(ExprRes::Builtin(Builtin::Assert | Builtin::Trap | Builtin::ComptimeError
        | Builtin::Load | Builtin::Cast(_) | Builtin::Rt(crate::mir::RuntimeFn::Exit)))) { return false; }
    let implicit_self = op.place == SC_NO && implicit_receiver(c, *callee);
    let total = op.target as usize + usize::from(op.place != SC_NO || implicit_self) + usize::from(cs.glob_mut != 0);
    if total < 2 { return false; }
    let contract = split_contract(c, sum, eid, *callee, cs);
    let dynamic = contract && dynamic_split_ok(c, facts, eid, implicit_self);
    let mut vals = Vec::with_capacity(total * 3);
    let mut group = 0;
    let mutable = (cs.mut_p | cs.scalar_mut | cs.close_p) & 1 != 0;
    if implicit_self {
        let key = (SC_ROOT_PARAM as u64) << 56;
        vals.push(AliasPlace { key, group, mutable, expr: None, slot_address: false, direct: false });
        group += 1;
    } else if op.place != SC_NO {
        let key = place_key(cfg, op.place);
        let recv = match c.program.arena.get_expr(*callee).0 {
            Expr::Field { base, .. } => Some(*base),
            _ => None,
        };
        let receiver = AliasPlace { key, group, mutable, expr: recv, slot_address: false, direct: true };
        if key != u64::MAX && root_kind(key) != SC_ROOT_TEMP { vals.push(receiver); }
        if recv.is_some_and(|r| matches!(c.types.get(c.ty_of(r)),
            Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Str | Ty::Bytes)
            && !reach::retained_table(c, cfg, st, op, r, key, true)) {
            for d in st.deps.iter().filter(|d| d.place == key && d.physical() && d.kind == 1) {
                vals.push(AliasPlace { key: d.target, direct: false, ..receiver });
            }
        }
        if let Some(recv) = recv {
            let mut nested = Vec::new();
            nested_mutations(c, cfg, st, sum, recv, &mut nested, 0);
            for key in nested { vals.push(AliasPlace::write(key, group)); }
        }
        group += 1;
    }
    for (i, arg) in actual_args(c, op.origin_expr).enumerate().take(op.target as usize) {
        let pid = cfg.values.get(op.aux as usize + i).copied().unwrap_or(SC_NO);
        let pi = arg.param.unwrap_or(i);
        let slot = sum.slot_facts(cs, pi + 1);
        let ty = c.ty_of(arg.expr);
        let mut nested = Vec::new();
        nested_mutations(c, cfg, st, sum, arg.expr, &mut nested, 0);
        for key in nested { vals.push(AliasPlace::write(key, group)); }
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
        let direct = expr_key(c, cfg, arg.expr, 0);
        let expr = c.program.arena.get_expr(arg.expr).0;
        let ptr_field = direct != u64::MAX && matches!(expr, Expr::Field { .. })
            && matches!(c.types.get(ty), Ty::Ptr { .. });
        let non_owning_str_field = matches!(c.types.get(ty), Ty::Str) && match expr {
            Expr::Field { base, .. } => !facts.owns(c.ty_of(*base)),
            Expr::Index { base, .. } => matches!(c.types.get(c.ty_of(*base)), Ty::Slice { .. }),
            _ => false,
        };
        let direct = if ptr_field { u64::MAX } else { direct };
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
            let indexed = table::indexed_strings(c, cfg, st, arg.expr, temp, direct);
            let record = matches!(c.types.get(ty),
                Ty::Ptr { inner, .. } if matches!(c.types.get(*inner), Ty::Struct(_)));
            for d in st.deps.iter().filter(|d| d.physical()
                && (reach::matches(d.place, temp) || reach::matches(d.place, direct))) {
                let dep_mut = dep_mut && (slot.close_p || !retained_param(c, cfg, temp, direct, arg.expr.0, *d))
                    && !(strings && d.place == direct) && !(d.kind == 0 && record);
                let slot_address = write::direct_slot_dep(c, arg.expr, d) || (scalar_slot_write && d.kind == 1);
                // The borrow temporary describes the same slot. Its backing edges do not.
                let same_slot = d.place == temp && root_kind(temp) == SC_ROOT_TEMP && d.target == direct
                    && ((address && d.kind == 1 && d.address) || (non_owning_str_field && d.kind == 0 && !d.address));
                vals.push(AliasPlace { key: d.target, group, mutable: dep_mut, expr: Some(arg.expr),
                    slot_address, direct: same_slot || indexed });
                let table = dep_mut && !slot.close_p && reach::string_address(c, cfg, st, arg.expr, *d);
                for key in reach::targets(&st.deps, d.target, reach::Edges::Fields) {
                    let retained = table
                        && st.deps.iter().any(|s| s.place == d.target && s.target == key && s.physical());
                    let mutable = dep_mut && !retained && !(strings && d.target == direct);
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
    let guarded = if contract && cs.glob_mut == 0 && op.place == SC_NO && !implicit_self && op.block != cfg.entry {
        split::guarded_pair(c, cfg, st, *callee, args)
    } else { None };
    let returns = cs.ret_a | cs.ret_b != 0 || cs.ret_all;
    let writes = if contract && args.len() == 2 && total == 2 && cs.mut_p == 2 && !returns && !cs.glob_all
        && (cs.scalar_mut | cs.close_p | cs.reset_p | cs.invoke_p | cs.close_borrow) == 0 {
        cs.mut_p0_fmask
    } else { 0 };
    let read = (contract && op.place == SC_NO && !implicit_self && !cs.glob_all && !returns
        && (cs.mut_p | cs.scalar_mut | cs.close_p | cs.reset_p | cs.invoke_p | cs.glob_mut | cs.must_close
            | cs.close_borrow) == 0 && matches!(resolved, Some(ExprRes::Fn(_)))).then_some(eid);
    let checks = Checks { dynamic, overlap_copy, guarded, writes, returns, read };
    if !conflicts(c, cfg, st, facts, &vals, checks) { return false; }
    if contract && !st.saturated && total == 2 && table::inline_projection(c, facts, eid, cs, &vals) {
        return false;
    }
    !(total == 2 && args.len() == 2 && cs.mut_p == 2 && !returns && !cs.glob_all
        && vals.iter().all(|v| v.expr.is_some()) && proof::byte_windows(c, cfg, st, op))
}

pub(super) fn index_alias(
    c: &Checked, cfg: &Scfg, st: &State, sum: &Summary, base: u32, base_eid: ExprId, index: ExprId,
) -> bool {
    let mut muts = Vec::new();
    nested_mutations(c, cfg, st, sum, index, &mut muts, 0);
    if muts.is_empty() { return false; }
    let bk = place_key(cfg, base); let brk = root_key(cfg, base); let bpk = expr_key(c, cfg, base_eid, 0);
    let mut keys = Vec::new();
    if bk != u64::MAX && root_kind(brk) != SC_ROOT_TEMP { keys.push(bk); }
    if bpk != u64::MAX { keys.push(bpk); }
    let start = keys.len();
    keys.extend(st.deps.iter().filter(|d| d.physical()
        && (d.place == bk || d.place == brk || (bpk != u64::MAX && d.place == bpk))).map(|d| d.target));
    reach::extend(&st.deps, &mut keys, start, reach::Edges::Exact);
    keys.iter().any(|a| muts.iter().any(|b| overlap(*a, *b)))
}

#[cfg(test)]
mod tests;
