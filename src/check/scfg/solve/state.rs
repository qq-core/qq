//! Track solver events and invalidate loans when their storage changes.
use super::*;

pub(super) fn swap_retain<T>(xs: &mut Vec<T>, keep: impl Fn(&T) -> bool) {
    let mut i = 0;
    while i < xs.len() { if keep(&xs[i]) { i += 1; } else { xs.swap_remove(i); } }
}
pub(super) fn event(xs: &[Event], key: u64) -> Option<usize> { xs.iter().position(|e| e.key == key) }
pub(super) fn has(xs: &[u64], key: u64) -> bool { xs.contains(&key) }
pub(super) fn add_event(xs: &mut Vec<Event>, key: u64, span: ScfgSpan) -> bool {
    if key == u64::MAX || event(xs, key).is_some() { return false; }
    xs.push(Event { key, span, reported: false }); true
}
pub(super) fn add_dep(st: &mut State, dep: Dep) -> bool {
    if dep.place == u64::MAX || dep.target == u64::MAX || dep.place == dep.target { return false; }
    if let Some(old) = st.deps.iter_mut().find(|d| {
        d.place == dep.place && d.target == dep.target && d.storage == dep.storage
            && d.epoch == dep.epoch && d.class() == dep.class()
    }) {
        return join::merge_dep(old, dep);
    }
    if st.deps.len() >= MAX_DEPENDENCIES { st.saturated = true; return false; }
    st.deps.push(dep); true
}

impl State {
    pub(super) fn source_deps(&self, key: u64) -> impl Iterator<Item = &Dep> {
        source_deps(&self.deps, key)
    }
    pub(super) fn clear_moved_closed(&mut self, key: u64) {
        // Equal saturated keys can name distinct siblings. Only a definite replacement reopens a place.
        if saturated_path(key) { return; }
        // A field write starts the cleanup of an uninitialized local.
        let owner = if root_kind(key) == SC_ROOT_LOCAL { root_only(key) } else { key };
        swap_retain(&mut self.vacant, |k| *k != key && *k != owner);
        swap_retain(&mut self.moved, |e| e.key != key);
        swap_retain(&mut self.closed, |e| e.key != key);
    }
    pub(super) fn inval(&mut self, target: u64, span: ScfgSpan, arena: bool) {
        self.inval_except(target, u64::MAX, span, arena);
    }
    pub(super) fn inval_except(&mut self, target: u64, except: u64, span: ScfgSpan, arena: bool) {
        self.inval_active(target, except, u64::MAX, span, arena);
    }
    pub(super) fn inval_active(&mut self, target: u64, except: u64, operand: u64, span: ScfgSpan, arena: bool) {
        self.inval_preserving(target, except, operand, span, arena, &[]);
    }
    pub(super) fn inval_preserving(&mut self, target: u64, except: u64, operand: u64, span: ScfgSpan, arena: bool, saved: &[u64]) {
        self.inval_receiver(target, except, [operand, u64::MAX], span, arena, saved);
    }
    pub(super) fn inval_receiver(&mut self, target: u64, except: u64, [operand, owner]: [u64; 2],
        span: ScfgSpan, arena: bool, saved: &[u64]) {
        if target == u64::MAX { return; }
        let mut hit = false;
        for d in &mut self.deps {
            if d.place == except || d.place == root_only(except) || saved.contains(&d.place) || (!arena && d.kind == 3) { continue; }
            // The evaluated address is the active handle for this write. Other aliases still expire.
            if d.place == operand && d.address && d.target == target { continue; }
            let loan = Dep { address: d.address || d.place == owner, ..*d };
            if invalidated(loan, target) { d.invalidate(self.current_op); hit = true; }
        }
        if hit { let _ = add_event(&mut self.inval, root_only(target), span); }
    }
}
