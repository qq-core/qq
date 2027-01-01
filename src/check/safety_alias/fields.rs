//! Field projections and operand borrows at direct calls.
use super::*;
use super::super::{safety_arena, safety_util};

pub(in super::super) fn std_container_ext_mut_ptr(types: &TypeArena, m: super::super::safety_util::ModMeta<'_>,
    si: &StructInfo, seen: &mut Vec<TyId>) -> Option<bool> {
    let mn = safety_util::std_short_name(m, si.module)?;
    if mn == "map" {
        if matches!(si.name.as_str(), "StrMap" | "U64Map") { return Some(false); }
        if let Some((_, on, args)) = &si.generic_origin && on == "Map" {
            return Some(args.iter().any(|&a| safety_arena::has_ext_mut_ptr(types, m, a, seen)));
        }
    } else if mn == "vec" && let Some((_, on, args)) = &si.generic_origin && on == "VecIntoIter" {
        return Some(args.iter().any(|&a| safety_arena::has_ext_mut_ptr(types, m, a, seen)));
    } else if mn == "map_iter" && let Some((_, on, args)) = &si.generic_origin && on == "MapIntoIter" {
        return Some(args.iter().any(|&a| safety_arena::has_ext_mut_ptr(types, m, a, seen)));
    } else if mn == "box" && let Some((_, on, args)) = &si.generic_origin && on == "Box" {
        return Some(args.iter().any(|&a| safety_arena::has_ext_mut_ptr(types, m, a, seen)));
    }
    None
}

impl From<bool> for Access {
    fn from(mutable: bool) -> Self { if mutable { Self::Exclusive } else { Self::Shared } }
}

impl Checker<'_> {
    // A field or index can consume the address of a place implicitly.
    pub(in super::super) fn addressed_place(&self, arena: &Arena, id: ExprId) -> Option<ExprId> {
        let base = match *arena.get_expr(id).0 {
            Expr::Deref(base) | Expr::Field { base, .. } => base,
            Expr::Index { base, .. } => {
                let bt = self.expr_ty[base.0 as usize];
                if bt == NO_TY { return None; }
                let Ty::Ptr { inner, .. } = *self.types.get(bt) else { return None };
                let et = self.expr_ty[id.0 as usize];
                if inner != et && self.vec_buf_elem(bt).is_none_or(|(_, _, elem)| elem != et) { return None; }
                base
            }
            _ => return None,
        };
        let Expr::AddrOf(place) = *arena.get_expr(self.pointer_source(arena, base)).0 else { return None };
        Some(place)
    }

    // Follow only inline storage. A pointer or slice can lead back to a sibling.
    pub(in super::super) fn inline_root(&self, arena: &Arena, mut id: ExprId) -> ExprId {
        loop {
            match *arena.get_expr(id).0 {
                Expr::Field { base, .. } if self.is_ty(base, |t| matches!(t, Ty::Struct(_))) => id = base,
                Expr::Index { base, .. } if self.is_ty(base, |t| matches!(t, Ty::Array { .. })) => id = base,
                _ => match self.addressed_place(arena, id) {
                    Some(place) => id = place,
                    None => return id,
                },
            }
        }
    }

    pub(in super::super) fn inline_local(&self, arena: &Arena, id: ExprId) -> bool {
        self.is_local_expr(self.inline_root(arena, id))
    }

    pub(super) fn array_dest(&self, id: ExprId, dst: TyId) -> TyId {
        let ty = self.expr_ty[id.0 as usize];
        if self.is_ty(id, |t| matches!(t, Ty::Array { .. }))
            || (ty != NO_TY && self.vec_buf_elem(ty).is_some()) { dst } else { NO_TY }
    }

    pub(super) fn element_mutable(&self, id: ExprId, dest: TyId) -> bool {
        let ty = if dest == NO_TY { self.expr_ty[id.0 as usize] } else { dest };
        if ty == NO_TY || !contains_mut_ptr(&self.types, ty, &mut Vec::new()) { return false; }
        // A vector copied from an immutable slice owns its buffer. Only the
        // elements can carry mutable access back to the source.
        if let Some(fid) = self.free_call(id) && let Some((sid, false, elem)) = self.vec_buf_elem(ty) {
            let f = &self.fns[fid.0 as usize];
            if f.ret == ty && f.module == self.types.structs[sid.0 as usize].module
                && let [(_, arg, _)] = f.params.as_slice()
                && matches!(self.types.get(*arg), Ty::Slice { is_const: true, inner } if *inner == elem) {
                return safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(), elem, &mut Vec::new());
            }
        }
        true
    }

    // A named array can move or lend a slice. Its stored borrows keep their own keys.
    pub(super) fn push_typed_borrows(&self, (arena, sum, st): Inputs<'_>, sc: &SCtx,
        (id, dest): (ExprId, TyId), mutable: bool, out: &mut Vec<PlaceBorrow>) {
        let view = self.borrow_view(id, dest);
        let transfer = dest != NO_TY && !view && self.is_local_expr(id)
            && sum.is_move_expr(&self.types, &self.expr_ty, id);
        let start = out.len();
        self.push_arg_borrows(arena, id, mutable || transfer, sum, sc, st, out);
        if view || transfer && out.len() == start { self.push_keys(arena, id, mutable || transfer, sc, st, out); }
        if transfer && let Some(root) = out.get_mut(start) { root.3 = Access::Transfer; }
    }

    // Taking &place gives access to the place itself plus any transitive borrows held in its value.
    // Mutable pointers grant exclusive access to transitive owners only when the pointee type holds
    // an external mutable pointer/slice; `const *` is deeply const (except interior-mutable Cells).
    fn push_address(&self, (arena, sum, st): Inputs<'_>, sc: &SCtx, id: ExprId,
        mutable: bool, out: &mut Vec<PlaceBorrow>) {
        self.push_keys(arena, id, mutable, sc, st, out);
        if let Expr::Index { base, .. } = *arena.get_expr(id).0
            && self.is_ty(base, |t| matches!(t, Ty::Bytes | Ty::Slice { .. }))
        {
            let via = match self.expr_res.get(&base) {
                Some(ExprRes::Local(n)) => sc.lookup(n).map(|v| format!("#{v}")),
                _ => None,
            };
            let acc: Access = mutable.into();
            for o in self.expr_owners(arena, base, sum, sc, st).0 {
                out.push((super::super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                    via.clone().unwrap_or_default(), acc));
            }
            let mut gs = FxSet::default();
            self.expr_globals(arena, base, sc, st, &mut gs);
            for g in gs {
                let (k, nm) = self.glob_alias_entry(g);
                out.push((k, nm, via.clone().unwrap_or_default(), acc));
            }
            return;
        }
        let ty = self.expr_ty[id.0 as usize];
        if ty == NO_TY || !safety_util::is_escape_ty(&self.types, ty, &mut Vec::new()) { return; }
        let trans_mut = mutable && safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(), ty, &mut Vec::new());
        let mut cur = id;
        while let Expr::Field { base, .. } | Expr::Index { base, .. } | Expr::Deref(base)
            | Expr::Cast { inner: base, .. } | Expr::Try(base) = *arena.get_expr(cur).0
        {
            cur = base;
        }
        let mut bs = FxSet::default();
        let mut inh = FxSet::default();
        let mut gs = FxSet::default();
        match self.expr_res.get(&cur) {
            Some(ExprRes::Local(_) | ExprRes::SelfField(..) | ExprRes::WithField(..)) => {
                let vid = match self.expr_res.get(&cur) {
                    Some(ExprRes::Local(n)) => sc.lookup(n),
                    Some(ExprRes::SelfField(..)) => sc.self_vid,
                    Some(ExprRes::WithField(wn, ..)) =>
                        sc.with_roots.get(wn).and_then(|w| w.vid).or_else(|| sc.lookup(wn)),
                    _ => None,
                };
                if let Some(v) = vid {
                    if let Some(os) = st.borrows.get(&v) {
                        for &o in os {
                            bs.insert(o);
                            if st.inherited.contains(&(v, o)) { inh.insert(o); }
                        }
                    }
                    if let Some(gl) = st.glob_alias.get(&v) { gs.extend(gl.iter().copied()); }
                }
            }
            Some(ExprRes::Global(_) | ExprRes::Capture(..)) => {}
            _ => {
                bs.extend(self.expr_owners(arena, cur, sum, sc, st).0);
                self.expr_globals(arena, cur, sc, st, &mut gs);
            }
        }
        for o in bs {
            out.push((super::super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                String::new(), (trans_mut && !inh.contains(&o)).into()));
        }
        for g in gs { let (k, nm) = self.glob_alias_entry(g); out.push((k, nm, String::new(), trans_mut.into())); }
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn push_arg_borrows(&self, arena: &Arena, arg: ExprId, is_mut: bool,
        sum: &SafetySummaries, sc: &SCtx, st: &State, out: &mut Vec<PlaceBorrow>) {
        let is_boxed_iface = self.expr_iface_box.contains_key(&arg)
            || self.is_ty(arg, |t| matches!(t, Ty::Iface(_) | Ty::Closure { .. }));
        let eff_mut = is_mut || is_boxed_iface;
        let push_elem = |e: ExprId, dst: TyId, mdst: TyId, out: &mut Vec<PlaceBorrow>| {
            let mutable = eff_mut || self.element_mutable(e, mdst);
            self.push_typed_borrows((arena, sum, st), sc, (e, dst), mutable, out);
        };
        match arena.get_expr(arg).0 {
            Expr::AddrOf(inner) => return self.push_address((arena, sum, st), sc, *inner, eff_mut, out),
            Expr::Slice { base, .. } if self.is_ty(*base, |t| matches!(t, Ty::Slice { .. } | Ty::Bytes)) =>
                return self.push_arg_borrows(arena, *base, eff_mut, sum, sc, st, out),
            Expr::Field { base, name } if name == "ptr" => {
                let bt = self.expr_ty[base.0 as usize];
                let array = self.is_ty(*base, |t| matches!(t, Ty::Array { .. }));
                let keyed = match self.expr_res.get(base) {
                    Some(ExprRes::SelfField(..) | ExprRes::Global(..)) =>
                        array || bt != NO_TY && self.vec_buf_elem(bt).is_some(),
                    Some(ExprRes::Local(_)) => false,
                    // Borrow the entire projected array, including every indexed element.
                    _ => array && matches!(self.expr_res.get(&arg), Some(ExprRes::SlicePtr))
                        && self.inline_local(arena, *base) && !self.is_escape_expr_ty(*base),
                };
                if keyed { return self.push_keys(arena, *base, eff_mut, sc, st, out); }
            }
            Expr::Cast { inner, .. } => {
                let dst = self.expr_ty[arg.0 as usize];
                if self.borrow_view(*inner, dst) {
                    self.push_typed_borrows((arena, sum, st), sc, (*inner, dst), eff_mut, out);
                } else if self.is_escape_expr_ty(arg) {
                    self.push_arg_borrows(arena, *inner, eff_mut, sum, sc, st, out);
                }
                return;
            }
            Expr::StructLit { fields, .. } => {
                // Moving a record copies its strings. Their bytes still conflict with writers.
                let shared = eff_mut && !is_boxed_iface && sum.is_move_expr(&self.types, &self.expr_ty, arg)
                    && self.stored_record(sum, self.expr_ty[arg.0 as usize]);
                for (i, f) in fields.iter().enumerate() {
                    if shared && self.expr_ty[f.value.0 as usize] == self.types.str_ && self.is_local_expr(f.value) {
                        self.push_arg_borrows(arena, f.value, false, sum, sc, st, out);
                    } else {
                        let ft = self.struct_field_type(arg, i, f);
                        push_elem(f.value, self.array_dest(f.value, ft), ft, out);
                    }
                }
                return;
            }
            Expr::ArrayLit(es) => {
                let et = self.array_element_type(arg);
                for &e in es { push_elem(e, self.array_dest(e, et), et, out); }
                return;
            }
            Expr::Call { args, .. } if matches!(self.expr_res.get(&arg), Some(ExprRes::EnumConstruct(..))) => {
                for a in args { push_elem(a.value, NO_TY, NO_TY, out); }
                return;
            }
            _ => {}
        }
        let t = self.expr_ty[arg.0 as usize];
        if t == NO_TY || !safety_util::is_escape_ty(&self.types, t, &mut Vec::new()) { return; }
        let is_clos = matches!(self.types.get(t), Ty::Closure { .. });
        let mut_t = eff_mut || matches!(self.types.get(t), Ty::Iface(_) | Ty::Closure { .. });
        if is_clos && matches!(arena.get_expr(arg).0, Expr::Lambda { .. }) {
            let (mut_b, _) = self.closure_mut_owners(arg, sum, sc, st);
            for o in self.expr_owners(arena, arg, sum, sc, st).0 {
                out.push((super::super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                    String::new(), mut_b.contains(&o).into()));
            }
            return;
        }
        if let Expr::Ident(n) = arena.get_expr(arg).0 && self.is_local_expr(arg) && let Some(vid) = sc.lookup(n) {
            out.push((format!("#{vid}"), n.clone(), String::new(), mut_t.into()));
            if let Some(bs) = st.borrows.get(&vid) {
                for &o in bs {
                    let m = mut_t && !(is_clos && st.inherited.contains(&(vid, o)));
                    out.push((super::super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                        String::new(), m.into()));
                }
            }
            if let Some(gs) = st.glob_alias.get(&vid) {
                for &g in gs { let (k, nm) = self.glob_alias_entry(g); out.push((k, nm, String::new(), mut_t.into())); }
            }
        } else {
            for o in self.expr_owners(arena, arg, sum, sc, st).0 {
                out.push((super::super::safety::globals::owner_key(o), sc.name_of(o).to_string(),
                    String::new(), mut_t.into()));
            }
            let mut gs = FxSet::default();
            self.expr_globals(arena, arg, sc, st, &mut gs);
            for g in gs { let (k, nm) = self.glob_alias_entry(g); out.push((k, nm, String::new(), mut_t.into())); }
        }
        self.push_ptr_field_borrows((arena, sum, st), arg, mut_t, sc, out);
    }

    // The receiver stays exclusive. Its stored views can only read their backing data.
    // Check the whole local because the borrow list includes its sibling fields.
    pub(super) fn shared_backing(&self, a: &Arena, sum: &SafetySummaries, mut id: ExprId) -> bool {
        while let Expr::Field { base, .. } = *a.get_expr(id).0 { id = base; }
        // shortcut: match the 32-node isolation limit until larger records need a cached type summary.
        self.is_local_expr(id) && self.is_ty(id, |t| matches!(t, Ty::Struct(_)))
            && !safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(),
                self.expr_ty[id.0 as usize], &mut Vec::new())
            && self.view_storage(sum, self.expr_ty[id.0 as usize], &mut 32, false)
    }

    // A returned address can select owned storage. A borrowed slice can itself contain pointers,
    // so only follow owned fields and immutable strings when narrowing a write.
    fn view_storage(&self, sum: &SafetySummaries, ty: TyId, budget: &mut u8, write: bool) -> bool {
        if ty == NO_TY || *budget == 0 { return false; }
        *budget -= 1;
        match *self.types.get(ty) {
            // A bare function has no captured storage. Keep the returned-address check unchanged.
            Ty::FnPtr { .. } => !write,
            Ty::Int { .. } | Ty::Float { .. } | Ty::Bool | Ty::Str => true,
            Ty::Struct(sid) => {
                if let Some((_, _, elem)) = self.vec_buf_elem(ty) {
                    return (!write && self.shared_views(sum, elem)) || self.view_storage(sum, elem, budget, write);
                }
                let si = &self.types.structs[sid.0 as usize];
                if let Some(mn) = safety_util::std_short_name(self.mod_meta(), si.module) {
                    if mn == "map" {
                        if matches!(si.name.as_str(), "StrMap" | "U64Map") { return true; }
                        if let Some((_, on, args)) = &si.generic_origin && on == "Map" {
                            return args.iter().all(|&a| self.view_storage(sum, a, budget, write));
                        }
                    } else if mn == "vec" && let Some((_, on, args)) = &si.generic_origin && on == "VecIntoIter" {
                        return args.iter().all(|&a| self.view_storage(sum, a, budget, write));
                    } else if mn == "map_iter" {
                        if si.name == "StrMapIter" { return true; }
                        if let Some((_, on, args)) = &si.generic_origin
                            && matches!(on.as_str(), "MapIter" | "MapRefIter" | "MapIntoIter") {
                            return args.iter().all(|&a| self.view_storage(sum, a, budget, write));
                        }
                    }
                }
                si.fields.iter().all(|f| self.view_storage(sum, f.ty, budget, write))
            }
            _ => !write && self.immutable_view(ty),
        }
    }

    fn stored_record(&self, sum: &SafetySummaries, ty: TyId) -> bool {
        ty != NO_TY && matches!(self.types.get(ty), Ty::Struct(sid) if !sum.has_ar[sid.0 as usize])
            && self.view_storage(sum, ty, &mut 32, true)
    }

    pub(in super::super) fn row_storage(&self, sum: &SafetySummaries, id: ExprId) -> bool {
        self.is_ty(id, |ty| matches!(ty, Ty::Ptr { inner, is_const: false }
            if matches!(self.types.get(*inner), Ty::Int { .. } | Ty::Float { .. } | Ty::Bool)
                || self.stored_record(sum, *inner)))
    }

    pub(in super::super) fn writes_view_storage(&self, sum: &SafetySummaries, st: &State, arg: ExprId) -> bool {
        !st.inherited.is_empty() && self.is_local_expr(arg) && self.row_storage(sum, arg)
    }

    pub(in super::super) fn returned_storage(&self, a: &Arena, sum: &SafetySummaries,
        id: ExprId, sc: &SCtx) -> Option<VarId> {
        let &ExprRes::MethodCall { recv, func } = self.expr_res.get(&id)? else { return None };
        let i = func.0 as usize;
        if sum.fn_ret_borrows[i] != 1 || sum.fn_ret_arena[i] != 0
            || !self.is_ty(id, |t| matches!(t, Ty::Ptr { is_const: false, .. } | Ty::Slice { is_const: false, .. })) {
            return None;
        }
        let root = self.place_root(a, recv, sc, true)?;
        self.stored_record(sum, self.expr_ty[recv.0 as usize]).then_some(root)
    }
}
