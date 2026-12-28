use super::*;

// A Shared view pins a handle field. It is neither an inline storage view
// nor evidence that two pointers name different allocations.
const SHARED: usize = 3 << (usize::BITS - 2);

pub(in super::super) fn tagged(field: usize) -> bool {
    (SHARED..usize::MAX).contains(&field)
}

impl Checker<'_> {
    fn inline_shared_slot(
        &self, arena: &Arena, id: ExprId, sc: &SCtx, st: &State,
    ) -> Option<(VarId, usize)> {
        let ExprRes::FieldAccess(_, slot) = *self.expr_res.get(&id)? else { return None };
        let Expr::Field { base, .. } = *arena.get_expr(id).0 else { return None };
        let ExprRes::Local(name) = self.expr_res.get(&base)? else { return None };
        let root = sc.lookup(name)?;
        (self.is_ty(base, |t| matches!(t, Ty::Struct(_))) && sc.self_vid != Some(root)
            && !st.alias.contains(&root) && !st.param_alias.contains(&root)
            && !st.retained.contains(&root) && !st.borrows.contains_key(&root)
            && !st.arena_borrows.contains_key(&root) && !st.glob_alias.contains_key(&root))
            .then_some((root, SHARED | slot))
    }

    pub(in super::super) fn shared_field_view(
        &self, arena: &Arena, value: ExprId, root: VarId, sum: &SafetySummaries, sc: &SCtx, st: &State,
    ) -> Option<usize> {
        let ExprRes::MethodCall { recv, func } = *self.expr_res.get(&value)? else { return None };
        let i = func.0 as usize;
        let getter = &self.fns[i];
        if getter.name != "as_ref" || !getter.params.is_empty() || sum.fn_ret_borrows[i] != 1
            || !self.checked_caller(sc) || !self.is_ty(value, |t| matches!(t, Ty::Ptr { is_const: true, .. })) { return None; }
        let sid = getter.recv?;
        let (module, name, args) = self.types.structs[sid.0 as usize].generic_origin.as_ref()?;
        if name != "Shared" || args.len() != 1 || *module != getter.module
            || !super::super::lambda::is_par_mod(self.mod_meta(), *module)
            || !self.is_ty(recv, |t| matches!(t, Ty::Struct(s) if *s == sid)) { return None; }
        let (owner, field) = self.inline_shared_slot(arena, recv, sc, st)?;
        (owner == root).then_some(field)
    }

    pub(super) fn shared_receiver_slot(
        &self, arena: &Arena, recv: ExprId, key: u32, sum: &SafetySummaries, sc: &SCtx, st: &State,
    ) -> Option<(VarId, usize)> {
        if st.fields.is_empty() || !self.checked_caller(sc) { return None; }
        let call = ExprId(key ^ (1 << 30));
        let ExprRes::MethodCall { recv: actual, func } = *self.expr_res.get(&call)? else { return None };
        let i = func.0 as usize;
        let sig = &self.fns[i];
        if recv != actual || sum.closes_slot(func, 0) || sum.arena_mutates_slot(func, 0)
            || sum.fn_backing_mut[i] & 1 != 0 || sum.stores_to_global(func, 0)
            || (sig.inferred_effects.0 | sig.declared_effects.0) & Effects::MEM.0 != 0 { return None; }
        // An inline scalar receiver cannot reach a sibling handle's backing.
        if self.flat_fields(self.expr_ty[recv.0 as usize], false, true).is_some() {
            return self.inline_shared_slot(arena, recv, sc, st);
        }
        // The const receiver rule already identifies writes to synchronized storage.
        if !self.is_ty(recv, |t| matches!(t, Ty::Ptr { is_const: true, .. }))
            || !super::super::validate_const::const_sync_call(&self.types, self.mod_meta(), sig, false) { return None; }
        let ExprRes::Local(name) = self.expr_res.get(&recv)? else { return None };
        let src = sc.lookup(name)?;
        let root = st.sole_owner(src)?;
        let field = *st.fields.get(&(src, root))?;
        (tagged(field) && !st.inherited.contains(&(src, root)) && !st.invalidated.contains_key(&src))
            .then_some((root, field))
    }
}
