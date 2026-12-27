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
    let n = if d.kind == DIAG_CAPTURE_ELEMENT && (1..SC_CAPTURE_BASE).contains(&slot) {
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

fn target(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId) -> Option<(u8, u64)> {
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
            if name(c, cfg, key).is_none() { continue; }
            DIAG_CAPTURE_CLOSE
        };
        let element = st.trust == 0 && root_kind(place) != SC_ROOT_TEMP && key != d.target;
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
    if let Some((kind, key)) = target(c, cfg, st, pid, id) {
        if emit_it { emit(out, diag(kind, cfg, key, span, ScfgSpan::default(), ScfgSpan::default())); }
        return true;
    }
    if emit_it && ambiguous(c, cfg, st, pid, id) {
        emit(out, diag(DIAG_AMBIGUOUS_CLOSE, cfg, place_key(cfg, pid), span, ScfgSpan::default(), ScfgSpan::default()));
    }
    false
}
