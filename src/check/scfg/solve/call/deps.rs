//! Carry, invalidate and exchange dependencies at calls.
use super::*;

pub(super) fn copy_backing(cfg: &Scfg, st: &mut State, dst: u64, src: u32, kind: u8) {
    copy_backing_at(st, dst, place_key(cfg, src), kind, false);
}

pub(super) fn copy_backing_at(st: &mut State, dst: u64, key: u64, kind: u8, conditional: bool) {
    if key == u64::MAX { return; }
    let root = root_only(key);
    let sibling_fields = !st.saturated && key != root && super::super::copy::siblings(st, key);
    let deps: Vec<_> = st.deps.iter().copied().filter(|d|
        d.place == key || (d.place == root && !sibling_fields) || (key == root && root_only(d.place) == root)).collect();
    for mut d in deps {
        // Whole-record returns relocate carried backing fields with their descriptor.
        if d.carried {
            if let Some(target) = copy_dep_place(d.target, dst, root).filter(|k| k & (1 << 52) == 0) { d.target = target; }
            else { d.carried = false; }
        }
        d.conditional |= conditional;
        let _ = add_dep(st, Dep { place: dst, kind: if kind == 3 { 3 } else { d.kind }, ..d });
    }
}

// Record the first mutation after each loan, even when a root has earlier unrelated events.
pub(super) fn invalidate_loans(st: &mut State, key: u64, span: ScfgSpan, arena: bool) {
    let mut hit = false;
    for d in &mut st.deps {
        let tracked = if arena { d.kind == 3 } else { d.kind >= TABLE };
        if tracked && d.generation == 0 && invalidated(*d, key) {
            d.invalidate(st.current_op);
            hit = true;
        }
    }
    if hit { let _ = add_event(&mut st.inval, root_only(key), span); }
}

pub(super) fn swap_deps(cfg: &Scfg, st: &mut State, op: ScfgOp, emit_it: bool, out: &mut Vec<Diag>) {
    let rk = place_key(cfg, op.place);
    let ak = place_key(cfg, cfg.values[op.aux as usize]);
    let target = st.deps.iter().find(|d| d.place == ak && d.physical()).map_or(ak, |d| d.target);
    let recv: Vec<_> = st.deps.iter().copied().filter(|d| d.place == rk).collect();
    let arg: Vec<_> = st.deps.iter().copied().filter(|d| d.place == target).collect();
    st.clear_deps(rk); st.clear_deps(target);
    for d in &arg { let _ = add_dep(st, Dep { place: rk, ..*d }); }
    for d in &recv { let _ = add_dep(st, Dep { place: target, ..*d }); }
    if emit_it && st.trust == 0 {
        for (deps, dst) in [(&recv, target), (&arg, rk)] {
            if matches!(root_kind(dst), SC_ROOT_PARAM | SC_ROOT_GLOBAL)
                && let Some(d) = deps.iter().find(|d| d.lifetime() && local_temp(d.target)) {
                emit(out, diag(DIAG_ESCAPE, cfg, d.target, op.span, d.origin, op.span));
            }
        }
    }
}
