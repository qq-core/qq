//! Keep the owners of stored views and pointers across calls and control flow.
use super::*;
use crate::check::{safety_arena, safety_state};

impl State {
    pub(in crate::check) fn add_owners(&mut self, vid: VarId, owners: &OwnerPair) {
        self.retain_owners(vid, owners, false);
    }

    fn retain_owners(&mut self, vid: VarId, owners: &OwnerPair, inherited: bool) {
        if !owners.0.is_empty() || !owners.1.is_empty() {
            self.independent.remove(&vid);
        }
        if !self.fields.is_empty() {
            for &o in &owners.0 {
                self.fields.remove(&(vid, o));
            }
        }
        if !owners.0.is_empty() {
            let roots = self.borrows.entry(vid).or_default();
            if inherited {
                // A repeated view keeps its lifetime edge. A direct borrow stays direct.
                for &o in &owners.0 {
                    let new = roots.insert(o);
                    if o == vid {
                        self.inherited.remove(&(vid, o));
                    } else if new {
                        self.inherited.insert((vid, o));
                    }
                }
            } else {
                if !self.inherited.is_empty() {
                    for &o in &owners.0 {
                        self.inherited.remove(&(vid, o));
                    }
                }
                roots.extend(owners.0.iter().copied());
            }
        }
        if !owners.1.is_empty() {
            self.arena_borrows.entry(vid).or_default().extend(owners.1.iter().copied());
        }
    }

    /// A dependency inherited from a pointee is a lifetime constraint, not another address.
    pub(in crate::check) fn merge_inherited(&mut self, other: &Self) {
        self.inherited.retain(|&(v, root)| {
            other.inherited.contains(&(v, root)) || !other.borrows.get(&v).is_some_and(|s| s.contains(&root))
        });
        for &(v, root) in &other.inherited {
            if !self.borrows.get(&v).is_some_and(|s| s.contains(&root)) {
                self.inherited.insert((v, root));
            }
        }
    }
}

impl Checker<'_> {
    // Snapshot both kinds of edges together, before arm-local names go out of scope.
    pub(in crate::check) fn save_tail_owners(
        &self,
        arena: &Arena,
        id: ExprId,
        owners: OwnerPair,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &State,
    ) {
        let mut via = FxSet::default();
        if !owners.0.is_empty()
            && (self.is_ty(id, |t| matches!(t, Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Iface(_) | Ty::Closure { .. }))
                || self.is_wrapper_target(self.expr_ty[id.0 as usize]))
        {
            for &r in &owners.0 {
                if self.inherited_owner(arena, id, sum, sc, st, r) {
                    via.insert(r);
                }
            }
        }
        sc.tail_owners.insert(id, (owners, via));
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn retain_through(
        &mut self,
        arena: &Arena,
        id: ExprId,
        (place, root, through): (ExprId, Option<VarId>, &[VarId]),
        (src, own, skip): (ExprId, &OwnerPair, Option<VarId>),
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        let projected = !through.is_empty()
            && matches!(self.expr_res.get(&id), Some(ExprRes::Fn(_) | ExprRes::MethodCall { .. }))
            && matches!(self.expr_res.get(&peel_casts(arena, place)), Some(ExprRes::FieldAccess(..)));
        for &v in through {
            let ptr_param = sc.params.contains_key(&v);
            Self::add_owners_other(st, v, own, if projected { skip } else { None });
            if ptr_param {
                for &o in &own.0 {
                    if o != v && !through.contains(&o) {
                        st.inherited.insert((v, o));
                    }
                }
            }
        }
        self.retain_arg(arena, id, place, root, src, own, sum, sc, st);
        if !through.is_empty()
            && let Some(r) = root
        {
            for &v in &own.0 {
                if !through.contains(&v) {
                    st.inherited.insert((r, v));
                }
            }
        }
    }

    pub(in crate::check) fn vec_has_mut_ptr(&self, ty: TyId) -> bool {
        self.vec_buf_elem(ty).is_some_and(|(_, _, elem)| {
            safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(), elem, &mut Vec::new())
        })
    }

    // A stored pointer parameter can lack local borrow edges.
    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn retain_vec_param(
        &self,
        arena: &Arena,
        mut dst: ExprId,
        v: VarId,
        src: ExprId,
        sum: &SafetySummaries,
        sc: &SCtx,
        st: &mut State,
    ) {
        let ptr = loop {
            let ty = self.expr_ty[dst.0 as usize];
            if ty != NO_TY
                && let Some((_, ptr, _)) = self.vec_buf_elem(ty)
            {
                break ptr;
            }
            if let Some(place) = self.addressed_place(arena, dst) {
                dst = place;
                continue;
            }
            let (Expr::Field { base, .. } | Expr::Index { base, .. }) = arena.get_expr(dst).0 else { return };
            dst = *base;
        };
        if !safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(), self.expr_ty[src.0 as usize], &mut Vec::new())
            || !self.is_param_alias_expr(arena, src, sum, sc, st)
        {
            return;
        }
        if st.retained.insert(v)
            && ptr
            && let Some(owners) = st.borrows.get(&v)
        {
            st.retained.extend(owners);
        }
        if !self.vec_has_mut_ptr(self.expr_ty[dst.0 as usize]) || !self.is_ty(src, |t| matches!(t, Ty::Struct(_))) {
            return;
        }
        self.store_origins(arena, src, v, sum, sc, st);
    }

    // A destructor can write through the parameter stored inside an element.
    pub(in crate::check) fn drop_retained(
        &self,
        st: &mut State,
        vid: VarId,
        ty: TyId,
        sum: &SafetySummaries,
        site: Option<Span>,
    ) {
        if (st.param_alias.contains(&vid) || st.retained_param(vid))
            && ty != NO_TY
            && self.vec_buf_elem(ty).is_some_and(|(_, _, elem)| sum.is_owning_ty(&self.types, elem))
        {
            st.invalidate_param_views(Some(vid), site);
            if st.retained.contains(&vid)
                && let Some(saved) = st.borrows.get(&vid)
            {
                for (&src, roots) in &st.borrows {
                    if src != vid && !roots.is_disjoint(saved) {
                        safety_state::record_invalidation(&mut st.invalidated, src, vid, site, None);
                    }
                }
            }
        }
    }

    // The callee keeps a view of the source. A pointer parameter can itself name the owner.
    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn retain_arg(
        &mut self,
        arena: &Arena,
        id: ExprId,
        dst: ExprId,
        root: Option<VarId>,
        src: ExprId,
        owners: &OwnerPair,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        self.share_store((arena, sum), dst, root, sc, st, owners);
        if let Some(v) = root {
            let ty = self.expr_ty[src.0 as usize];
            st.retain_owners(v, owners, ty != NO_TY && !self.is_writable_field(ty));
            self.retain_slot(arena, dst, v, src, sum, sc, st);
            self.retain_vec_param(arena, dst, v, src, sum, sc, st);
        }
        // A pointer field names separate storage, even when its containing record is local.
        if self.is_ty(dst, |t| matches!(t, Ty::Ptr { .. })) && !self.is_local_expr(dst) {
            return;
        }
        if !self.is_ty(src, |t| matches!(t, Ty::Ptr { inner, .. } if sum.is_owning_ty(&self.types, *inner))) {
            return;
        }
        let Some((sid, _)) = self.types.struct_id_of(self.expr_ty[src.0 as usize]) else { return };
        if sum.has_ar[sid.0 as usize] {
            return;
        }
        let Some(v) = root.or_else(|| self.pointer_root(arena, dst, sc)) else { return };
        if root.is_none() {
            st.add_owners(v, owners);
        }
        if !sc.in_trust
            && owners.0.contains(&v)
            && let Expr::AddrOf(inner) = arena.get_expr(src).0
            && self.pointer_root(arena, *inner, sc) == Some(v)
        {
            self.emit_e132(
                sc,
                id.0,
                arena.get_expr(id).1,
                format!("cannot store a borrow of '{}' into itself", sc.name_of(v)),
            );
        }
        if let Some(ExprRes::Local(name)) = self.expr_res.get(&src)
            && let Some(owner) = sc.lookup(name)
            && sc.params.contains_key(&owner)
            && owner != v
        {
            st.independent.remove(&v);
            // The retained pointer supersedes an earlier view of the same owner.
            st.inherited.remove(&(v, owner));
            st.fields.remove(&(v, owner));
            st.borrows.entry(v).or_default().insert(owner);
        }
    }
}
