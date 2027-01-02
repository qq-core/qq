//! Owned closures use an ordinary inline record and a private receiver method.
use super::call::CallSite;
use super::collect::Checker;
use super::fx::{BindingKind, FnCtx, FxMap, FxSet, NO_TY, PendingMono};
use super::*;

mod fields;
mod references;

const INVOKE: &str = "__invoke$";

fn walk_calls(callees: &[Vec<usize>], todo: &mut Vec<usize>, seen: &mut [bool], include: impl Fn(usize) -> bool) {
    while let Some(fi) = todo.pop() {
        if include(fi) && !std::mem::replace(&mut seen[fi], true) { todo.extend(&callees[fi]); }
    }
}

#[derive(Default)]
pub(super) struct Owned {
    pub(super) field_reads: Vec<(FnId, TyId, TyId)>,
    immutable: FxSet<(StructId, usize)>,
    pub(super) invoked: FxMap<(usize, StructId), Effects>,
    shapes: FxMap<ExprId, Vec<StructId>>,
    sites: FxMap<StructId, ExprId>,
    active: FxMap<ExprId, StructId>,
    obsolete: FxSet<StructId>,
    pub(super) retired: FxSet<FnId>,
    root_callees: FxMap<FnId, usize>,
    root_revision: usize,
    checked_bodies: Vec<bool>,
    last_body_calls: FxMap<FnId, FxSet<FnId>>,
    literals: Vec<(ExprId, StructId)>,
    calls: Vec<(ExprId, ExprId, FnId)>,
}

impl Checked {
    // Keep internal type names distinct for reflection and generic lookups.
    pub(super) fn result_label(&self, ty: TyId) -> String {
        self.types.display_with(ty, &|sid| {
            let fid = self.types.owned_invoke(sid)?;
            let f = &self.fns[fid.0 as usize];
            let required = Effects(f.effective_effects().0 & Effects::ENFORCED.0);
            Some(format!("<{}>", self.fmt_fn_sig(f, None, required, (f.has_trust, f.has_arena_trust))))
        })
    }
}

impl Owned {
    pub(super) fn begin_roots(&mut self) { self.root_revision += 1; }

    pub(super) fn begin_body(&mut self, caller: FnId, track_callbacks: bool) {
        let fi = caller.0 as usize;
        if self.checked_bodies.len() <= fi { self.checked_bodies.resize(fi + 1, false); }
        // A first body pass cannot leave an earlier call edge behind.
        if std::mem::replace(&mut self.checked_bodies[fi], true) && (track_callbacks || !self.shapes.is_empty()) {
            self.last_body_calls.entry(caller).or_default().clear();
        }
    }

    pub(super) fn record_call(&mut self, caller: Option<FnId>, callee: FnId) {
        if let Some(caller) = caller {
            if let Some(calls) = self.last_body_calls.get_mut(&caller) { calls.insert(callee); }
        } else if self.root_revision != 0 {
            self.root_callees.insert(callee, self.root_revision);
        }
    }

    fn has_current_call(&self, caller: FnId, callee: FnId) -> bool {
        self.last_body_calls.get(&caller).is_none_or(|calls| calls.contains(&callee))
    }

    fn note_invocation(&mut self, caller: usize, sid: StructId, effects: Effects) -> bool {
        if effects.is_empty() { return false; }
        let mask = self.invoked.entry((caller, sid)).or_insert(Effects::EMPTY);
        let old = *mask;
        *mask = mask.union(effects);
        *mask != old
    }
}

pub(super) fn diagnostic_type(types: &TypeArena, ty: TyId) -> String {
    if matches!(*types.get(ty), Ty::Struct(s) if types.owned_invoke(s).is_some() && types.erased_signature(ty).is_none()) {
        "owned closure".into()
    } else { types.display(ty) }
}

impl Checker<'_> {
    pub(super) fn is_owned_closure(&self, ty: TyId) -> bool {
        matches!(*self.types.get(ty), Ty::Struct(s) if self.types.owned_invoke(s).is_some() || self.types.erased_signature(ty).is_some())
    }

    pub(super) fn diagnostic_type(&self, ty: TyId) -> String {
        diagnostic_type(&self.types, ty)
    }

    pub(super) fn is_owned_invoke(&self, fid: FnId) -> bool {
        self.fns[fid.0 as usize].recv.and_then(|sid| self.types.owned_invoke(sid)) == Some(fid)
    }

    // An invocation can change which caller supplies an effect without adding a new bit.
    pub(super) fn note_invocations(&mut self, caller: usize, callee: usize, mask: Effects, direct: bool) -> bool {
        let fid = FnId(callee as u32);
        if direct {
            let Some(sid) = self.fns[callee].recv else { return false };
            return self.types.owned_invoke(sid) == Some(fid) && self.owned.note_invocation(caller, sid, mask);
        }
        if self.owned.invoked.is_empty() { return false; }
        let Some(args) = self.fn_type_subst.get(&fid) else { return false };
        let mut changed = false;
        for &ty in args.values() {
            if let Ty::Struct(s) = *self.types.get(ty)
                && let Some(bits) = self.owned.invoked.get(&(callee, s)).copied()
            {
                changed |= self.owned.note_invocation(caller, s, Effects(bits.0 & mask.0));
            }
        }
        changed
    }

    pub(super) fn immutable_capture(&self, sid: StructId, field: usize) -> bool {
        self.owned.immutable.contains(&(sid, field))
    }

    pub(super) fn check_owned_lambda(&mut self, arena: &Arena, ctx: &FnCtx, id: ExprId,
                                    params: &[LambdaParam], body: &[StmtId], expected: Option<TyId>) -> TyId {
        let span = arena.get_expr(id).1;
        let hint = expected.and_then(|t| self.types.erased_signature(t).or_else(|| ctx.in_probe.then_some(t)));
        let (hints, result) = match hint.map(|t| self.types.get(t)) {
            Some(Ty::Closure { params, ret, .. }) => {
                let result = (*ret != self.types.void && *ret != self.types.error && *ret != NO_TY).then_some(*ret);
                (Some(params.clone()), result)
            }
            _ => (None, None),
        };
        let Some((ptys, recovered)) = self.lambda_param_types(arena, ctx, params, hints.as_deref(), id) else {
            return self.types.error;
        };
        let result = result.or(recovered);
        let mut names = FxSet::default();
        for (p, &ty) in params.iter().zip(&ptys) {
            if p.name == "self" {
                if ctx.report { self.diags.error("E116", p.span, "owned closure parameter cannot be named 'self'"); }
                return self.types.error;
            }
            if params.len() > 1 && p.name != "_" && !names.insert(&p.name) {
                if ctx.report { self.diags.error("E118", p.span, format!("duplicate parameter '{}'", p.name)); }
                return self.types.error;
            }
            if ty == self.types.error { return self.types.error; }
            if self.contains_void(ty) {
                if ctx.report { self.diags.error("E116", p.span, "owned closure parameters must have a value type"); }
                return self.types.error;
            }
        }
        let caps = self.find_lambda_captures(arena, ctx, params, body, true);
        if caps.iter().any(|c| c.2.is_some() || c.3 == BindingKind::Receiver) {
            if ctx.report {
                self.diags.error("E116", span, concat!(
                    "owned closure cannot capture 'self' or a value already captured by an enclosing closure. ",
                    "If the value is in scope and can be copied, bind a local copy in the scope that creates the move closure",
                ));
            }
            return self.types.error;
        }
        if caps.iter().any(|c| c.1 == self.types.error) { return self.types.error; }
        if caps.iter().any(|c| c.1 == NO_TY || self.contains_void(c.1)) { return self.value_error(ctx, span); }

        // Callers, specializations and cleanup can keep the old type ID. Give
        // each distinct environment its own identity so those results stay valid.
        let shapes = self.owned.shapes.entry(id).or_default();
        let found = shapes.iter().copied().find(|s| {
            let fields = &self.types.structs[s.0 as usize].fields;
            fields.len() == caps.len() && fields.iter().zip(&caps).enumerate().all(|(i, (f, c))| {
                f.name == c.0.as_ref() && f.ty == c.1
                    && self.owned.immutable.contains(&(*s, i)) == c.3.immutable()
            })
        });
        if ctx.report && let Some(&active) = self.owned.active.get(&id) && Some(active) != found {
            self.diags.error("E116", span, "owned closure capture types changed after inference");
            return self.types.error;
        }
        let (sid, invoke) = if let Some(s) = found {
            let invoke = self.types.owned_invoke(s).expect("owned closure method");
            self.refresh_lambda_inputs(ctx, invoke, &ptys, result, None);
            (s, invoke)
        } else {
            let name = if shapes.is_empty() { format!("__owned${}", id.0) }
                else { format!("__owned${}${}", id.0, shapes.len()) };
            let s = self.push_struct_shell(ctx.module, name, false, None, span);
            self.types.structs[s.0 as usize].fields = caps.iter().map(|c| StructFieldInfo {
                name: c.0.to_string(), ty: c.1, offset: 0,
            }).collect();
            let signature = params.iter().zip(ptys).map(|(p, ty)| (p.name.clone(), ty, false)).collect();
            let fid = self.register_lambda(ctx, &[], span, INVOKE.into(), signature, result);
            self.pending_mono.push(PendingMono {
                fid, mi: ctx.module, reqs: vec![], ens: vec![], body: body.to_vec(), subst: FxMap::default(),
            });
            self.fns[fid.0 as usize].recv = Some(s);
            self.types.structs[s.0 as usize].owned_invoke = Some(fid);
            self.owned.sites.insert(s, id);
            self.owned.shapes.get_mut(&id).unwrap().push(s);
            for (i, cap) in caps.iter().enumerate() {
                if cap.3.immutable() { self.owned.immutable.insert((s, i)); }
            }
            (s, fid)
        };
        if !ctx.in_probe {
            self.register_callback_result(id, invoke);
            let changed = self.owned.active.insert(id, sid).is_some_and(|previous| previous != sid);
            if changed { self.recheck_owned_lambda(invoke); }
        }
        // Only invocation executes the body. Creation depends on inference
        // but does not inherit the callback's effects.
        self.record_caller(ctx, invoke);
        if ctx.report {
            for cap in caps { self.fn_values.retire(cap.3); }
            self.owned.literals.push((id, sid));
        }
        let ty = self.layout_inline_record(sid);
        self.checked_inline(ty, span, ctx.report)
    }

    pub(super) fn owned_inference_shape(&self, fi: usize) -> Option<(ExprId, StructId)> {
        let f = &self.fns[fi];
        let s = f.recv?;
        if self.types.owned_invoke(s) != Some(f.id) || self.types.structs[s.0 as usize].fields.is_empty() {
            return None;
        }
        self.owned.sites.get(&s).map(|&id| (id, s))
    }

    pub(super) fn owned_shape_inactive(&self, id: ExprId, s: StructId) -> bool {
        self.owned.active.get(&id).is_some_and(|&active| s != active)
    }

    pub(super) fn retire_owned_shapes(&mut self, revised: &FxSet<usize>) {
        let mut obsolete = FxSet::default();
        for (id, shapes) in &self.owned.shapes {
            let Some(&active) = self.owned.active.get(id) else { continue };
            obsolete.extend(shapes.iter().copied().filter(|&s| s != active));
        }
        if obsolete.is_empty() && self.owned.retired.is_empty() && revised.is_empty() { return; }
        // Non-capturing lambdas cloned with an owned body can themselves
        // mention the old representation, even with no substitutions.
        let lambdas: FxSet<_> = self.lambda_fns.values().map(|&(id, _)| id).collect();
        for f in &self.fns {
            let mut args = Vec::new();
            if let Some(s) = f.recv && obsolete.contains(&s) {
                self.owned.retired.insert(f.id);
                continue;
            }
            if let Some(params) = self.fn_type_subst.get(&f.id) {
                args.extend(params.values().copied());
            }
            args.extend(self.drops.helpers.get(&f.id).copied());
            if lambdas.contains(&f.id) {
                args.extend(f.params.iter().map(|p| p.1));
                args.push(f.ret);
                args.extend(f.errs.payload_types());
                if let Some(captures) = self.fn_captures.get(&f.id) {
                    args.extend(captures.iter().map(|c| c.1));
                }
            }
            if self.uses_obsolete_capture(args, &obsolete) {
                self.owned.retired.insert(f.id);
            }
        }
        self.owned.obsolete = obsolete;
        self.retire_owned_descendants(&lambdas, revised);
        for &fid in &self.owned.retired {
            let fi = fid.0 as usize;
            let (_, _, reqs, ens, body) = &mut self.fn_bodies[fi];
            reqs.clear();
            ens.clear();
            body.clear();
            self.eff_callees[fi].clear();
            let f = &mut self.fns[fi];
            f.is_private = true;
            f.is_mono = true;
            // The empty body is a placeholder for this ID and has no result ABI.
            f.ret = self.types.void;
            f.ret_inferred = false;
            f.fallible = false;
            f.errs = ErrSet::new();
            f.errs_explicit = None;
            f.declared_effects = Effects::EMPTY;
            f.inferred_effects = Effects::EMPTY;
            self.type_only.remove(&fi);
            self.fn_calls_extern.remove(&fid);
            self.drops.helpers.remove(&fid);
        }
    }

    // A caller can specialize a generic on an invocation result, even when
    // its type arguments do not name the superseded capture environment.
    // Discard old edges in that inference chain. Keep shared instances with
    // a current caller outside the affected region, including recursive ones.
    fn retire_owned_descendants(&mut self, lambdas: &FxSet<FnId>, revised: &FxSet<usize>) {
        if self.owned.retired.is_empty() && revised.is_empty() { return; }
        let n = self.fns.len();
        let mut callees = vec![Vec::new(); n];
        let mut todo: Vec<_> = self.owned.retired.iter().map(|id| id.0 as usize).collect();
        let mut upstream = vec![false; n];
        let mut pending = todo.clone();
        // An inferred signature can change again after a callback cycle is released.
        pending.extend(revised);
        while let Some(fi) = pending.pop() {
            if !std::mem::replace(&mut upstream[fi], true) {
                pending.extend(self.callers[fi].iter().map(|&caller| caller as usize));
            }
        }
        let live_edge = |caller: u32, callee| {
            !upstream[caller as usize] || self.owned.has_current_call(FnId(caller), callee)
        };
        for (fi, callers) in self.callers.iter().enumerate() {
            let sig = &self.fns[fi];
            if sig.is_mono || self.is_owned_invoke(sig.id) || lambdas.contains(&sig.id) {
                // An initializer has no function caller to mark an old specialization.
                if self.owned.root_callees.get(&sig.id).is_some_and(|&rev| rev != self.owned.root_revision) {
                    todo.push(fi);
                }
                for &caller in callers {
                    if live_edge(caller, sig.id) { callees[caller as usize].push(fi); }
                    else { todo.push(fi); }
                }
            }
        }
        let mut affected = vec![false; n];
        walk_calls(&callees, &mut todo, &mut affected, |_| true);
        let retired = |fi: usize| self.owned.retired.contains(&self.fns[fi].id);
        for (fi, &seen) in affected.iter().enumerate() {
            if seen && !retired(fi) && (self.owned.root_callees.get(&self.fns[fi].id) == Some(&self.owned.root_revision)
                || self.callers[fi].iter().any(|&caller| {
                    !affected[caller as usize] && live_edge(caller, self.fns[fi].id)
                }))
            {
                todo.push(fi);
            }
        }
        let mut kept = vec![false; n];
        walk_calls(&callees, &mut todo, &mut kept, |fi| affected[fi] && !retired(fi));
        for (fi, seen) in affected.into_iter().enumerate() {
            if seen && !kept[fi] { self.owned.retired.insert(self.fns[fi].id); }
        }
    }

    fn uses_obsolete_capture(&self, mut args: Vec<TyId>, obsolete: &FxSet<StructId>) -> bool {
        let mut seen = FxSet::default();
        while let Some(ty) = args.pop() {
            if ty == NO_TY || !seen.insert(ty) { continue; }
            match self.types.get(ty) {
                Ty::Struct(s) => {
                    if obsolete.contains(s) { return true; }
                    let record = &self.types.structs[s.0 as usize];
                    args.extend(record.fields.iter().map(|f| f.ty));
                    args.extend(record.erased_signature);
                    if let Some((_, _, ts)) = &record.generic_origin { args.extend(ts); }
                }
                Ty::Enum(e) => {
                    let en = &self.types.enums[e.0 as usize];
                    args.extend(en.variants.iter().flat_map(|v| v.fields.iter().map(|(_, t, _)| *t)));
                    if let Some((_, _, ts)) = &en.generic_origin { args.extend(ts); }
                }
                Ty::Ptr { inner, .. } | Ty::Slice { inner, .. } | Ty::Array { inner, .. } | Ty::Opt(inner) => {
                    args.push(*inner);
                }
                Ty::FnPtr { params, ret, errors } | Ty::Closure { params, ret, errors, .. } => {
                    args.extend(params);
                    args.extend(CallableErrors::result_types(*ret, errors.as_deref()));
                }
                _ => {}
            }
        }
        false
    }

    pub(super) fn callable_field(&self, ty: TyId) -> bool {
        matches!(*self.types.get(ty), Ty::FnPtr { .. } | Ty::Closure { .. }) || self.is_owned_closure(ty)
    }

    pub(super) fn owned_call(&mut self, ctx: &mut FnCtx, ty: TyId, site: &CallSite<'_>) -> Option<TyId> {
        let Ty::Struct(sid) = *self.types.get(ty) else { return None };
        if !site.type_args.is_empty() && self.is_owned_closure(ty) {
            self.non_generic(ctx, site);
            return Some(self.check_args_untyped(ctx, site));
        }
        if self.types.erased_errors(ty).is_some() && self.invoke_errors(ty).is_none() {
            if ctx.report {
                self.diags.error("E116", site.span, super::borrowed_call::INVALID_CONTRACT);
            }
            self.check_packed_recv(site.arena, ctx, site.callee, site.span);
            let sig = self.types.erased_signature(ty).expect("fallible erased signature");
            let Ty::Closure { params, .. } = self.types.get(sig) else { unreachable!() };
            self.check_arity(ctx, "closure", params.len(), site.args.len(), site.span);
            for (i, arg) in site.args.iter().enumerate() {
                let Ty::Closure { params, .. } = self.types.get(sig) else { unreachable!() };
                let expected = if let Some(name) = &arg.name {
                    if ctx.report {
                        self.diags.error("E121", site.arena.get_expr(arg.value).1,
                            format!("unknown named argument '{name}' in call to 'closure'"));
                    }
                    None
                } else { params.get(i).copied() };
                let actual = self.check_expr(site.arena, ctx, arg.value, expected);
                if let Some(want) = expected { self.check_argument(site.arena, ctx, arg.value, (actual, want), None, None); }
            }
            return Some(self.types.error);
        }
        self.prepare_erased();
        let fid = self.types.owned_invoke(sid)?;
        self.check_packed_recv(site.arena, ctx, site.callee, site.span);
        if ctx.report { self.owned.calls.push((site.id, site.callee, fid)); }
        Some(self.finish_fn_call(ctx, fid, site))
    }

    // The checker reads an immutable arena. Append the typed children once
    // report mode finishes, before computing ownership summaries for this wave.
    pub(super) fn materialize_owned(&mut self, arena: &mut Arena) {
        for (id, sid) in std::mem::take(&mut self.owned.literals) {
            let span = arena.get_expr(id).1;
            let record = &self.types.structs[sid.0 as usize];
            let mut fields = Vec::with_capacity(record.fields.len());
            for cap in &record.fields {
                let value = arena.expr(Expr::Ident(cap.name.clone()), span);
                self.expr_ty.push(cap.ty);
                self.expr_has_err.push(false);
                self.expr_res.insert(value, ExprRes::Local(cap.name.clone()));
                fields.push(LitField { name: None, name_start: 0, value });
            }
            arena.exprs[id.0 as usize].0 = Expr::StructLit { ty: Some(TypeExpr::Named(record.name.clone())), fields };
            // A failed conversion leaves a concrete literal, even when inference recovered with OwnedFn.
            self.expr_ty[id.0 as usize] = self.types.intern(Ty::Struct(sid));
        }
        for (id, recv, func) in std::mem::take(&mut self.owned.calls) {
            // Preserve the callee's value resolution, including an inner call.
            let span = arena.get_expr(recv).1;
            let field = arena.expr(Expr::Field { base: recv, name: INVOKE.into() }, span);
            self.expr_ty.push(NO_TY);
            self.expr_has_err.push(false);
            let Expr::Call { callee, .. } = &mut arena.exprs[id.0 as usize].0 else { unreachable!() };
            *callee = field;
            let res = ExprRes::MethodCall { recv, func };
            self.expr_res.insert(field, res.clone());
            self.expr_res.insert(id, res);
        }
        self.materialize_erased(arena);
        self.materialize_fields(arena);
    }
}
