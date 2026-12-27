//! The caller receives the result only after all postconditions succeed.
use super::*;

impl Checker<'_> {
    // The ordinary body owns its parameters even when contracts are omitted.
    // A precondition can replace an owner before the body moves it.
    pub(in super::super) fn consumes_parameter(&mut self, sc: &mut SCtx, v: VarId, replace: bool) -> bool {
        let Some((id, span, post)) = sc.auto.contract else { return false };
        if replace && !post || !sc.params.contains_key(&v) || !sc.auto.ids.contains_key(&v) { return false; }
        self.emit_e123(sc, id, span, "a contract cannot move or close an owning parameter".into());
        true
    }

    pub(in super::super) fn contract_drops(
        &mut self, arena: &Arena, bi: usize, sum: &SafetySummaries, sc: &mut SCtx, st: &State,
    ) {
        let (fid, _, reqs, ens, _) = &self.fn_bodies[bi];
        if reqs.is_empty() && ens.is_empty() { return; }
        let (fid, reqs, ens) = (*fid, reqs.clone(), ens.clone());

        // Nested contract blocks must not consume the function body's cleanup plan.
        sc.cleanups.push(std::mem::take(&mut sc.auto.bindings));
        if !reqs.is_empty() {
            let mut pre = st.clone();
            for id in reqs {
                sc.auto.contract = Some((id, arena.get_expr(id).1, false));
                self.safety_expr(arena, id, sum, sc, &mut pre, Dest::Read);
                if pre.diverged { break; }
            }
        }
        let params = sc.cleanups.pop().unwrap();

        if let Some(&first) = ens.first() {
            let mut post = st.clone();
            let ty = self.fns[fid.0 as usize].ret;
            sc.scopes.push(FxMap::default());
            let ret = (ty != self.types.void && ty != NO_TY).then(|| {
                let v = sc.def_var((0, u32::MAX), "ret");
                sc.set_var_ty(v, ty);
                post.bind(v, false, false, Default::default());
                self.track_local(sc, &mut post, sum, Binding::Post(fid), v, ty, arena.get_expr(first).1, true);
                v
            });
            sc.cleanups.push(std::mem::take(&mut sc.auto.bindings));
            for id in ens {
                let span = arena.get_expr(id).1;
                sc.auto.contract = Some((id, span, true));
                if let Some(&idx) = ret.and_then(|v| sc.auto.ids.get(&v)) {
                    self.drops.implicit.owners[idx].span = span;
                }
                self.safety_expr(arena, id, sum, sc, &mut post, Dest::Read);
                if post.diverged { break; }
                if let Some(v) = ret && (post.live.get(&v).is_some_and(|&bits| bits != LIVE)
                    || post.moved.contains(&v) || post.closed.contains(&v) || self.partial_drop(&post, v, "", ty)) {
                    let message = "a successful postcondition must leave 'ret' live";
                    self.emit_e123(sc, id, span, message.into());
                    break;
                }
            }
            sc.cleanups.pop();
            sc.scopes.pop();
        }
        sc.auto.contract = None;
        sc.auto.bindings = params;
    }

    pub(in super::super) fn check_exit(&mut self, arena: &Arena, sum: &SafetySummaries, sc: &mut SCtx, st: &State) {
        if sc.cleanups.iter().any(|scope| !scope.is_empty()) {
            let mut fail = st.clone();
            self.function_exit(arena, None, Dest::Move, sum, sc, &mut fail);
        }
    }

    pub(in super::super) fn function_exit(
        &mut self, arena: &Arena, value: Option<ExprId>, dest: Dest,
        sum: &SafetySummaries, sc: &mut SCtx, st: &mut State,
    ) {
        // An operand can break or continue a loop inside an index. In that case, keep
        // the base protected until the operand completes and the exit is certain.
        let indexed = !sc.index_roots.is_empty();
        let delay = indexed && sc.loops.last().is_some_and(|l| l.in_index);
        let mut active = (indexed && !delay).then(|| std::mem::take(&mut sc.index_roots));
        let snap = value.and_then(|v| {
            // A failure transfers its payload without borrowing it as the success type.
            self.safety_expr(arena, v, sum, sc, st, dest);
            if dest == Dest::Return { self.capture_ret_snap(arena, v, sum, sc, st) } else { None }
        });
        if delay { active = Some(std::mem::take(&mut sc.index_roots)); }
        self.run_cleanups_checking_ret(arena, 0, snap.as_ref(), sum, sc, st);
        if let Some(roots) = active { sc.index_roots = roots; }
    }
}
