use super::*;

impl Checker<'_> {
    fn push_target(out: &mut Vec<VarId>, v: VarId) {
        if v & (SLICE_PARAM | ROW_TABLE) == 0 && !super::super::globals::is_global_owner(v) && !out.contains(&v) {
            out.push(v);
        }
    }

    fn push_direct_borrows(st: &State, v: VarId, out: &mut Vec<VarId>) {
        if let Some(bs) = st.borrows.get(&v) {
            for &o in bs {
                if o != v && !st.inherited.contains(&(v, o)) { Self::push_target(out, o); }
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn collect_wrapper_targets(&self, arena: &Arena, id: ExprId, sum: &SafetySummaries,
        sc: &SCtx, st: &State, through: &mut Vec<VarId>, roots: &mut Vec<VarId>)
    {
        let tail = |body: &[StmtId], through: &mut Vec<VarId>, roots: &mut Vec<VarId>| {
            if let Some(&s) = body.last() && let Stmt::Expr(e) = arena.get_stmt(s).0 {
                self.collect_wrapper_targets(arena, *e, sum, sc, st, through, roots);
            }
        };
        match arena.get_expr(id).0 {
            Expr::AddrOf(p) => if let Some(v) = self.local_root_vid(arena, *p, sc) {
                Self::push_target(through, v);
                if self.is_writable_field(self.expr_ty[p.0 as usize]) { Self::push_direct_borrows(st, v, through); }
            } else {
                self.collect_wrapper_targets(arena, *p, sum, sc, st, through, roots);
            },
            Expr::Cast { inner: p, .. } | Expr::Try(p) =>
                self.collect_wrapper_targets(arena, *p, sum, sc, st, through, roots),
            Expr::StructLit { fields, .. } => for f in fields {
                if self.is_writable_field(self.expr_ty[f.value.0 as usize]) {
                    self.collect_wrapper_targets(arena, f.value, sum, sc, st, through, roots);
                }
            },
            Expr::ArrayLit(es) => for &e in es {
                if self.is_writable_field(self.expr_ty[e.0 as usize]) {
                    self.collect_wrapper_targets(arena, e, sum, sc, st, through, roots);
                }
            },
            Expr::Call { args, .. } if matches!(self.expr_res.get(&id), Some(ExprRes::EnumConstruct(..))) =>
                for a in args {
                    if self.is_writable_field(self.expr_ty[a.value.0 as usize]) {
                        self.collect_wrapper_targets(arena, a.value, sum, sc, st, through, roots);
                    }
                },
            Expr::Slice { base, .. } => {
                let b = Self::store_base(arena, *base);
                if let Some(v) = self.local_root_vid(arena, b, sc) {
                    if self.is_ty(b, |t| matches!(t, Ty::Slice { .. })) {
                        Self::push_direct_borrows(st, v, through);
                        Self::push_target(roots, v);
                    } else { Self::push_target(through, v); }
                } else { self.collect_wrapper_targets(arena, b, sum, sc, st, through, roots); }
            }
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                tail(then_body, through, roots); tail(else_body, through, roots);
                for (_, _, b) in elifs { tail(b, through, roots); }
            }
            Expr::MatchExpr { arms, .. } => for a in arms { tail(&a.body, through, roots); },
            Expr::Coalesce { lhs, rhs } => {
                self.collect_wrapper_targets(arena, *lhs, sum, sc, st, through, roots);
                self.collect_wrapper_targets(arena, *rhs, sum, sc, st, through, roots);
            }
            Expr::Trust { body, .. } => tail(body, through, roots),
            Expr::Catch { inner, arms, .. } => {
                self.collect_wrapper_targets(arena, *inner, sum, sc, st, through, roots);
                for a in arms { tail(&a.body, through, roots); }
            }
            Expr::Lambda { .. } => { self.collect_lambda_wrapper(id, sum, sc, st, through); }
            _ => if let Some(r) = self.local_root_vid(arena, id, sc) {
                Self::push_direct_borrows(st, r, through);
                Self::push_target(roots, r);
            } else {
                let (tgts, _) = self.indirect_store_targets(arena, id, sum, sc, st);
                if !tgts.is_empty() {
                    for v in tgts { Self::push_target(through, v); Self::push_direct_borrows(st, v, through); }
                } else {
                    for v in self.expr_owners(arena, id, sum, sc, st).0 { Self::push_target(through, v); }
                }
            },
        }
    }

    pub(in super::super) fn add_owners_other(st: &mut State, v: VarId, own: &OwnerPair, skip: Option<VarId>) {
        let keep = |o| o != v && Some(o) != skip;
        let has_b = own.0.iter().any(|&o| keep(o));
        let has_a = own.1.iter().any(|&o| o != v);
        if !has_b && !has_a { return; }
        st.independent.remove(&v);
        if has_b {
            if !st.inherited.is_empty() { for &o in &own.0 { if keep(o) { st.inherited.remove(&(v, o)); } } }
            if !st.fields.is_empty() { for &o in &own.0 { if keep(o) { st.fields.remove(&(v, o)); } } }
            let entry = st.borrows.entry(v).or_default();
            for &o in &own.0 { if keep(o) { entry.insert(o); } }
        }
        if has_a {
            let entry = st.arena_borrows.entry(v).or_default();
            for &o in &own.1 { if o != v { entry.insert(o); } }
        }
    }

    pub(in super::super::super) fn retain_wrapper(&self, arena: &Arena, target: ExprId,
        own: &OwnerPair, sum: &SafetySummaries, sc: &SCtx, st: &mut State)
    {
        if own.0.is_empty() && own.1.is_empty() { return; }
        let (mut through, mut roots) = (Vec::new(), Vec::new());
        self.collect_wrapper_targets(arena, target, sum, sc, st, &mut through, &mut roots);
        // Follow stored pointer fields and multi-level addresses, never payload lifetime edges.
        // Collect before retaining so the new source cannot become a destination.
        let mut i = 0;
        while i < through.len() {
            let v = through[i];
            let vty = sc.var_ty(v);
            if vty == NO_TY || self.is_writable_field(vty) {
                let mut had_ptr = false;
                for &(src, _, owner, _) in &st.pointers {
                    if src == v && !st.inherited.contains(&(v, owner)) {
                        Self::push_target(&mut through, owner);
                        had_ptr = true;
                    }
                }
                if !had_ptr && vty != NO_TY
                    && matches!(self.types.get(vty), Ty::Ptr { inner, is_const: false }
                        if matches!(self.types.get(*inner), Ty::Ptr { .. }))
                {
                    Self::push_direct_borrows(st, v, &mut through);
                }
            }
            i += 1;
        }
        for &v in &through { Self::add_owners_other(st, v, own, None); }
        for &r in &roots {
            Self::add_owners_other(st, r, own, None);
            for &o in &own.0 {
                if o != r && !through.contains(&o) { st.inherited.insert((r, o)); }
            }
        }
    }

    // A join can select multiple records. A field selects only the addresses
    // stored at its own offset, never the other borrows of its container.
    pub(in super::super::super) fn store_pointees(&self, arena: &Arena, actual: ExprId,
        root: Option<VarId>, sum: &SafetySummaries, sc: &SCtx, st: &State) -> Vec<VarId>
    {
        let ptr = peel_casts(arena, actual);
        let writable = self.is_ty(ptr, |t| super::super::thread::is_writable_ptr(&self.types, self.mod_meta(), t));
        let mut out = Vec::new();
        let add_index_targets = |out: &mut Vec<VarId>, v: VarId| {
            for o in self.indirect_store_targets(arena, ptr, sum, sc, st).0 {
                if o != v { Self::push_target(out, o); }
            }
        };
        if writable && (self.is_local_expr(ptr) || matches!(arena.get_expr(ptr).0, Expr::Deref(_) | Expr::Index { .. })
            || root.is_none() && matches!(arena.get_expr(ptr).0, Expr::AddrOf(_))) {
            for p in self.pointer_values(arena, ptr, sum, sc, st, false) {
                if root.is_some() || !sc.params.contains_key(&p.0) { Self::push_target(&mut out, p.0); }
            }
            if out.is_empty() {
                if let Some(v) = root {
                    if self.is_local_expr(ptr) { Self::push_direct_borrows(st, v, &mut out); }
                    else if let Expr::Index { base, .. } = *arena.get_expr(ptr).0
                        && self.is_ty(base, |t| matches!(t, Ty::Slice { .. })) {
                        add_index_targets(&mut out, v);
                    }
                } else {
                    for o in self.expr_owners(arena, ptr, sum, sc, st).0 { Self::push_target(&mut out, o); }
                }
            }
            return out;
        }
        if let Some(v) = root {
            if matches!(self.expr_res.get(&ptr), Some(ExprRes::FieldAccess(..)))
                && (self.view_record_ptr(sum, ptr) || writable) {
                let (base, off) = self.pointer_path(arena, ptr);
                if self.is_local_expr(base) && self.is_ty(base, |t| matches!(t, Ty::Struct(_))) {
                    for &(src, k, owner, ref via) in &st.pointers {
                        if src == v && k == off && owner != v && (via.is_none() || writable) {
                            Self::push_target(&mut out, owner);
                        }
                    }
                    if !out.is_empty() || !writable { return out; }
                }
                if writable {
                    for o in self.expr_owners(arena, ptr, sum, sc, st).0 {
                        if o != v && !st.inherited.contains(&(v, o)) { Self::push_target(&mut out, o); }
                    }
                    return out;
                }
            }
            if let Expr::Index { base, .. } = *arena.get_expr(ptr).0
                && self.is_ty(base, |t| matches!(t, Ty::Slice { .. })) {
                add_index_targets(&mut out, v);
            } else if self.is_ty(ptr, |t| matches!(t, Ty::Slice { is_const: false, .. }))
                && self.is_ty(Self::store_base(arena, ptr), |t| matches!(t, Ty::Slice { .. })) {
                Self::push_direct_borrows(st, v, &mut out);
            }
            return out;
        }
        if writable || matches!(arena.get_expr(ptr).0, Expr::Index { .. } | Expr::Deref(_))
            || self.is_ty(ptr, |t| matches!(t, Ty::Slice { is_const: false, .. })) {
            for o in self.expr_owners(arena, ptr, sum, sc, st).0 { Self::push_target(&mut out, o); }
        }
        out
    }
}
