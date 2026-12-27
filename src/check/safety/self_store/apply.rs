use super::*;
use crate::check::safety_pointer::ADDRESS;

impl Checker<'_> {
    fn struct_field_pointees(&self, st: &State, bases: &[VarId], off: usize, out: &mut Vec<VarId>) {
        for &b in bases {
            for &(src, k, owner, _) in &st.pointers {
                if src == b
                    && k == off
                    && owner != b
                    && !st.inherited.contains(&(b, owner))
                    && owner & (SLICE_PARAM | ROW_TABLE) == 0
                    && !super::super::globals::is_global_owner(owner)
                    && !out.contains(&owner)
                {
                    out.push(owner);
                }
            }
        }
    }

    fn add_field_src_owners(
        st: &State,
        sc: &SCtx,
        bases: &[VarId],
        src_ptrs: &[VarId],
        dsts: &[VarId],
        ao: bool,
        add: &mut OwnerPair,
    ) -> bool {
        let mut is_local = false;
        if !src_ptrs.is_empty() {
            for &sp in src_ptrs {
                if let Some(bs) = st.borrows.get(&sp) {
                    if ao {
                        add.1.extend(bs.iter().copied());
                    } else {
                        add.0.extend(bs.iter().copied());
                    }
                }
                if let Some(ab) = st.arena_borrows.get(&sp) {
                    add.1.extend(ab.iter().copied());
                }
                if st.alias.contains(&sp) {
                    is_local = true;
                }
            }
            return is_local;
        }
        for &b in bases {
            if let Some(bs) = st.borrows.get(&b) {
                for &o in bs {
                    if o != b && !dsts.contains(&o) && st.inherited.contains(&(b, o)) {
                        if ao {
                            add.1.insert(o);
                        } else {
                            add.0.insert(o);
                        }
                        if o & (SLICE_PARAM | ROW_TABLE) == 0
                            && !super::super::globals::is_global_owner(o)
                            && (!sc.is_ref_param(o) || st.alias.contains(&o))
                        {
                            is_local = true;
                        }
                    }
                }
            }
            if let Some(ab) = st.arena_borrows.get(&b) {
                add.1.extend(ab.iter().copied());
            }
        }
        is_local
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn apply_self_store(
        &mut self,
        arena: &Arena,
        target: ExprId,
        ss: &SelfStoreSummary,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        if ss.is_empty() {
            return;
        }
        let base_e = peel_casts(arena, target);
        let place = if let Expr::AddrOf(p) = *arena.get_expr(base_e).0 { p } else { base_e };
        if let Expr::StructLit { .. } = arena.get_expr(place).0 {
            self.apply_self_store_lit(arena, place, ss, span, sum, sc, st);
            return;
        }
        let Some(r) = self.local_root_vid(arena, place, sc) else { return };
        let mut bases = Vec::new();
        if self.is_ty(place, |t| matches!(t, Ty::Ptr { .. } | Ty::Iface(_))) {
            for &(src, k, owner, _) in &st.pointers {
                if src == r && k == ADDRESS && owner != r && !bases.contains(&owner) {
                    bases.push(owner);
                }
            }
        }
        if bases.is_empty() {
            bases.push(r);
        }
        for &(dst_off, src_kind) in &ss.pairs {
            let mut dsts = Vec::new();
            self.struct_field_pointees(st, &bases, dst_off, &mut dsts);
            let (mut add, mut is_local_src) = (OwnerPair::default(), false);
            match src_kind {
                SelfSrc::SelfStorage | SelfSrc::SelfArena | SelfSrc::Any => {
                    let ao = matches!(src_kind, SelfSrc::SelfArena);
                    for &b in &bases {
                        if ao {
                            add.1.insert(b);
                        } else {
                            add.0.insert(b);
                        }
                        if !sc.is_ref_param(b) || st.alias.contains(&b) {
                            is_local_src = true;
                        }
                    }
                }
                SelfSrc::Field(src_off) | SelfSrc::FieldArena(src_off) => {
                    let mut src_ptrs = Vec::new();
                    self.struct_field_pointees(st, &bases, src_off, &mut src_ptrs);
                    is_local_src = Self::add_field_src_owners(
                        st,
                        sc,
                        &bases,
                        &src_ptrs,
                        &dsts,
                        matches!(src_kind, SelfSrc::FieldArena(_)),
                        &mut add,
                    );
                }
            }
            if dsts.is_empty() {
                if is_local_src
                    && bases
                        .iter()
                        .any(|b| st.param_alias.contains(b) || sc.is_esc_param(*b) || st.glob_alias.contains_key(b))
                {
                    let kind = if bases.iter().any(|b| st.glob_alias.contains_key(b)) {
                        "global variable"
                    } else {
                        "dereferenced parameter"
                    };
                    self.emit_e122(
                        sc,
                        span,
                        format!("cannot store reference to local stack variable into {kind} (dangling pointer)"),
                    );
                }
                continue;
            }
            for &dv in &dsts {
                Self::add_owners_other(st, dv, &add, None);
                if is_local_src {
                    if sc.is_esc_param(dv) || st.param_alias.contains(&dv) {
                        self.emit_e122(
                            sc,
                            span,
                            "cannot store reference to local stack variable into \
                            dereferenced parameter (dangling pointer)"
                                .into(),
                        );
                    } else if st.glob_alias.contains_key(&dv) {
                        self.emit_e122(
                            sc,
                            span,
                            "cannot store reference to local stack variable into global variable (dangling pointer)"
                                .into(),
                        );
                    } else {
                        st.alias.insert(dv);
                    }
                }
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn apply_self_store_lit(
        &mut self,
        arena: &Arena,
        lit: ExprId,
        ss: &SelfStoreSummary,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        let Expr::StructLit { fields, .. } = arena.get_expr(lit).0 else { return };
        let ty = self.expr_ty[lit.0 as usize];
        if ty == NO_TY {
            return;
        }
        let Ty::Struct(sid) = *self.types.get(ty) else { return };
        let field_offs: Vec<(usize, ExprId)> = {
            let si = &self.types.structs[sid.0 as usize];
            fields
                .iter()
                .enumerate()
                .filter_map(|(i, f)| {
                    let k = f.name.as_ref().and_then(|n| si.field_index(n)).unwrap_or(i);
                    si.fields.get(k).map(|fd| (fd.offset as usize, f.value))
                })
                .collect()
        };
        let field_expr = |off: usize| field_offs.iter().find(|&&(o, _)| o == off).map(|&(_, e)| e);
        for &(dst_off, src_kind) in &ss.pairs {
            let Some(de) = field_expr(dst_off) else { continue };
            let (mut add, mut is_local_src) = (OwnerPair::default(), false);
            match src_kind {
                SelfSrc::SelfStorage | SelfSrc::SelfArena | SelfSrc::Any => is_local_src = true,
                SelfSrc::Field(src_off) | SelfSrc::FieldArena(src_off) => {
                    let ao = matches!(src_kind, SelfSrc::FieldArena(_));
                    if let Some(se) = field_expr(src_off) {
                        let sp = if let Expr::AddrOf(p) = *arena.get_expr(peel_casts(arena, se)).0 { p } else { se };
                        if self.is_ty(se, |t| matches!(t, Ty::Ptr { .. }))
                            && let Some(sv) = self.local_root_vid(arena, sp, sc)
                        {
                            if let Some(bs) = st.borrows.get(&sv) {
                                if ao {
                                    add.1.extend(bs.iter().copied());
                                } else {
                                    add.0.extend(bs.iter().copied());
                                }
                            }
                            if let Some(ab) = st.arena_borrows.get(&sv) {
                                add.1.extend(ab.iter().copied());
                            }
                            if st.alias.contains(&sv) {
                                is_local_src = true;
                            }
                        } else {
                            let so = self.expr_owners(arena, se, sum, sc, st);
                            if ao {
                                add.1.extend(so.0.iter().copied());
                                add.1.extend(so.1.iter().copied());
                            } else {
                                add = so;
                            }
                        }
                    }
                }
            }
            let dp = if let Expr::AddrOf(p) = *arena.get_expr(peel_casts(arena, de)).0 { p } else { de };
            if let Some(dv) = self.local_root_vid(arena, dp, sc) {
                Self::add_owners_other(st, dv, &add, None);
            }
            if is_local_src {
                self.taint_escape_arg(arena, de, span, sum, sc, st);
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn apply_call_self_stores(
        &mut self,
        arena: &Arena,
        func: FnId,
        recv: Option<ExprId>,
        args: &[CallArg],
        ord: Option<&[usize]>,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        if let Some(rv) = recv
            && let Some(ss) = sum.self_stores.fn_slot.get(&(func, 0))
        {
            self.apply_self_store(arena, rv, ss, span, sum, sc, st);
        }
        for (ai, a) in args.iter().enumerate() {
            if let Some(ss) =
                sum.self_stores.fn_slot.get(&(func, ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai) + 1))
            {
                self.apply_self_store(arena, a.value, ss, span, sum, sc, st);
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn apply_iface_self_stores(
        &mut self,
        arena: &Arena,
        iface: IfaceId,
        method: usize,
        recv: ExprId,
        args: &[CallArg],
        ord: Option<&[usize]>,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        if let Some(ss) = sum.self_stores.iface_slot.get(&(iface, method, 0)) {
            self.apply_self_store(arena, recv, ss, span, sum, sc, st);
        }
        for (ai, a) in args.iter().enumerate() {
            if let Some(ss) =
                sum.self_stores.iface_slot.get(&(iface, method, ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai) + 1))
            {
                self.apply_self_store(arena, a.value, ss, span, sum, sc, st);
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn apply_fnptr_self_stores(
        &mut self,
        arena: &Arena,
        ct: TyId,
        args: &[CallArg],
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
    ) {
        for (ai, a) in args.iter().enumerate() {
            if let Some(ss) = sum.self_stores.fnptr_slot.get(&(ct, ai + 1)) {
                self.apply_self_store(arena, a.value, ss, span, sum, sc, st);
            }
        }
    }
}
