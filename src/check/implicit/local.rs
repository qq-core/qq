//! Register local owners and record when calls rearm them.
use super::*;

impl Checker<'_> {
    pub(in crate::check) fn check_named_read(
        &mut self, arena: &Arena, sc: &mut SCtx, st: &State, v: VarId, id: ExprId, name: &str,
    ) {
        if self.report_unavailable_read(arena, sc, st, v, id, Some(name)) { return; }
        if let Some(stale) = st.invalidated.get(&v) {
            let msg = self.stale_use_msg(sc, stale.reported, name);
            self.emit_e130(sc, id.0, arena.get_expr(id).1, msg, stale.mutation, Some((arena, v)));
        }
    }

    pub(in crate::check) fn report_unavailable_read(
        &mut self, arena: &Arena, sc: &mut SCtx, st: &State, v: VarId, id: ExprId, name: Option<&str>,
    ) -> bool {
        let closed = st.closed.contains(&v);
        if !closed && !st.moved.contains(&v) { return false; }
        let span = arena.get_expr(id).1;
        let name = name.unwrap_or_else(|| sc.name_of(v));
        if !closed {
            let msg = format!("use of moved owning value '{name}'");
            self.emit_e123(sc, id, span, msg);
            return true;
        }
        let msg = format!("use of closed/freed variable '{name}'");
        if let Some(i) = self.emit_traced(sc, id, span, msg)
            && let Some(t) = self.diags.items[i].timeline.as_mut()
        {
            t.closed_read = true;
        }
        true
    }

    pub(in crate::check) fn report_element_close(
        &mut self, sc: &mut SCtx, id: ExprId, span: Span, msg: String, indexed: Option<(&Arena, ExprId, bool)>,
    ) {
        use crate::span::CloseHelp;
        let next = self.diags.items.len();
        self.emit_e123(sc, id, span, msg);
        let Some(row) = self.diags.items.get_mut(next) else { return };
        row.close_help = Some(CloseHelp::Borrowed);
        let Some(t) = row.timeline.as_mut() else { return };
        t.conflict = Some(span);
        let Some((arena, target, vector)) = indexed else { return };
        let Expr::Call { args, .. } = arena.get_expr(id).0 else { return };
        if let (Expr::AddrOf(_), at) = arena.get_expr(target)
            && args.iter().any(|a| a.value == target)
        {
            t.borrow = Some(at);
        }
        let Some(v) = self.place_root(arena, target, sc, true) else { return };
        let row = &mut self.diags.items[next];
        if vector { row.close_help = Some(CloseHelp::Container); }
        let Some(t) = row.timeline.as_mut() else { return };
        for c in sc.cleanups.iter().flatten() {
            if let Cleanup::Raii { bind_vid, targets, span, .. } = c && *bind_vid == v && targets.is_empty() {
                t.owner = Some(*span);
                t.cleanup = Some(*span);
                return;
            }
        }
        // Another argument or a chained call can close a different owner at this site.
        if args.is_empty() && self.expr_ty[id.0 as usize] == self.types.void { t.conflict = None; }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn track_local(
        &mut self,
        sc: &mut SCtx,
        st: &mut State,
        sum: &SafetySummaries,
        site: Binding,
        var: VarId,
        ty: TyId,
        span: Span,
        armed: bool,
    ) {
        let Some(caller) = sc.auto.caller else { return };
        if ty == NO_TY || !sum.is_owning_ty(&self.types, ty) {
            return;
        }
        let plans = &mut self.drops.implicit;
        let idx = *plans.by_site.entry(site).or_insert_with(|| {
            let idx = plans.owners.len();
            plans.owners.push(Owner {
                armed,
                scope_trusted: sc.in_trust,
                ..Owner::new(caller, span, ty)
            });
            idx
        });
        sc.auto.ids.insert(var, idx);
        st.live.insert(var, if armed { LIVE } else { DEAD });
        if !armed {
            st.first.insert(var, (0, 0));
        }
        let item = Cleanup::Implicit(var);
        if matches!(site, Binding::Local(..)) {
            sc.cleanups.last_mut().unwrap().push(item);
        } else {
            sc.auto.bindings.push(item);
        }
    }

    pub(in crate::check) fn arm_call(
        &mut self,
        arena: &Arena,
        place: ExprId,
        id: ExprId,
        sc: &SCtx,
        st: &mut State,
    ) {
        if !st.live.is_empty()
            && let Some(v) = self.local_root_vid(arena, place, sc)
        {
            if let Some((seen, _)) = st.first.get_mut(&v) {
                *seen = u64::MAX;
            }
            if let Some(bit) = st.live.get_mut(&v)
                && *bit != LIVE
                && !st.moved.contains(&v)
                && !st.closed.contains(&v)
            {
                *bit = LIVE;
                self.drops.implicit.record(id, sc.auto.ids[&v], true);
            }
        }
    }
}
