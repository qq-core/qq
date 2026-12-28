//! Explicit closes of captures and selected owners, including aliases and helper calls.
use super::*;

pub(crate) const DIAG_CAPTURE_CLOSE: u8 = 38;
pub(crate) const DIAG_OWNED_CLOSE: u8 = 39;
pub(crate) const DIAG_CAPTURE_ELEMENT: u8 = 40;
pub(crate) const DIAG_CAPTURE_MOVE: u8 = 41;
pub(super) const DIAG_AMBIGUOUS_CLOSE: u8 = 55;

fn binding(c: &Checked, cfg: &Scfg, mut id: ExprId) -> Option<u64> {
    let param = (SC_ROOT_PARAM as u64) << 56;
    loop {
        match c.expr_res.get(&id) {
            Some(ExprRes::Capture(i, _)) => return Some(param | (SC_CAPTURE_BASE + *i as u64)),
            Some(ExprRes::SelfField(sid, _)) if cfg.function(c).is_some_and(|f|
                c.types.owned_invoke(*sid) == Some(f.id)) => return Some(param),
            _ => {}
        }
        id = match c.program.arena.get_expr(id).0 {
            Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Deref(base)
            | Expr::AddrOf(base) | Expr::Cast { inner: base, .. } => *base,
            _ => return None,
        };
    }
}

fn name<'a>(c: &'a Checked, cfg: &Scfg, root: u64) -> Option<&'a str> {
    let index = root & 0x00ff_ffff;
    if index == 0 { return Some("self"); }
    let i = index.checked_sub(SC_CAPTURE_BASE)? as usize;
    cfg.expr_places.keys().find_map(|&expr| {
        let id = ExprId(expr);
        if matches!(c.expr_res.get(&id), Some(ExprRes::Capture(j, _)) if *j == i)
            && let Expr::Ident(n) = c.program.arena.get_expr(id).0 { return Some(n.as_str()); }
        None
    })
}

pub(super) fn message(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<String> {
    let slot = d.place & 0x00ff_ffff;
    let n = if d.kind == DIAG_CAPTURE_ELEMENT && root_kind(d.place) == SC_ROOT_LOCAL {
        call::close_effects::name(c, cfg, d.place).unwrap_or("vector")
    } else if d.kind == DIAG_CAPTURE_ELEMENT && (1..SC_CAPTURE_BASE).contains(&slot) {
        cfg.function(c)?.params.get(slot as usize - 1)?.0.as_str()
    } else { name(c, cfg, d.place)? };
    Some(if d.kind == DIAG_CAPTURE_MOVE {
        crate::check::owned_safety::captured_move_msg(n)
    } else if d.kind == DIAG_CAPTURE_ELEMENT {
        format!("cannot manually close element borrowed from '{n}'")
    } else {
        format!("cannot close captured variable '{n}' inside closure")
    })
}

fn target(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId, receiver_only: bool) -> Option<(u8, u64)> {
    let receiver = (SC_ROOT_PARAM as u64) << 56;
    if let Some(key) = binding(c, cfg, id) {
        return Some((if key == receiver { DIAG_OWNED_CLOSE } else { DIAG_CAPTURE_CLOSE }, key));
    }
    // Closing a local record need not close the owners its fields borrow.
    let key = place_key(cfg, pid);
    let place = if matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. } | Ty::Iface(_)) { key }
    else if let Expr::Deref(base) | Expr::Field { base, .. } = c.program.arena.get_expr(id).0
        && matches!(c.types.get(c.ty_of(*base)), Ty::Ptr { .. }) { root_only(key) }
    else { return None };
    for d in &st.deps {
        if d.place != place || !d.closes_target() || root_kind(d.target) != SC_ROOT_PARAM { continue; }
        let key = root_only(d.target);
        let kind = if key == receiver {
            let Some(f) = cfg.function(c) else { continue };
            if f.recv.and_then(|s| c.types.owned_invoke(s)) != Some(f.id) { continue; }
            DIAG_OWNED_CLOSE
        } else {
            if receiver_only || name(c, cfg, key).is_none() { continue; }
            DIAG_CAPTURE_CLOSE
        };
        let element = st.trust == 0 && key != d.target && (receiver_only || root_kind(place) != SC_ROOT_TEMP);
        return Some((if element { DIAG_CAPTURE_ELEMENT } else { kind }, key));
    }
    None
}

fn indexed_ambiguous(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId) -> bool {
    let Expr::Index { base, idx, .. } = *c.program.arena.get_expr(id).0 else { return false };
    if matches!(c.program.arena.get_expr(idx).0, Expr::Int(_)) { return false; }
    if !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. }) { return false; }
    let Some(place) = cfg.places.get(pid as usize) else { return false };
    if place.root_kind != SC_ROOT_LOCAL || place.projection_len != 1 { return false; }
    let projection = cfg.projections[place.projection_start as usize];
    if projection.kind != SC_PROJ_INDEX || projection.origin_expr != id.0 { return false; }
    let table = root_key(cfg, pid);
    // Indexed stores also record coarse dependencies on the whole table. Only
    // the element dependencies of an unmodified literal prove slot identity.
    let mut literal = false;
    for op in &cfg.ops {
        if (op.kind == SC_BORROW || op.kind == SC_SWAP) && root_key(cfg, op.place) == table
            || (op.kind == SC_MOVE || op.kind == SC_SWAP) && root_key(cfg, op.src) == table { return false; }
        if root_key(cfg, op.dst) != table { continue; }
        let source = c.program.arena.exprs.get(op.origin_expr as usize);
        if literal || op.kind != SC_ASSIGN || op.subkind != 1 || cfg.places[op.dst as usize].projection_len != 0
            || !matches!(source, Some((Expr::ArrayLit(_), _))) { return false; }
        literal = true;
    }
    if !literal { return false; }
    let mut first = None;
    for dep in &st.deps {
        let tag = field_tag(dep.place);
        if root_only(dep.place) != table || tag == 0 || (dep.place | dep.target) & (1 << 52) != 0
            || parent_tag(tag) != 0 || !dep.closes_target() || dep.storage.is_some()
            || first == Some(dep.target) { continue; }
        let cleanup = cfg.ops.iter().any(|op| op.kind == SC_DROP && op.subkind == 0 && op.flags == 0
            && root_key(cfg, op.place) == root_only(dep.target));
        if cleanup {
            if first.is_some() { return true; }
            first = Some(dep.target);
        }
    }
    false
}

// A single cleanup must identify which automatic drop to cancel. The terminal keys
// distinguish sibling fields even when both belong to the same enclosing owner.
fn ambiguous(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId) -> bool {
    if st.deps.len() < 2 { return false; }
    let ptr = matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. });
    let expr = c.program.arena.get_expr(id).0;
    if matches!(expr, Expr::AddrOf(_)) { return false; }
    if matches!(expr, Expr::Index { .. }) { return ptr && indexed_ambiguous(c, cfg, st, pid, id); }
    if !ptr && !matches!(expr, Expr::Deref(_)) {
        return false;
    }
    let Some((keys, first, _)) = assign::selection(c, cfg, &st.deps, pid, true, ptr) else { return false };
    ambiguous_targets(cfg, st, &keys, first)
}

pub(super) fn ambiguous_targets(cfg: &Scfg, st: &State, keys: &[u64], first: usize) -> bool {
    let targets = &keys[first..];
    if targets.len() < 2 { return false; }
    // An indexed copy carries the table's per-slot loans at the root as well.
    // Those mirrors alone do not establish a choice of cleanup targets.
    if first == 1 && st.deps.iter().any(|d| field_tag(d.place) > field_tag(keys[0])
        && overlap(d.place, keys[0]) && targets.contains(&d.target)) { return false; }
    let mut seen = None;
    for op in &cfg.ops {
        if op.kind != SC_DROP || op.subkind != 0 || op.flags != 0 { continue; }
        let root = root_key(cfg, op.place);
        for &target in targets {
            if root_only(target) != root { continue; }
            if seen.is_some_and(|prev| prev != target) { return true; }
            seen = Some(target);
        }
    }
    false
}

#[allow(clippy::too_many_arguments)]
pub(super) fn check(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: Option<ExprId>, span: ScfgSpan,
                    emit_it: bool, out: &mut Vec<Diag>) -> bool {
    let Some(id) = id else { return false };
    if let Some((kind, key)) = target(c, cfg, st, pid, id, false) {
        if emit_it { emit(out, diag(kind, cfg, key, span, ScfgSpan::default(), ScfgSpan::default())); }
        return true;
    }
    if let Some(owner) = call::element_address::close_owner(c, cfg, st, pid, id) {
        if emit_it { emit(out, diag(DIAG_CAPTURE_ELEMENT, cfg, owner, span, ScfgSpan::default(), ScfgSpan::default())); }
        return true;
    }
    let regions = call::element_address::multiple_close_owners(c, cfg, st, pid, id);
    if (emit_it || regions) && ambiguous(c, cfg, st, pid, id) {
        if emit_it { emit(out, diag(DIAG_AMBIGUOUS_CLOSE, cfg, place_key(cfg, pid), span, ScfgSpan::default(), ScfgSpan::default())); }
        return regions;
    }
    false
}

// An owned closure cannot lend a capture for a callback to close. Check the
// callback's formal too, since a mutable address can be passed as const.
fn local_callback(c: &Checked, f: &crate::check::FnSig, call: ExprId) -> Option<ExprId> {
    let sid = f.recv?;
    if c.types.owned_invoke(sid) != Some(f.id) || c.types.structs[sid.0 as usize].erased_signature.is_some() { return None; }
    let Expr::Call { callee, .. } = c.program.arena.get_expr(call).0 else { return None };
    let ExprRes::Local(_) = c.expr_res.get(callee)? else { return None };
    matches!(c.types.get(c.ty_of(*callee)), Ty::FnPtr { .. } | Ty::Closure { .. }).then_some(*callee)
}

fn owner_arg(c: &Checked, facts: &Facts, f: &crate::check::FnSig, call: ExprId, arg: super::super::args::ActualArg, mutable: bool) -> bool {
    let Some(ty) = super::super::args::parameter_ty(c, call.0, arg.param) else { return false };
    let Ty::Ptr { is_const, inner } = c.types.get(ty) else { return false };
    if (mutable && *is_const) || !facts.owns(*inner) { return false; }
    match c.program.arena.get_expr(arg.expr).0 {
        Expr::AddrOf(field) => c.ty_of(*field) == *inner
            && matches!(c.expr_res.get(field), Some(ExprRes::SelfField(sid, _)) if Some(*sid) == f.recv),
        Expr::Ident(_) => c.ty_of(arg.expr) == ty && matches!(c.expr_res.get(&arg.expr), Some(ExprRes::Local(_))),
        _ => false,
    }
}

pub(super) fn callback(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, op: ScfgOp, out: &mut Vec<Diag>) {
    let Some(f) = cfg.function(c) else { return };
    let call = ExprId(op.origin_expr);
    if f.recv.is_none() || op.origin_expr == SC_NO || local_callback(c, f, call).is_none() { return; }
    for (i, arg) in super::super::args::actual_args(c, call.0).take(op.target as usize).enumerate() {
        if !owner_arg(c, facts, f, call, arg, true) { continue; }
        let Some(&pid) = cfg.values.get(op.aux as usize + i) else { break };
        if let Some((kind, key)) = target(c, cfg, st, pid, arg.expr, true)
            && key == (SC_ROOT_PARAM as u64) << 56 {
            emit(out, diag(kind, cfg, key, op.span, ScfgSpan::default(), ScfgSpan::default()));
        } else if ambiguous(c, cfg, st, pid, arg.expr) {
            emit(out, diag(DIAG_AMBIGUOUS_CLOSE, cfg, place_key(cfg, pid), op.span, ScfgSpan::default(), ScfgSpan::default()));
        }
    }
}

// An open callback contributes a possible receiver escape. Only refine that
// report for a single invocation with no other way to publish the receiver.
pub(super) fn nonpublishing_callback(c: &Checked, facts: &Facts, sum: &Summary, op: ScfgOp) -> bool {
    use super::super::{args::actual_args, summary::direct_call_id};
    use super::super::summary_ast::adjacent_initializer;
    use crate::ast::Stmt;
    let Some(fid) = direct_call_id(c, op.origin_expr).map(|id| id as usize) else { return false };
    let f = &c.fns[fid];
    if !sum.converged || f.recv.is_none() || f.has_trust || f.has_arena_trust || f.fallible || !is_scalar_ty(c, f.ret) { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid) else { return false };
    let Some((stmt, prefix)) = body.split_last() else { return false };
    if *id != f.id || !reqs.is_empty() || !ens.is_empty() || prefix.len() > 1 { return false; }
    let (Stmt::Expr(call) | Stmt::Return(Some(call))) = c.program.arena.get_stmt(*stmt).0 else { return false };
    let Some(callee) = local_callback(c, f, *call) else { return false };
    let init = |e| prefix.first().and_then(|&stmt| adjacent_initializer(c, e, stmt));
    let alias = init(callee);
    let cb = alias.unwrap_or(callee);
    let Some(ExprRes::Local(name)) = c.expr_res.get(&cb) else { return false };
    let Some(param) = f.param_index(name) else { return false };
    if !matches!(c.types.get(c.ty_of(cb)), Ty::Closure { .. }) { return false; }
    let [edge] = sum.invoke_args[fid].as_slice() else { return false };
    if edge.source_slot != 0 || edge.callback_slot as usize != param + 1 || edge.callback_arg == 0
        || (edge.callback_path != 0 && alias.is_none()) { return false; }
    let Some(arg) = actual_args(c, op.origin_expr).find(|a| a.param == Some(param)) else { return false };
    // A function passed as Fn also has a thunk with a hidden environment.
    let Some(ExprRes::Closure { thunk: target, captures, .. }) = c.expr_res.get(&arg.expr) else { return false };
    if !captures.is_empty() { return false; }
    let i = target.0 as usize;
    let callee = &c.fns[i];
    let args = actual_args(c, call.0);
    if callee.recv.is_some() || callee.fallible || callee.has_trust || callee.has_arena_trust
        || callee.params.len() != args.len() + 1 || !is_scalar_ty(c, callee.ret) { return false; }
    let slot = edge.callback_arg as usize;
    if slot > args.len() { return false; }
    let mut found = false;
    for mut a in args {
        if a.param == Some(slot - 1) {
            if !prefix.is_empty() && alias.is_none() {
                let Some(address) = init(a.expr) else { return false };
                a.expr = address;
            }
            if found || !matches!(c.program.arena.get_expr(a.expr).0, Expr::AddrOf(_))
                || !owner_arg(c, facts, f, *call, a, false)
                || super::super::args::parameter_ty(c, call.0, a.param) != Some(callee.params[slot].1) { return false; }
            found = true;
        } else if !matches!(c.program.arena.get_expr(a.expr).0, Expr::Int(_) | Expr::Bool(_)) { return false; }
    }
    let s = sum.fns[i];
    let effect = sum.slot_facts(s, slot + 1);
    if !found || effect.glob_p || s.glob_all || s.invoke_p != 0 { return false; }
    let start = sum.stores.partition_point(|e| e.fid < target.0);
    !sum.stores[start..].iter().take_while(|e| e.fid == target.0).any(|e| e.src_slot as usize == slot + 1)
}
