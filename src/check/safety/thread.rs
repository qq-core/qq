//! E134 at SDK boundaries. Send also informs cleanup and does not imply shared access.
mod shared;
pub(in crate::check) use shared::append_send_field;
pub(in crate::check) use super::super::safety_util::sdk_types::{
    box_elem, cell_generic_elem, has_interior_mut, is_cell_mod, is_cell_struct,
    is_interior_mut_struct, is_no_sync_struct, is_sync_cell_struct, is_uninit_struct,
};

use super::*;

pub(in super::super) fn is_view_free_ty(types: &TypeArena, m: ModMeta<'_>, ty: TyId, seen: &mut Vec<TyId>) -> bool {
    if ty == NO_TY || seen.contains(&ty) { return true; }
    seen.push(ty);
    match *types.get(ty) {
        Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes | Ty::Iface(_) | Ty::Str | Ty::Closure { .. } => false,
        Ty::Opt(i) | Ty::Array { inner: i, .. } => is_view_free_ty(types, m, i, seen),
        Ty::Struct(sid) => {
            if types.erased_signature(ty).is_some() { return true; }
            if let Some((_, _, et)) = vec_buf_elem_with(types, ty, |i| &m[i].name, |i| m[i].is_std) { return is_view_free_ty(types, m, et, seen); }
            if let Some(et) = box_elem(types, m, ty) { return is_view_free_ty(types, m, et, seen); }
            if let Some((_, args)) = send_container_args(types, m, ty) { return args.iter().all(|&et| is_view_free_ty(types, m, et, seen)); }
            let s = &types.structs[sid.0 as usize];
            if let Some(mn) = std_short_name(m, s.module) {
                if mn == "map" && s.name == "U64Map" || mn == "mem" && s.name == "Arena" { return true; }
                if mn == "map" && s.name == "StrMap" { return false; }
                if let Some((om, on, args)) = &s.generic_origin && std_short_name(m, *om) == Some("map") && on == "Map" {
                    return args.iter().all(|&et| is_view_free_ty(types, m, et, seen));
                }
            }
            s.fields.iter().all(|f| is_view_free_ty(types, m, f.ty, seen))
        }
        Ty::Enum(eid) => types.enums[eid.0 as usize].variants.iter().all(|v| v.fields.iter().all(|(_, ft, _)| is_view_free_ty(types, m, *ft, seen))),
        _ => true,
    }
}

pub(in crate::check) fn send_capture(types: &TypeArena, m: ModMeta<'_>, ty: TyId, owner: &str, name: &str, require_field: bool) -> Option<String> {
    let Ty::Struct(sid) = *types.get(ty) else { return None };
    if types.owned_invoke(sid).is_none() || types.erased_signature(ty).is_some() { return None; }
    let field = types.structs[sid.0 as usize].fields.iter().find(|f| !is_send_ty(types, m, f.ty, &mut Vec::new()))?;
    let mut msg = format!("'{owner}.{name}' requires a Send closure, capture '{}' has type '{}'",
        field.name, crate::check::owned::diagnostic_type(types, field.ty));
    (append_send_field(types, m, field.ty, &mut msg) || !require_field).then_some(msg)
}

// Scope.spawn and pool_spawn discard the result on the worker. A free
// spawn transfers the result to a Future, which has its own Send check.
pub(in super::super) fn worker_cleanup_uses_state(
    types: &TypeArena, fns: &[FnSig], drops: &super::super::destruction::Destructors,
    name: &str, method: bool, ty: TyId,
) -> bool {
    if !matches!((name, method), ("spawn", true) | ("pool_spawn", false)) || ty == NO_TY { return false; }
    let Ty::Struct(sid) = *types.get(ty) else { return false };
    let Some(invoke) = types.owned_invoke(sid) else { return false };
    let Some(close) = drops.call(fns[invoke.0 as usize].ret) else { return false };
    fns[close.0 as usize].effective_effects().0 & Effects::STATE.0 != 0
}

// A pointer can carry any compatible function value, including one with fewer errors.
pub(in super::super) fn stateful_fnptr_target<'a>(
    types: &TypeArena, ty: TyId, fns: &[FnSig], targets: &FxMap<FnId, FnId>,
    mut values: impl Iterator<Item = &'a ExprRes>,
) -> bool {
    let slot = types.get(ty);
    let Ty::FnPtr { params, ret, .. } = slot else { return false };
    values.any(|r| {
        let ExprRes::FnVal(fid) = r else { return false };
        let source = targets.get(fid).unwrap_or(fid);
        let f = &fns[source.0 as usize];
        f.effective_effects().0 & Effects::STATE.0 != 0 && f.recv.is_none() && f.ret == *ret
            && f.params.len() == params.len() && f.fits_callback_errors(slot)
            && f.params.iter().zip(params).all(|((_, t, _), p)| types.fn_param_accepts(*t, *p))
    })
}

impl Checker<'_> {
    pub(in super::super) fn check_binding_send(&mut self, arena: &Arena, value: Option<ExprId>, ty: TyId, span: Span, sc: &mut SCtx) {
        // Try and catch bind the successful value. Calls and record literals already checked that payload.
        if let Some(mut id) = value {
            while let Expr::Try(inner) | Expr::Catch { inner, .. } = arena.get_expr(id).0 { id = *inner; }
            if matches!(arena.get_expr(id).0, Expr::Call { .. } | Expr::StructLit { .. }) {
                let from = self.expr_ty[id.0 as usize];
                if from == ty || from != NO_TY && ty != NO_TY && self.types.unwrap_opts(from) == self.types.unwrap_opts(ty) { return; }
            }
        }
        self.check_chan_send(ty, span, sc);
    }

    fn fnptr_uses_state(&self, ty: TyId) -> bool {
        !self.globals.is_empty() && stateful_fnptr_target(
            &self.types, ty, &self.fns, &self.fn_values.callback_targets, self.expr_res.values(),
        )
    }

    fn close_uses_state(&self, ty: TyId) -> bool {
        if self.globals.is_empty() || ty == NO_TY { return false; }
        let (direct, origin, module, name) = match *self.types.get(ty) {
            Ty::Struct(id) => {
                let s = &self.types.structs[id.0 as usize];
                (self.method_map[id.0 as usize].get("close"), &s.generic_origin, s.module, &s.name)
            }
            Ty::Enum(id) => {
                let e = &self.types.enums[id.0 as usize];
                (self.enum_method_map.get(&(id, "close".into())), &e.generic_origin, e.module, &e.name)
            }
            _ => return false,
        };
        if let Some(&fid) = direct {
            let s = &self.fns[fid.0 as usize];
            return s.params.is_empty() && (s.effective_effects().0 & Effects::STATE.0) != 0;
        }
        let (mi, nm) = origin.as_ref().map_or((module, name), |(mi, nm, _)| (*mi, nm));
        self.generic_methods.get(&(mi, nm.clone(), "close".into()))
            .is_some_and(|f| f.params.is_empty() && f.effects.iter().any(|e| e == "state"))
    }

    fn par_worker_state_error(&self, sig: &FnSig, owner: &str, name: &str,
        call: Option<(ExprId, &[CallArg])>) -> Option<String> {
        if self.globals.is_empty() || !matches!(name, "go" | "go_void" | "pool_submit" | "for_each" | "map" | "map_owned" | "reduce" | "join" | "join2") {
            return None;
        }
        let bad = if let Some((cid, args)) = call {
            let ord = self.call_arg_order.get(&cid);
            args.iter().enumerate().any(|(ai, a)| {
                let pi = ord.and_then(|o| o.get(ai).copied()).unwrap_or(ai);
                let Some(&(_, pt, _)) = sig.params.get(pi) else { return false };
                if !matches!(self.types.get(pt), Ty::FnPtr { .. }) { return false; }
                match self.expr_res.get(&a.value) {
                    Some(&ExprRes::FnVal(fid)) => (self.fns[fid.0 as usize].effective_effects().0 & Effects::STATE.0) != 0,
                    _ => self.fnptr_uses_state(pt),
                }
            })
        } else {
            sig.params.iter().any(|&(_, pt, _)| matches!(self.types.get(pt), Ty::FnPtr { .. }) && self.fnptr_uses_state(pt))
        };
        bad.then(|| format!("'{owner}.{name}' worker cannot access mutable global state ('uses state') across threads"))
    }

    pub(in super::super) fn check_par_call_send(&mut self, func: FnId, call: Option<(ExprId, &[CallArg])>, span: Span, sc: &mut SCtx) {
        if sc.in_trust || sc.fn_has_mem || sc.skip_send { return; }
        let sig = &self.fns[func.0 as usize];
        let mm = self.mod_meta();
        if !is_par_mod(mm, sig.module) { return; }
        let name = sig.name.split('$').next().unwrap_or(&sig.name);
        let worker = matches!(name, "go" | "go_void" | "spawn" | "pool_submit" | "pool_spawn");
        if !worker && !matches!(name,
            "map_owned" |
            "for_each" | "map" | "reduce" | "join" | "join2" | "shared" | "shared_lock" | "locked" | "oneshot" | "with" | "with_mut") { return; }
        let Some(subst) = self.fn_type_subst.get(&func) else { return };
        // Check receiver type arguments before method type arguments, each in declaration order.
        let (receiver, decl) = match sig.recv {
            Some(sid) if subst.len() > 1 => {
                let record = &self.types.structs[sid.0 as usize];
                let origin = record.generic_origin.as_ref();
                let (module, base) = origin.map_or((record.module, &record.name), |(m, n, _)| (*m, n));
                let decl = self.generic_methods.get(&(module, base.clone(), name.into()));
                let receiver = decl.map_or(&[][..], |decl| {
                    if decl.recv_type_params.is_empty() && origin.is_some() {
                        self.generic_structs[module].get(base).map_or(&[][..], |r| r.type_params.as_slice())
                    } else { decl.recv_type_params.as_slice() }
                });
                (receiver, decl)
            }
            Some(_) => (&[][..], None),
            None => (&[][..], self.generic_fns[sig.module].get(name)),
        };
        let ordered = decl.filter(|decl| receiver.len() + decl.type_params.len() == subst.len())
            .and_then(|decl| receiver.iter().chain(&decl.type_params).map(|param|
                subst.get(param).map(|&ty| (param.as_str(), ty))).collect());
        let tys: Vec<_> = ordered.unwrap_or_else(|| {
            let mut tys: Vec<_> = subst.iter().map(|(k, &v)| (k.as_str(), v)).collect();
            tys.sort_by_key(|(k, _)| *k);
            tys
        });
        let (owner, kind) = match sig.recv.map(|id| &self.types.structs[id.0 as usize]) {
            Some(r) if r.module == sig.module && r.name == "Scope" => ("par.Scope", "argument"),
            _ => ("par", "type argument"),
        };
        let error = if let Some(&(_, bad)) = tys.iter().find(|&&(_, t)| !is_send_ty(&self.types, mm, t, &mut Vec::new())) {
            send_capture(&self.types, mm, bad, owner, name, false).or_else(|| {
                let mut msg = format!("'{owner}.{name}' requires a Send {kind}, got '{}'", self.diagnostic_type(bad));
                append_send_field(&self.types, mm, bad, &mut msg);
                Some(msg)
            })
        } else {
            tys.into_iter().find_map(|(_, ty)| {
                let shared = matches!(name, "shared" | "for_each" | "reduce") || name == "map" && sig.has_const_slice_of(&self.types, ty);
                self.thread_error(ty, if shared { 3 } else { 2 }, &mut Vec::new()).or_else(|| {
                    worker_cleanup_uses_state(&self.types, &self.fns, &self.drops, name, sig.recv.is_some(), ty)
                        .then(|| "worker result cleanup cannot access mutable global state ('uses state') across threads".into())
                })
            }).or_else(|| self.par_worker_state_error(sig, owner, name, call))
        };
        if let Some(msg) = error && sc.seen_e134.insert((span.file.0, span.start)) {
            self.diags.error("E134", span, msg);
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn reject_indexed_close(&mut self, arena: &Arena, call_id: ExprId, target: ExprId,
        span: Span, sum: &SafetySummaries, sc: &mut SCtx, st: &State, kind: &str) -> bool {
        if sc.in_trust || sc.fn_has_mem || kind != "close" { return false; }
        let mut cur = target;
        while let Expr::AddrOf(i) | Expr::Cast { inner: i, .. } | Expr::Try(i) = *arena.get_expr(cur).0 { cur = i; }
        let tt = self.expr_ty[cur.0 as usize];
        let own_tgt = tt != NO_TY && (sum.is_owning_ty(&self.types, tt)
            || matches!(*self.types.get(tt), Ty::Ptr { inner, .. } if sum.is_owning_ty(&self.types, inner)));
        if !own_tgt { return false; }
        let (mut stepped, mut fixed, mut indirect) = (false, false, false);
        let (reason, container) = loop {
            let ct = self.expr_ty[cur.0 as usize];
            match *arena.get_expr(cur).0 {
                Expr::AddrOf(i) | Expr::Cast { inner: i, .. } | Expr::Try(i) => cur = i,
                // Stop looking for enclosing rows when a pointer changes the owner.
                Expr::Field { base, .. } if ct != NO_TY && matches!(self.types.get(self.types.unwrap_opts(ct)), Ty::Ptr { .. }) => {
                    if fixed { return false; }
                    (cur, stepped, indirect) = (base, true, true);
                }
                Expr::Deref(i) | Expr::Field { base: i, .. } => { stepped = true; cur = i; }
                Expr::Index { base, idx, .. } => {
                    if self.indirect_slot(arena, cur) || !sum.is_owning_expr(&self.types, &self.expr_ty, cur) { return false; }
                    if self.is_ty(base, |t| matches!(t, Ty::Slice { .. })) {
                        break ("cannot manually close element of borrowed slice", false);
                    }
                    if self.vec_buf_elem(self.expr_ty[base.0 as usize]).is_some() {
                        break ("cannot manually close element of container", true);
                    }
                    if !matches!(arena.get_expr(idx).0, Expr::Int(_)) {
                        break ("cannot manually close dynamically indexed owning element", false);
                    }
                    if indirect { return false; }
                    (cur, stepped, fixed) = (base, true, true);
                }
                Expr::Call { .. } if ct != NO_TY && matches!(self.types.get(ct), Ty::Ptr { .. }) => {
                    let ow = if stepped { FxSet::default() } else { self.expr_owners(arena, cur, sum, sc, st).0 };
                    if ow.is_empty() {
                        break ("cannot manually close value borrowed from call result", false);
                    }
                    return ow.into_iter().any(|o| self.reject_container_elem_close(call_id, ct, o, span, sum, sc, kind, true, false));
                }
                _ => return false,
            }
        };
        self.report_element_close(sc, call_id, span, reason.into(), Some((arena, target, container)));
        true
    }

    fn is_elem_container_ty(&self, ty: TyId) -> bool {
        if ty == NO_TY { return false; }
        if matches!(self.types.get(ty), Ty::Slice { .. }) || self.vec_buf_elem(ty).is_some() { return true; }
        let Ty::Struct(sid) = *self.types.get(ty) else { return false };
        Self::owns_slots(&self.types, self.mod_meta(), sid)
    }

    pub(in crate::check) fn owns_slots(types: &TypeArena, modules: ModMeta<'_>, sid: StructId) -> bool {
        types.structs[sid.0 as usize].generic_origin.as_ref().is_some_and(|(om, name, _)| matches!(
            (std_short_name(modules, *om), name.as_str()),
            (Some("box"), "Box") | (Some("map"), "Map") | (Some("owned_map"), "OwnedStrMap")
            | (Some("collections"), "Deque" | "Heap")
        ))
    }

    pub(in super::super) fn elem_container_owner(&self, owner: VarId, sc: &SCtx) -> bool {
        if super::globals::is_global_owner(owner) {
            return owner == super::globals::GLOBAL_ANY || self.globals.get((owner & !super::globals::GLOBAL_OWNER) as usize).is_some_and(|g| self.is_elem_container_ty(g.ty));
        }
        if owner & SLICE_PARAM != 0 { return true; }
        let mut oty = sc.var_ty(owner);
        while oty != NO_TY && sc.params.contains_key(&owner) && let Ty::Ptr { inner: p, .. } = *self.types.get(oty) { oty = p; }
        self.is_elem_container_ty(oty)
    }

    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn reject_container_ptr_close(&mut self, call_id: ExprId, tt: TyId, owner: VarId, paths: &FxSet<String>,
        span: Span, sum: &SafetySummaries, sc: &mut SCtx, kind: &str) -> bool {
        let ct = self.elem_container_owner(owner, sc);
        let non_empty = paths.iter().any(|p| !p.is_empty());
        if !paths.iter().any(String::is_empty) && !ct { return false; }
        self.reject_container_elem_close(call_id, tt, owner, span, sum, sc, kind, true, ct && non_empty)
    }

    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn reject_container_elem_close(&mut self, call_id: ExprId, tt: TyId, owner: VarId,
        span: Span, sum: &SafetySummaries, sc: &mut SCtx, kind: &str, all_vars: bool, projected: bool) -> bool {
        if sc.in_trust || sc.fn_has_mem || kind != "close" { return false; }
        let Ty::Ptr { inner, .. } = *self.types.get(tt) else { return false };
        if !sum.is_owning_ty(&self.types, inner) { return false; }
        let mismatch = if projected {
            true
        } else if !all_vars {
            let mut oty = sc.var_ty(owner);
            while oty != NO_TY && sc.params.contains_key(&owner) && let Ty::Ptr { inner: p, .. } = *self.types.get(oty) { oty = p; }
            sc.auto.ids.get(&owner).is_some_and(|&id| self.drops.implicit.owners[id].ty != inner)
                || (oty != NO_TY && oty != inner && self.is_elem_container_ty(oty))
        } else if super::globals::is_global_owner(owner) {
            owner == super::globals::GLOBAL_ANY
                || self.globals.get((owner & !super::globals::GLOBAL_OWNER) as usize)
                    .is_some_and(|g| sum.is_owning_ty(&self.types, g.ty) && g.ty != inner)
        } else if owner & SLICE_PARAM != 0 {
            true
        } else {
            let mut oty = sc.var_ty(owner);
            while oty != NO_TY && sc.params.contains_key(&owner) && let Ty::Ptr { inner: p, .. } = *self.types.get(oty) { oty = p; }
            if oty != NO_TY { (sum.is_owning_ty(&self.types, oty) || matches!(self.types.get(oty), Ty::Slice { .. })) && oty != inner }
            else if sc.self_vid == Some(owner) {
                sc.auto.caller.and_then(|f| self.fns[f.0 as usize].recv)
                    .is_some_and(|sid| !matches!(*self.types.get(inner), Ty::Struct(isid) if isid == sid))
            } else { sc.auto.ids.get(&owner).is_some_and(|&id| self.drops.implicit.owners[id].ty != inner) }
        };
        if mismatch {
            self.report_element_close(sc, call_id, span, format!("cannot manually close element borrowed from '{}'", sc.name_of(owner)), None);
            return true;
        }
        false
    }

    #[allow(clippy::too_many_arguments)]
    pub(in super::super) fn reject_borrowed_elem_close(&mut self, call_id: ExprId, tt: TyId, root: &Option<(VarId, String)>, st: &State,
        span: Span, sum: &SafetySummaries, sc: &mut SCtx, kind: &str) -> bool {
        let Some((rv, _)) = root else { return false };
        let Some(bs) = st.borrows.get(rv) else { return false };
        for &o in bs {
            if o != *rv {
                if super::globals::is_global_owner(o)
                    && !sc.in_trust && !sc.fn_has_mem && kind == "close"
                    && let Ty::Ptr { inner, .. } = *self.types.get(tt)
                    && sum.is_owning_ty(&self.types, inner)
                {
                    self.report_element_close(sc, call_id, span, format!("cannot manually close element borrowed from '{}'", sc.name_of(o)), None);
                    return true;
                }
                if self.reject_container_elem_close(call_id, tt, o, span, sum, sc, kind, true, false) { return true; }
            }
        }
        false
    }

    pub(in super::super) fn is_uninit_method(&self, func: FnId, name: &str) -> bool {
        let sig = &self.fns[func.0 as usize];
        sig.name == name
            && sig.recv.is_some_and(|sid| {
                let si = &self.types.structs[sid.0 as usize];
                si.module == sig.module && is_uninit_struct(&self.types, self.mod_meta(), sid)
            })
    }

    pub(in super::super) fn cell_method_elem(&self, func: FnId, struct_name: &str, name: &str) -> Option<TyId> {
        let sig = &self.fns[func.0 as usize];
        if sig.name != name { return None; }
        let sid = sig.recv?;
        let si = &self.types.structs[sid.0 as usize];
        if si.module != sig.module { return None; }
        cell_generic_elem(&self.types, self.mod_meta(), sid, struct_name)
    }

    pub(in super::super) fn is_cell_method(&self, func: FnId, name: &str) -> bool {
        self.cell_method_elem(func, "Cell", name).is_some()
    }

    pub(in super::super) fn is_std_clear_method(&self, func: FnId) -> bool {
        let sig = &self.fns[func.0 as usize];
        if sig.name != "clear" || !sig.params.is_empty() { return false; }
        let Some(sid) = sig.recv else { return false };
        let si = &self.types.structs[sid.0 as usize];
        if si.module != sig.module { return false; }
        let base = si.generic_origin.as_ref().map_or(si.name.as_str(), |(_, n, _)| n.as_str());
        matches!((std_short_name(self.mod_meta(), si.module), base),
            (Some("vec"), "Vec") | (Some("map"), "Map" | "StrMap" | "U64Map") | (Some("str"), "Buf")
            | (Some("collections"), "StrSet" | "U64Set" | "Deque" | "Heap") | (Some("owned_map"), "OwnedStrMap"))
    }

    pub(in super::super) fn clear_container_borrows(&self, arena: &Arena, recv: ExprId, func: FnId, sc: &SCtx, st: &mut State) {
        if !self.is_std_clear_method(func) { return; }
        let Expr::Ident(n) = arena.get_expr(recv).0 else { return };
        if !self.is_local_expr(recv) { return; }
        let Some(v) = sc.lookup(n) else { return };
        if sc.params.contains_key(&v) || st.invalidated.contains_key(&v) { return; }
        st.alias.remove(&v); st.param_alias.remove(&v); st.retained.remove(&v); st.independent.remove(&v);
        if !st.borrows.is_empty() {
            if !st.fields.is_empty() && let Some(old) = st.borrows.get(&v) { for &o in old { st.fields.remove(&(v, o)); } }
            st.borrows.remove(&v);
        }
        if !st.inherited.is_empty() { st.inherited.retain(|&(x, _)| x != v); }
        if !st.arena_borrows.is_empty() { st.arena_borrows.remove(&v); }
        if !st.glob_alias.is_empty() { st.glob_alias.remove(&v); }
        if !st.pointers.is_empty() { st.pointers.retain(|&(x, _, _, _)| x != v); }
    }

    pub(in super::super) fn is_sync_cell_method(&self, func: FnId, name: &str) -> bool {
        self.cell_method_elem(func, "SyncCell", name).is_some()
    }

    pub(in super::super) fn is_interior_ptr(&self, arena: &Arena, id: ExprId, fl: &FlowCtx<'_>) -> bool {
        let tail = |body: &[StmtId]| body.last().is_some_and(|&s|
            matches!(arena.get_stmt(s).0, Stmt::Expr(e) if self.is_interior_ptr(arena, *e, fl)));
        match arena.get_expr(id).0 {
            Expr::Call { .. } => match self.expr_res.get(&id) {
                Some(ExprRes::MethodCall { func, .. }) if self.is_sync_cell_method(*func, "as_ptr") || self.is_sync_cell_method(*func, "as_const_ptr") => true,
                Some(ExprRes::MethodCall { recv, func })
                    if self.is_uninit_method(*func, "as_ptr") || self.is_uninit_method(*func, "as_const_ptr") => self.is_interior_target(arena, *recv, fl),
                _ => false,
            },
            Expr::Ident(n) if matches!(self.expr_res.get(&id), Some(ExprRes::Local(_))) => {
                fl.interior_ptrs.contains(n) && !fl.non_interior_ptrs.contains(n)
            }
            Expr::AddrOf(inner) => self.is_interior_target(arena, *inner, fl),
            Expr::Slice { base, .. } => self.is_interior_target(arena, *base, fl),
            Expr::Cast { inner, .. } | Expr::Try(inner) => self.is_interior_ptr(arena, *inner, fl),
            Expr::Trust { body, .. } => tail(body),
            Expr::IfExpr { then_body, elifs, else_body, .. } => {
                !else_body.is_empty() && tail(then_body) && tail(else_body) && elifs.iter().all(|(_, _, b)| tail(b))
            }
            Expr::MatchExpr { arms, .. } => !arms.is_empty() && arms.iter().all(|a| tail(&a.body)),
            _ => false,
        }
    }

    pub(in super::super) fn is_interior_target(&self, arena: &Arena, id: ExprId, fl: &FlowCtx<'_>) -> bool {
        match self.expr_res.get(&id) {
            Some(ExprRes::Local(n) | ExprRes::WithField(n, ..)) => fl.interior_ptrs.contains(n) && !fl.non_interior_ptrs.contains(n),
            _ => match arena.get_expr(id).0 {
                Expr::Deref(p) => self.is_interior_ptr(arena, *p, fl),
                Expr::Field { base, .. } => if self.is_ty(*base, |t| matches!(t, Ty::Ptr { .. })) {
                    self.is_interior_ptr(arena, *base, fl)
                } else {
                    self.is_interior_target(arena, *base, fl)
                },
                Expr::Index { base, .. } => if self.is_ty(*base, |t| matches!(t, Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Bytes)) {
                    self.is_interior_ptr(arena, *base, fl)
                } else {
                    self.is_interior_target(arena, *base, fl)
                },
                Expr::Cast { inner, .. } | Expr::Try(inner) | Expr::AddrOf(inner) => self.is_interior_target(arena, *inner, fl),
                Expr::Call { .. } => self.is_interior_ptr(arena, id, fl),
                _ => false,
            },
        }
    }
}

pub(in super::super) fn is_writable_ptr(types: &TypeArena, m: ModMeta<'_>, ty: &Ty) -> bool {
    matches!(*ty, Ty::Ptr { is_const: false, .. })
        || matches!(*ty, Ty::Ptr { is_const: true, inner } if has_interior_mut(types, m, inner, &mut Vec::new()))
}

impl SafetySummaries {
    pub(in super::super) fn is_move_ty(&self, types: &TypeArena, ty: TyId) -> bool {
        super::super::layout::value_node(types, ty, false).is_some_and(|i| self.non_copy[i])
    }

    #[inline]
    pub(in super::super) fn is_move_expr(&self, types: &TypeArena, expr_ty: &[TyId], id: ExprId) -> bool {
        expr_ty[id.0 as usize] != NO_TY && self.is_move_ty(types, expr_ty[id.0 as usize])
    }
}
