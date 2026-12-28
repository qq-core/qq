//! Track pointer writes and the owners affected by a close.

use super::*;

impl Checker<'_> {
    fn capture_root_name<'a>(&self, arena: &'a Arena, mut id: ExprId) -> Option<&'a str> {
        loop {
            if matches!(self.expr_res.get(&id), Some(ExprRes::Capture(..))) {
                return Some(match arena.get_expr(id).0 {
                    Expr::Ident(n) => n.as_str(),
                    _ => "?",
                });
            }
            match arena.get_expr(id).0 {
                Expr::Field { base, .. }
                | Expr::Index { base, .. }
                | Expr::Deref(base)
                | Expr::AddrOf(base)
                | Expr::Cast { inner: base, .. } => id = *base,
                _ => return None,
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn affect_pointers(
        &mut self,
        arena: &Arena,
        target: ExprId,
        key: u32,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
        close: Option<(ExprId, &str)>,
    ) {
        let mut id = target;
        loop {
            if let Some((cid, kind)) = close
                && matches!(self.expr_res.get(&id), Some(ExprRes::WithField(..)))
                && !self.is_ty(id, |t| matches!(t, Ty::Ptr { .. } | Ty::Iface(_)))
            {
                self.close_with_aliases(arena, target, id, (cid, kind, span), sc, st);
                return;
            }
            if self.is_ty(id, |t| matches!(t, Ty::Ptr { .. } | Ty::Iface(_))) {
                let roots = self.pointer_values(arena, id, sum, sc, st, close.is_none());
                if let Some((cid, kind)) = close {
                    let root = self.extract_var_path(arena, id, sc);
                    let mut suffix = String::new();
                    if id != target {
                        let Some((_, path)) = self.extract_var_path(arena, target, sc) else { return };
                        let Some((_, prefix)) = &root else { return };
                        let Some(rest) = path.strip_prefix(prefix) else { return };
                        suffix.push_str(rest);
                    }
                    let skip = self.pointer_borrower(arena, id, sc);
                    let mut seen = FxSet::default();
                    for (v, _, origin) in roots {
                        if root.as_ref().is_some_and(|p| p.0 == v) {
                            continue;
                        }
                        let elem_ct = origin.is_some() && self.elem_container_owner(v, sc);
                        if (origin.is_none() || elem_ct)
                            && self.reject_container_elem_close(
                                cid,
                                self.expr_ty[id.0 as usize],
                                v,
                                span,
                                sum,
                                sc,
                                kind,
                                elem_ct,
                                elem_ct,
                            )
                        {
                            return;
                        }
                        let mut path = origin.map_or_else(String::new, |p| p.path.clone());
                        path.push_str(&suffix);
                        seen.insert((v, path));
                    }
                    if seen.is_empty()
                        && self.reject_borrowed_elem_close(
                            cid,
                            self.expr_ty[id.0 as usize],
                            &root,
                            st,
                            span,
                            sum,
                            sc,
                            kind,
                        )
                    {
                        return;
                    }
                    if seen.len() > 1 && self.check_close_roots(sc, st, cid, span, seen.iter().map(|r| r.0)) {
                        return;
                    }
                    if seen.is_empty() && !sc.in_trust && self.indirect_slot(arena, id) {
                        self.emit_e123(sc, cid, span, "cannot determine the owner of this cleanup target".into());
                    }
                    for (v, path) in seen {
                        self.close_vid(cid, v, &path, span, sc, st, kind, key, skip);
                    }
                    return;
                }
                for (v, _, _) in roots {
                    self.invalidate_owner(sc, st, v, self.pointer_root(arena, id, sc), key, span);
                }
            }
            if let Expr::Deref(inner) = arena.get_expr(id).0 {
                id = *inner;
                continue;
            }
            let Expr::Field { base, .. } = arena.get_expr(id).0 else { break };
            id = *base;
            if close.is_none() && !matches!(arena.get_expr(id).0, Expr::Field { .. }) && !self.pointer_alias(id, sc, st)
            {
                break;
            }
        }
    }

    pub(in crate::check) fn indirect_slot(&self, arena: &Arena, id: ExprId) -> bool {
        self.is_ty(id, |t| {
            matches!(t, Ty::Iface(_))
                || (matches!(t, Ty::Ptr { .. }) && matches!(arena.get_expr(id).0, Expr::Index { .. }))
        })
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn close_target(
        &mut self,
        arena: &Arena,
        call_id: ExprId,
        target: ExprId,
        span: Span,
        sum: &SafetySummaries,
        sc: &mut SCtx,
        st: &mut State,
        kind: &str,
    ) {
        if let Some(cn) = self.capture_root_name(arena, target) {
            self.emit_e123(sc, call_id, span, format!("cannot close captured variable '{cn}' inside closure"));
            return;
        }
        if self.check_opt_try_place(arena, target, sum, sc, true) {
            return;
        }
        if self.reject_indexed_close(arena, call_id, target, span, sum, sc, st, kind) {
            return;
        }
        let key = call_id.0 | (1 << 30);
        if let Some((vid, path)) = self.extract_var_path(arena, target, sc) {
            let nm = sc.name_of(vid).to_string();
            let tt = self.expr_ty[target.0 as usize];
            let whole = matches!(self.expr_res.get(&target), Some(ExprRes::Local(_)));
            // A field reached through an invalidated pointer has stale storage even
            // when its own type contains no references.
            if !whole
                && let Some(&Invalidation { reported, mutation, .. }) = st.invalidated.get(&vid)
                && self.local_root_vid(arena, target, sc).is_none()
            {
                let msg = Self::invalidation_msg(sc.name_of(reported), Some(format_args!("cleanup of '{nm}{path}'")));
                self.emit_e130(sc, call_id.0, span, msg, mutation, Some((arena, vid)));
                return;
            }
            // Closing a stored alias consumes the pointee, never its table or wrapper.
            if !whole && kind == "close" && self.indirect_slot(arena, target) {
                self.check_cleanup_borrow(arena, sc, st, vid, tt, call_id, span, sum, false);
                self.affect_pointers(arena, target, key, span, sum, sc, st, Some((call_id, kind)));
                return;
            }
            let is_ptr = path.is_empty()
                && tt != NO_TY
                && !sum.is_owning_ty(&self.types, tt)
                && (matches!(self.types.get(tt), Ty::Ptr { .. })
                    || crate::check::safety_arena::has_ext_mut_ptr(&self.types, self.mod_meta(), tt, &mut Vec::new()));
            let owner = if is_ptr && whole && kind == "close" { self.close_pointee(sc, st, vid, tt) } else { None };
            if is_ptr
                && owner.is_none()
                && let Some(bs) = st.borrows.get(&vid)
                && bs.len() > 1
                && self.check_close_roots(sc, st, call_id, span, bs.iter().copied())
            {
                return;
            }
            self.check_cleanup_borrow(arena, sc, st, vid, tt, call_id, span, sum, whole);
            if is_ptr {
                if st.moved.contains(&vid) {
                    self.emit_e123(sc, call_id, span, format!("use of moved owning value '{nm}'"));
                } else if st.closed.contains(&vid) {
                    self.emit_e123(sc, call_id, span, format!("double-{kind} of already-closed variable '{nm}'"));
                }
                if let Some((o, ty)) = owner {
                    self.check_cleanup_borrow(arena, sc, st, o, ty, call_id, span, sum, true);
                    self.close_vid(call_id, o, "", span, sc, st, kind, key, Some(vid));
                    record_invalidation(&mut st.invalidated, vid, o, Some(span), None);
                    return;
                }
                if let Some(bs) = st.borrows.get(&vid).cloned()
                    && !bs.is_empty()
                {
                    for o in bs {
                        let paths = self.close_paths(st, vid, o);
                        if self.reject_container_ptr_close(call_id, tt, o, &paths, span, sum, sc, kind) {
                            return;
                        }
                        if paths.len() > 1 && self.check_close_roots(sc, st, call_id, span, paths.iter().map(|_| o)) {
                            return;
                        }
                        for p in paths {
                            self.close_vid(call_id, o, &p, span, sc, st, kind, key, Some(vid));
                        }
                        if o != vid {
                            record_invalidation(&mut st.invalidated, vid, o, Some(span), None);
                        }
                    }
                    return;
                }
            }
            if !path.is_empty() {
                self.affect_pointers(arena, target, key, span, sum, sc, st, Some((call_id, kind)));
                if !st.intra.is_empty() {
                    self.intra_invalidate_target(arena, target, true, sum, sc, st, span);
                }
                if !st.arena_borrows.is_empty() && self.mutates_storage(arena, target) {
                    self.invalidate_target_arena(arena, sum, sc, st, target, span);
                }
            }
            self.close_vid(call_id, vid, &path, span, sc, st, kind, key, None);
        } else {
            if let Some(gid) = self.global_root(arena, target) {
                return self.invalidate_globals(
                    sc,
                    st,
                    crate::check::safety::globals::global_bit(gid),
                    None,
                    key,
                    span,
                );
            }
            match arena.get_expr(target).0 {
                Expr::AddrOf(inner) | Expr::Deref(inner) | Expr::Try(inner) | Expr::Cast { inner, .. } => {
                    self.close_target(arena, call_id, *inner, span, sum, sc, st, kind)
                }
                Expr::Field { .. } | Expr::Index { .. } => {
                    self.affect_pointers(arena, target, key, span, sum, sc, st, Some((call_id, kind)))
                }
                Expr::StructLit { fields, .. } => {
                    for f in fields {
                        if self.expr_ty[f.value.0 as usize] != NO_TY
                            && contains_mut_ptr(&self.types, self.expr_ty[f.value.0 as usize], &mut Vec::new())
                        {
                            self.close_target(arena, call_id, f.value, span, sum, sc, st, kind);
                        }
                    }
                }
                Expr::ArrayLit(es) => {
                    for &e in es {
                        if self.expr_ty[e.0 as usize] != NO_TY
                            && contains_mut_ptr(&self.types, self.expr_ty[e.0 as usize], &mut Vec::new())
                        {
                            self.close_target(arena, call_id, e, span, sum, sc, st, kind);
                        }
                    }
                }
                Expr::Call { .. }
                | Expr::IfExpr { .. }
                | Expr::MatchExpr { .. }
                | Expr::Trust { .. }
                | Expr::Catch { .. } => {
                    let owners = self.expr_owners(arena, target, sum, sc, st).0;
                    if owners.len() > 1 {
                        self.check_close_roots(sc, st, call_id, span, owners.iter().copied());
                    }
                    for o in owners {
                        self.close_vid(call_id, o, "", span, sc, st, kind, key, None);
                    }
                }
                _ => {}
            }
        }
    }
}
