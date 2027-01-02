use super::*;

impl Plans {
    pub(in crate::check) fn record_discard(
        &mut self, id: ExprId, arm: Option<usize>, method: FnId, caller: Option<FnId>,
    ) {
        let methods = self.discarded.entry(id).or_default();
        if methods.contains(&(arm, method)) { return; }
        methods.push((arm, method));
        if let Some(fid) = caller { self.discard_calls.push((fid, method)); }
    }

    // Discarded failures close at the call or catch, without a local binding.
    pub(in crate::check) fn discards(&self, id: ExprId) -> &[(Option<usize>, FnId)] {
        self.discarded.get(&id).map_or(&[], Vec::as_slice)
    }

    pub fn copied_field(&self, id: ExprId) -> bool { matches!(self.field_uses.get(&id), Some(FieldUse::Copy)) }

    pub(in crate::check) fn ret_local(
        &self, sc: &SCtx, name: &str, id: ExprId, aggregate: ExprId, out: &mut Vec<VarId>,
    ) {
        let Some(v) = sc.lookup(name) else { return };
        // A moved owner can only be closed on another path. An earlier operand
        // transfers at aggregate construction, after any fallible siblings.
        if let Some(&i) = sc.auto.ids.get(&v) {
            let disarmed = |e| self.changes.get(&e).is_some_and(|c| c.contains(&(i, false)));
            if disarmed(id) || (aggregate != id && disarmed(aggregate)) { return; }
        }
        if !out.contains(&v) { out.push(v); }
    }

    pub(in crate::check) fn record(&mut self, id: ExprId, index: usize, live: bool) {
        let changes = self.changes.entry(id).or_default();
        if !changes.contains(&(index, live)) { changes.push((index, live)); }
    }

    pub(in crate::check) fn disarm(&mut self, sc: &SCtx, st: &mut State, v: VarId, id: ExprId) {
        if let Some(bit) = st.live.get_mut(&v) {
            *bit = DEAD;
            self.record(id, sc.auto.ids[&v], false);
        }
    }
}
