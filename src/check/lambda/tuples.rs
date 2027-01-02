use super::*;
use crate::check::fx::{BindingKind, FxSet};
use crate::check::safety_state::SCtx;

impl Checker<'_> {
    // Forward references can change the size after interning. Check the resolved use, including cache hits.
    pub(in crate::check) fn checked_inline(&mut self, ty: TyId, span: Span, report: bool) -> TyId {
        if !report || self.types.layout(ty).size <= MAX_TYPE_BYTES { return ty; }
        self.inline_limit_error(span, self.types.is_opt(ty));
        self.types.error
    }

    pub(in crate::check) fn inline_limit_error(&mut self, span: Span, optional: bool) {
        let msg = if optional { "optional exceeds maximum size of 1 GiB" }
            else { "inline record exceeds maximum size of 1 GiB" };
        self.diags.error("E117", span, msg);
    }

    pub(in crate::check) fn checked_opt(&mut self, inner: TyId, span: Span, report: bool) -> TyId {
        let ty = self.types.opt(inner);
        self.checked_inline(ty, span, report)
    }

    pub(in crate::check) fn checked_tuple(&mut self, elems: &[TyId], span: Span, report: bool) -> TyId {
        let ty = self.intern_tuple(elems, span);
        self.checked_inline(ty, span, report)
    }

    pub(in crate::check) fn intern_tuple(&mut self, elems: &[TyId], span: Span) -> TyId {
        let sid = if let Some(&id) = self.tuple_map.get(elems) {
            id
        } else {
            let mut name = String::from("__tup");
            for &e in elems {
                name.push('$');
                name.push_str(&e.0.to_string());
            }
            let id = self.push_struct_shell(0, name, false, None, span);
            self.types.structs[id.0 as usize].fields = elems
                .iter()
                .enumerate()
                .map(|(i, &ty)| StructFieldInfo { name: format!("_{i}"), ty, offset: 0 })
                .collect();
            self.tuple_map.insert(elems.to_vec(), id);
            id
        };
        self.layout_inline_record(sid)
    }

    // A forward-declared element can change layout while retaining its type ID.
    pub(in crate::check) fn layout_inline_record(&mut self, sid: StructId) -> TyId {
        let mut layout = Layout { size: 0, align: 1 };
        for i in 0..self.types.structs[sid.0 as usize].fields.len() {
            let ty = self.types.structs[sid.0 as usize].fields[i].ty;
            let offset = layout.push_field(self.types.layout(ty));
            self.types.structs[sid.0 as usize].fields[i].offset = offset;
        }
        self.types.structs[sid.0 as usize].layout = layout.padded();
        self.types.intern(Ty::Struct(sid))
    }

    pub(in crate::check) fn tuple_sid(&self, ty: TyId) -> Option<StructId> {
        let Ty::Struct(sid) = *self.types.get(ty) else { return None };
        self.types.structs[sid.0 as usize].name.starts_with("__tup$").then_some(sid)
    }

    pub(in crate::check) fn check_unpack(
        &mut self,
        arena: &Arena,
        ctx: &mut FnCtx,
        names: &[String],
        value: ExprId,
        shadow: bool,
        span: Span,
    ) {
        // A lowered iterator also introduces fresh tuple bindings from a plain value.
        let vt = if shadow && matches!(arena.get_expr(value).0, Expr::IfExpr { .. }) {
            self.check_let_else(arena, ctx, value)
        } else {
            self.check_expr(arena, ctx, value, None)
        };
        let fields = self.tuple_sid(vt).map_or(&[][..], |sid| self.types.structs[sid.0 as usize].fields.as_slice());
        let (values, bindings) = (fields.len(), names.len());
        if ctx.report && values != bindings && vt != self.types.error {
            let msg = if values == 0 {
                let hint = match *self.types.get(vt) {
                    Ty::Void => "Remove the bindings or return a tuple",
                    Ty::Opt(inner) if self.tuple_sid(inner).is_some() => {
                        "Handle 'none' in the binding, as in 'a, b = value else: return'"
                    }
                    _ => "Use a single binding",
                };
                format!("cannot unpack non-tuple type '{}'. {hint}", self.diagnostic_type(vt))
            } else {
                let hint = if values > bindings { "Use '_' for each unused value" } else { "Remove extra bindings" };
                format!("tuple has {values} values but {bindings} bindings. {hint}")
            };
            self.diags.error("E116", span, msg);
        }
        for (i, nm) in names.iter().enumerate() {
            if nm == "_" {
                continue;
            }
            let ft = fields.get(i).map_or(self.types.error, |f| f.ty);
            let binding = if shadow {
                None
            } else {
                ctx.local(nm)
                    .or_else(|| ctx.captures.iter().find(|b| b.2 == BindingKind::Receiver && b.0.as_ref() == nm))
            };
            if let Some(&(_, prev, kind)) = binding {
                if values != bindings {
                    continue;
                }
                self.callback_write(ctx, kind, prev);
                if ctx.report {
                    self.fn_values.retire(kind);
                }
                if ctx.report && kind.immutable() && ft != self.types.error {
                    self.diags.error("E116", span, format!("cannot assign to immutable binding '{nm}'"));
                }
                if kind == BindingKind::Receiver {
                    continue;
                }
                if ctx.report && prev != self.types.error && ft != self.types.error && !self.types.can_widen(ft, prev) {
                    if !kind.immutable() && self.is_owner_view(ft, prev) {
                        self.diags.error(
                            "E116",
                            span,
                            format!("cannot unpack an owner into view '{nm}' (bind the owner first)"),
                        );
                    } else {
                        self.diags.error(
                            "E116",
                            span,
                            format!(
                                "type mismatch unpacking '{nm}': expected '{}', got '{}'",
                                self.diagnostic_type(prev),
                                self.diagnostic_type(ft)
                            ),
                        );
                    }
                } else if ctx.report
                    && !kind.immutable()
                    && matches!(self.types.get(ft), Ty::Array { .. })
                    && self.types.is_slice_like(self.types.unwrap_opts(prev))
                {
                    self.diags.error(
                        "E116",
                        span,
                        format!("cannot unpack an array into view '{nm}' (bind the array first)"),
                    );
                }
            } else {
                ctx.define(nm, ft);
            }
        }
    }

    pub(in crate::check) fn self_intra_rebind(
        &self,
        arena: &Arena,
        v: crate::check::safety_state::VarId,
        value: ExprId,
        sum: &crate::check::safety_sum::SafetySummaries,
        sc: &SCtx,
        st: &mut crate::check::safety_state::State,
    ) -> bool {
        if st.intra.is_empty() {
            return false;
        }
        self.intra_record_local(arena, u32::MAX, value, sum, sc, st);
        st.intra.remove(&u32::MAX).is_some_and(|ib| ib.locals.iter().any(|l| l.own == v))
    }

    // Match the key assigned to a fresh unpack binding. Captures also use the high bit.
    pub(in crate::check) const UNPACK_SLOT: u32 = 1 << 31;

    pub(in crate::check) fn unpack_declaration(
        &self, arena: &Arena, id: u32, slot: u32, name: &str,
    ) -> Option<(TyId, Span)> {
        let (Stmt::Unpack { names, value, .. }, site) = arena.stmts.get(id as usize)? else { return None };
        let i = (slot ^ Self::UNPACK_SLOT) as usize;
        if names.get(i)? != name || site.end <= site.start { return None; }
        let ty = *self.expr_ty.get(value.0 as usize)?;
        if ty == NO_TY { return None; }
        let Ty::Struct(sid) = *self.types.get(ty) else { return None };
        let fields = &self.types.structs[sid.0 as usize].fields;
        if fields.len() != names.len() { return None; }
        Some((fields[i].ty, *site))
    }

    #[allow(clippy::too_many_arguments)]
    pub(in crate::check) fn safety_unpack(
        &mut self,
        arena: &Arena,
        sid: StmtId,
        names: &[String],
        value: ExprId,
        shadow: bool,
        span: Span,
        sum: &crate::check::safety_sum::SafetySummaries,
        sc: &mut SCtx,
        st: &mut crate::check::safety_state::State,
    ) {
        let pa = self.is_param_alias_expr(arena, value, sum, sc, st);
        if names.iter().any(|n| n != "_") {
            self.check_temp_owner_view(arena, value, self.expr_ty[value.0 as usize], sum, sc);
        }
        let esc = self.safety_expr(arena, value, sum, sc, st, crate::check::safety_state::Dest::Move);
        let vt = self.expr_ty[value.0 as usize];
        let tuple = match *self.types.get(vt) {
            Ty::Struct(id) => Some(id),
            _ => None,
        };
        // Tuple components are evaluated before any destination changes.
        let fields = match arena.get_expr(value).0 {
            Expr::StructLit { ty: Some(TypeExpr::Tuple(_)), fields } if fields.len() == names.len() => Some(fields),
            _ => None,
        };
        let shared = fields.is_none().then(|| self.expr_owners(arena, value, sum, sc, st));
        let mut replaced = Vec::new();
        let mut frozen = Vec::new();
        if !shadow
            && let Some(items) = fields
            && self.is_escape_expr_ty(value)
            && names.iter().any(|n| n != "_" && sc.lookup(n).is_some())
        {
            frozen.extend(items.iter().map(|f| self.expr_owners(arena, f.value, sum, sc, st)));
        }
        let rebind_literal = !frozen.is_empty();
        for (i, nm) in names.iter().enumerate() {
            let ft = tuple.and_then(|t| self.types.structs[t.0 as usize].fields.get(i)).map_or(NO_TY, |f| f.ty);
            let key = crate::check::implicit::Binding::Local(sid, i);
            if nm == "_" {
                if ft != NO_TY && sum.is_owning_ty(&self.types, ft) {
                    if self.closes_borrow(sum, ft) {
                        let item = fields.map_or(value, |fs| fs[i].value);
                        let own = self.expr_owners(arena, item, sum, sc, st);
                        self.check_live_borrow(sc, st, item, span, own.0.into_iter());
                    }
                    self.drop_ignored(arena, sc, st, sum, key, ft, span);
                }
                continue;
            }
            let f_esc = ft != NO_TY && crate::check::safety_util::is_escape_ty(&self.types, ft, &mut Vec::new());
            let (vid, is_rebind) = if !shadow && let Some(vid) = sc.lookup(nm) {
                self.check_managed_rebind(sc, st, (vid, nm), (value, span), true);
                self.drop_local(arena, sc, st, sum, vid, Some(key));
                replaced.push((vid, ft));
                (vid, true)
            } else {
                let vid = sc.def_var((Self::UNPACK_SLOT | i as u32, sid.0), nm);
                self.track_local(sc, st, sum, key, vid, ft, span, true);
                (vid, false)
            };
            if ft != NO_TY {
                self.check_chan_send(ft, span, sc);
            }
            let src = fields.map_or(value, |items| items[i].value);
            let owners = if !f_esc {
                Default::default()
            } else if let Some(owners) = frozen.get_mut(i) {
                std::mem::take(owners)
            } else if let Some(owners) = &shared {
                owners.clone()
            } else {
                self.expr_owners(arena, src, sum, sc, st)
            };
            if is_rebind
                && ft != NO_TY
                && sum.is_owning_ty(&self.types, ft)
                && (owners.0.contains(&vid)
                    || owners.1.contains(&vid)
                    || self.self_intra_rebind(arena, vid, src, sum, sc, st))
            {
                self.emit_e130(
                    sc,
                    src.0,
                    span,
                    crate::check::implicit::REPLACEMENT_BORROW.into(),
                    None,
                    None,
                );
            }
            st.bind(vid, esc && f_esc, pa && f_esc, owners);
            if f_esc {
                if rebind_literal {
                    self.note_const_view(vid, self.expr_ty[src.0 as usize], st);
                    if !self.globals.is_empty()
                        && !self.is_ty(src, |t| matches!(t, Ty::Bool | Ty::Int { .. } | Ty::Float { .. }))
                    {
                        let mut gs = FxSet::default();
                        self.expr_globals(arena, src, sc, st, &mut gs);
                        if !gs.is_empty() {
                            st.glob_alias.insert(vid, gs);
                            self.sync_glob_alias(vid, st);
                        }
                    }
                } else {
                    self.bind_globals(arena, vid, src, sum, sc, st);
                }
            }
        }
        // A later binding can itself borrow the old destination.
        for (vid, ft) in replaced {
            self.invalidate_owner(sc, st, vid, Some(vid), value.0 | (1 << 30), span);
            if !st.arena_borrows.is_empty() && ft != NO_TY && sum.is_owning_ty(&self.types, ft) {
                self.invalidate_arena_owner(st, vid, Some(vid), Some(span));
            }
        }
    }
}
