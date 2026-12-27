//! Register local owners and record when calls rearm them.
use super::*;

impl Checker<'_> {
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
