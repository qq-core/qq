//! Projected replacement needs a writable owner or an exact empty slot.
use super::*;

const LIVE: u8 = 1;
const EMPTY: u8 = 2;
const MIXED: u8 = LIVE | EMPTY;

// Every field must fit in the key. An intervening pointer may change
// independently of the borrowed root and cannot prove the same storage.
fn member(c: &Checked, cfg: &Scfg, pid: u32) -> u64 {
    let p = cfg.places[pid as usize];
    for i in 0..p.projection_len {
        let pr = cfg.projections[(p.projection_start + i) as usize];
        if pr.kind == SC_PROJ_INDEX && p.projection_len == 1 && let Expr::Int(n) = c.program.arena.get_expr(ExprId(pr.value)).0 { return *n; }
        if pr.kind != SC_PROJ_FIELD { return u64::MAX; }
        if i != 0 {
            let Some((Expr::Field { base, .. }, _)) = c.program.arena.exprs.get(pr.origin_expr as usize) else { return u64::MAX };
            if !matches!(c.types.get(c.ty_of(*base)), Ty::Struct(_)) { return u64::MAX; }
        }
    }
    let key = place_key(cfg, pid);
    if saturated_path(key) { u64::MAX } else { key }
}

fn event_state(c: &Checked, cfg: &Scfg, op: ScfgOp, root: u64, field: u64) -> u8 {
    if op.kind == SC_SWAP && (root_key(cfg, op.src) == root || root_key(cfg, op.place) == root) { return LIVE; }
    let closing = op.kind == SC_CLOSE;
    let pid = if closing { op.place } else { op.dst };
    if root_key(cfg, pid) != root { return 0; }
    if op.kind == SC_UNINIT && op.flags != 0 { return EMPTY; }
    if !closing && !matches!(op.kind, SC_ASSIGN | SC_MOVE | SC_COPY | SC_BORROW) { return 0; }
    if cfg.places[pid as usize].projection_len == 0 { return LIVE; }
    let slot = member(c, cfg, pid);
    if slot == u64::MAX || field == u64::MAX { return MIXED; }
    if slot != field {
        let pr = cfg.projections[cfg.places[pid as usize].projection_start as usize];
        return if pr.kind == SC_PROJ_FIELD && overlap(slot, field) { MIXED } else { 0 };
    }
    if closing { EMPTY } else { LIVE }
}

// This proof is needed only after a possible field close or a bare declaration.
// For each incoming path, the last write, close or declaration decides the slot.
// A loop can carry this very store back to itself.
fn prior(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp) -> u8 {
    let root = root_key(cfg, op.dst);
    let field = member(c, cfg, op.dst);
    let mut state = vec![0; cfg.blocks.len()];
    state[cfg.entry as usize] = LIVE;
    for (i, &step) in cfg.ops.iter().enumerate() {
        let b = step.block as usize;
        if i + 1 == st.current_op as usize && state[b] != 0 { return state[b]; }
        let next = event_state(c, cfg, step, root, field);
        if next != 0 { state[b] = next; }
    }
    // Both arms remain in the graph, even if a constant guard bypasses one.
    let mut incoming = vec![Vec::new(); cfg.blocks.len()];
    for b in solve_run::postorder(cfg) {
        let Some(step) = cfg.ops.get(cfg.blocks[b].terminator_op as usize) else { continue };
        if step.kind != SC_EXIT || step.subkind != SC_BRANCH { continue; }
        if let Some(pred) = incoming.get_mut(step.target as usize) { pred.push(b); }
        if step.target2 != step.target && let Some(pred) = incoming.get_mut(step.target2 as usize) { pred.push(b); }
    }
    let mut result = 0;
    let mut work = std::mem::take(&mut incoming[op.block as usize]);
    while let Some(b) = work.pop() {
        result |= state[b];
        if result == MIXED { break; }
        if state[b] == 0 { work.append(&mut incoming[b]); }
    }
    result
}

pub(in crate::check::scfg::solve) fn frame_owner(c: &Checked, cfg: &Scfg, root: u64) -> bool {
    if root_kind(root) == SC_ROOT_LOCAL { return true; }
    let i = (root & 0x00ff_ffff) as usize;
    root_kind(root) == SC_ROOT_PARAM && i != 0 && cfg.function(c).and_then(|f| f.params.get(i - 1))
        .is_some_and(|p| !matches!(c.types.get(p.1), Ty::Ptr { .. } | Ty::Slice { .. }))
}

// Borrowing the pointer variable permits a rebind through an alias.
// Taking a field address or a with snapshot leaves the pointer itself stable.
pub(super) fn exposed(cfg: &Scfg, op: ScfgOp, root: u64) -> bool {
    op.kind == SC_BORROW && op.subkind != 2 && root_key(cfg, op.place) == root && cfg.places[op.place as usize].projection_len == 0
}

// A named with snapshot preserves the proof at its binding. A copy of a
// pointer can carry the same targets without carrying a writable drop slot.
fn with_slot(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, root: u64) -> bool {
    let Some(bind) = cfg.ops.iter().find(|o| o.kind == SC_BORROW && o.subkind == 2 && root_key(cfg, o.dst) == root) else { return false };
    match c.program.arena.get_expr(ExprId(bind.origin_expr)).0 {
        Expr::AddrOf(_) => true,
        Expr::Ident(_) => replacement_slot(c, cfg, st, root_key(cfg, bind.place), TyId(op.target)),
        _ => false,
    }
}

// Follow the typed bases, since an index intentionally collapses in place_key.
fn owner(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp) -> bool {
    let p = cfg.places[op.dst as usize];
    let root = root_key(cfg, op.dst);
    let mut active = frame_owner(c, cfg, root);
    for i in 0..p.projection_len {
        let pr = cfg.projections[(p.projection_start + i) as usize];
        let id = ExprId(pr.origin_expr);
        match c.program.arena.get_expr(id).0 {
            Expr::Field { base, .. } => {
                let mut ty = c.ty_of(*base);
                if let Ty::Ptr { inner, .. } = *c.types.get(ty) {
                    if i != 0 || root_kind(root) != SC_ROOT_LOCAL || !replacement_slot(c, cfg, st, root, TyId(op.target)) { return false; }
                    if st.deps.iter().any(|d| d.place == root && d.address && event(&st.closed, compose_field(d.target, pr.value.into())).is_some()) { return false; }
                    ty = inner;
                }
                if !matches!(c.types.get(ty), Ty::Struct(s) if !c.types.structs[s.0 as usize].packed) { return false; }
            }
            Expr::Index { base, .. } => {
                let ty = c.ty_of(*base);
                if !matches!(c.types.get(ty), Ty::Array { .. }) && !c.vec_buf_elem(ty).is_some_and(|(_, ptr, _)| !ptr) { return false; }
            }
            Expr::Deref(_) if i == 0 && p.root_kind == SC_ROOT_LOCAL => active = replacement_slot(c, cfg, st, root, TyId(op.target)),
            Expr::Ident(_) if i == 0 => match c.expr_res.get(&id) {
                Some(ExprRes::SelfField(s, _)) => active = c.types.owned_invoke(*s) == Some(FnId(cfg.fn_id)),
                Some(ExprRes::WithField(_, sid, _)) if !c.types.structs[sid.0 as usize].packed => {
                    if p.root_kind == SC_ROOT_PARAM { continue; }
                    if !with_slot(c, cfg, st, op, root) { return false; }
                    let Some((keys, first, true)) = assign::selection(c, cfg, &st.deps, op.dst, false, false) else { return false };
                    active = keys.len() == first + 1 && frame_owner(c, cfg, root_only(keys[first]));
                }
                _ => return false,
            },
            _ => return false,
        }
    }
    active
}

// An exact field address and a definite close summary prove that the helper left the field closed.
fn forwarded_field_close(c: &Checked, cfg: &Scfg, sum: &Summary, event: &Event) -> bool {
    cfg.ops.iter().filter(|o| o.kind == SC_CALL && o.span == event.span).any(|op| {
        let Some(fid) = super::super::super::summary::direct_call_id(c, op.origin_expr) else { return false };
        super::super::super::args::actual_args(c, op.origin_expr).take(op.target as usize).enumerate().any(|(i, arg)| {
            let Expr::AddrOf(field) = c.program.arena.get_expr(arg.expr).0 else { return false };
            matches!(c.program.arena.get_expr(*field).0, Expr::Field { .. })
                && alias::expr_key(c, cfg, arg.expr, 0) == event.key
                && sum.must_close(fid, arg.param.unwrap_or(i) as u32 + 1)
        })
    })
}

// By-value parameters have an implicit cleanup without a local SC_DROP.
pub(in crate::check::scfg::solve) fn parameters(c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, sum: &Summary, op: ScfgOp, out: &mut Vec<Diag>) {
    if st.trust != 0 || st.closed.is_empty() { return; }
    let Some(sig) = cfg.function(c) else { return };
    for e in &st.closed {
        let root = root_only(e.key);
        if root_kind(root) != SC_ROOT_PARAM || field_tag(e.key) == 0 || has(&st.vacant, root)
            || event(&st.moved, root).is_some() || event(&st.closed, root).is_some() || root_key(cfg, op.src) == root { continue; }
        let Some(i) = (root & 0x00ff_ffff).checked_sub(1) else { continue };
        let Some((_, ty, _)) = sig.params.get(i as usize) else { continue };
        if !drops_field(c, facts, *ty, e.key) || !(confirmed(cfg, e.span) || forwarded_field_close(c, cfg, sum, e)) { continue; }
        if out.iter().any(|d| matches!(d.kind, DIAG_CLOSED | DIAG_DBL_CLOSE) && root_only(d.place) == root && d.invalidation == e.span) { continue; }
        emit(out, diag(DIAG_DBL_CLOSE, cfg, root, op.span, op.span, e.span));
    }
}

pub(in crate::check::scfg::solve) fn with_owner(c: &Checked, cfg: &Scfg, facts: &Facts, op: ScfgOp, out: &mut Vec<Diag>) {
    if expr_ty(c, op.origin_expr).is_some_and(|t| facts.moves(t) && !matches!(c.types.get(t), Ty::Ptr { .. })) {
        emit(out, diag(DIAG_REPLACE, cfg, place_key(cfg, op.place), op.span, op.span, op.span));
    }
}

pub(super) fn check(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, out: &mut Vec<Diag>) {
    let Some(p) = cfg.places.get(op.dst as usize) else { return };
    // A whole global has no frame cleanup. Initializers carry no replacement target.
    if p.projection_len == 0 && p.root_kind != SC_ROOT_GLOBAL { return; }
    let root = root_key(cfg, op.dst);
    let key = place_key(cfg, op.dst);
    let field = p.projection_len == 1 && cfg.projections[p.projection_start as usize].kind == SC_PROJ_FIELD;
    let closed = (field_tag(key) != 0).then(|| event(&st.closed, key)).flatten().map(|i| st.closed[i].span);
    let mut origin = closed.unwrap_or(op.span);
    let mut valid = owner(c, cfg, st, op);
    if valid && p.root_kind == SC_ROOT_LOCAL {
        let raw = cfg.ops.iter().find(|o| o.kind == SC_UNINIT && o.flags != 0 && root_key(cfg, o.dst) == root);
        if let Some(raw) = raw {
            match prior(c, cfg, st, op) {
                EMPTY => return,
                LIVE => {}
                _ => { origin = raw.span; valid = false; }
            }
        }
    }
    if closed.is_some() {
        let stable = !st.is_addressed(root) || !cfg.ops.iter().any(|&o| exposed(cfg, o, root));
        if stable && prior(c, cfg, st, op) == EMPTY { return; }
        if cfg.ops.iter().any(|o| o.kind == SC_DROP && o.subkind == 0 && o.flags != 0 && root_key(cfg, o.place) == root) { valid = false; }
    }
    if valid && (!field || p.root_kind != SC_ROOT_LOCAL) && c.types.layout(TyId(op.target)).size == 0 { valid = false; }
    if !valid { emit(out, diag(DIAG_REPLACE, cfg, key, op.span, origin, op.span)); }
}

// Suggest replacement only for a direct parameter or an unpacked field.
fn replace_arg(c: &Checked, cfg: &Scfg, slot: ScfgPlace) -> Option<String> {
    if slot.root_kind != SC_ROOT_PARAM || slot.projection_len != 1 { return None; }
    let id = ExprId(cfg.projections[slot.projection_start as usize].origin_expr);
    let (base, field) = match (c.program.arena.get_expr(id).0, c.expr_res.get(&id)) {
        (Expr::Deref(base), _) => (base, None),
        (Expr::Field { base, name }, Some(ExprRes::FieldAccess(s, _))) if !c.types.structs[s.0 as usize].packed => (base, Some(name)),
        (Expr::Ident(name), Some(ExprRes::SelfField(s, _))) if !c.types.structs[s.0 as usize].packed => return Some(format!("&{name}")),
        _ => return None,
    };
    let Expr::Ident(name) = c.program.arena.get_expr(*base).0 else { return None };
    Some(if let Some(field) = field { format!("&{name}.{field}") } else { name.clone() })
}

pub(in crate::check::scfg::solve) fn message(c: &Checked, cfg: &Scfg, d: &Diag) -> Option<String> {
    let reason = "cannot drop the old value automatically";
    for (i, op) in cfg.ops.iter().enumerate() {
        if op.span != d.primary { continue; }
        if op.kind == SC_BORROW && op.subkind == 2 {
            return Some("cannot use 'with' on an owning value (use 'with(&...)' to borrow it)".into());
        }
        if op.kind != SC_MOVE || op.target == 0 || op.target == SC_NO { continue; }
        let root = root_key(cfg, op.dst);
        let key = if single_deref(cfg, op.dst) { root } else { place_key(cfg, op.dst) };
        if key != d.place { continue; }
        if cfg.places.get(op.dst as usize)?.projection_len == 0 { return None; }
        if d.origin != op.span && cfg.ops.iter().any(|o| o.kind == SC_UNINIT && o.span == d.origin && root_key(cfg, o.dst) == root) {
            return Some("this slot may be uninitialized (initialize it on every path before replacing it)".into());
        }
        if c.types.layout(TyId(op.target)).size == 0 { return Some("cannot replace zero-sized owning storage through an address".into()); }
        // A deferred close runs after the store and was registered before it.
        let mut deferred = false;
        for step in &cfg.ops[i + 1..] {
            if step.kind == SC_DROP && step.subkind == 1 { deferred = step.span.start < op.span.start; }
            if deferred && step.kind == SC_CLOSE && step.span.start < op.span.start && place_key(cfg, step.place) == key {
                return Some(format!("{reason} (cleanup is deferred, mutate in place)"));
            }
        }
        if d.origin != op.span { return Some(format!("{reason} (make cleanup consistent on every path before assigning)")); }
        let rebound = cfg.ops[..i].iter().any(|o| {
            if o.kind == SC_SWAP { return root_key(cfg, o.place) == root || root_key(cfg, o.src) == root; }
            root_key(cfg, o.dst) == root && cfg.places[o.dst as usize].projection_len == 0
        });
        if !rebound && let Some(arg) = replace_arg(c, cfg, *cfg.places.get(op.dst as usize)?) {
            return Some(format!(
                "{reason} (use 'mem.replace({arg}, replacement)' from 'std/mem' to get the old value)"
            ));
        }
        return None;
    }
    None
}
