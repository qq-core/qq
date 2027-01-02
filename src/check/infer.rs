use super::call::{CallSite, ClosureArg};
use super::collect::Checker;
use super::fx::{FnCtx, FxMap, FxSet, NO_TY};
use super::*;
mod lambda_inputs;
mod named;
pub(super) use unify::param_type;
pub(super) use named::DeferredCall;
struct InferInput<'a> { arena: &'a Arena, tparams: &'a [String], params: &'a [Param], args: &'a [CallArg], arg_tys: &'a [TyId], ret_exp: Option<(&'a TypeExpr, TyId)> }

#[derive(Default)]
pub(super) struct Callbacks {
    probing: bool,
    from: usize,
    void_call: Option<(FnId, ExprId)>,
    pending: FxSet<usize>,
    settled: Vec<bool>,
    pending_errors: FxSet<usize>,
    settled_errors: FxSet<usize>,
    revised_callbacks: FxSet<usize>,
    named_probes: FxSet<FnId>,
    probe_named_types: bool,
    in_named_probe: bool,
    named_arg: Option<(ExprId, Option<FnId>)>,
    globals: FxSet<(usize, usize)>,
    lambda_inputs: lambda_inputs::LambdaInputs,
    contextual_calls: FxMap<ExprId, u64>,
}

impl Callbacks {
    pub(super) fn initial_inference(&self) -> bool { self.probing && self.from == 0 }

    fn settle(&mut self, i: usize) {
        if i >= self.settled.len() { self.settled.resize(i + 1, false); }
        self.settled[i] = true;
    }

    fn ready(&self, i: usize) -> bool { self.settled.get(i) == Some(&true) }

    pub(super) fn note_named_arg(&mut self, id: ExprId, fid: FnId) -> bool {
        if let Some((arg, found)) = &mut self.named_arg && *arg == id {
            *found = Some(fid);
            return true;
        }
        false
    }

    // A discarded callback can create a cycle without affecting the result.
    pub(super) fn observe_tail(&mut self, fi: usize, arena: &Arena, body: &[StmtId]) {
        fn no_value(arena: &Arena, body: &[StmtId]) -> bool {
            let Some(&last) = body.last() else { return true };
            match arena.get_stmt(last).0 {
                Stmt::Expr(_) | Stmt::Match { .. } => false,
                Stmt::Trust { body, .. } => no_value(arena, body),
                Stmt::If { then_body, elifs, else_body, .. } => else_body.is_empty() ||
                    (no_value(arena, then_body) && elifs.iter().all(|(_, _, b)| no_value(arena, b)) && no_value(arena, else_body)),
                _ => true,
            }
        }
        if no_value(arena, body) { self.settle(fi); }
    }
}
impl Checker<'_> {
    // In a callback cycle a generic can discard its result before its
    // type arguments settle. Exclude blocks that could hide early returns.
    pub(super) fn note_void_call(&mut self, ctx: &FnCtx, call: &CallSite<'_>, fd: &FnDecl) {
        fn straight(a: &Arena, id: ExprId) -> bool {
            match a.get_expr(id).0 {
                Expr::Ident(_) | Expr::Int(_) | Expr::Float(_) | Expr::Bool(_) | Expr::Str(_)
                | Expr::Char(_) | Expr::None | Expr::DotIdent(_) => true,
                Expr::Field { base, .. } => straight(a, *base),
                Expr::Call { callee, args, .. } => straight(a, *callee) && args.iter().all(|arg| straight(a, arg.value)),
                _ => false,
            }
        }
        let Some(owner) = ctx.fn_id else { return };
        if ctx.report || ctx.in_probe || !self.fns[owner.0 as usize].ret_inferred { return; }
        let a = call.arena;
        let void = match fd.ret {
            Some(TypeExpr::Void) => true,
            Some(_) => false,
            None => fd.reqs.is_empty() && fd.ens.is_empty() && fd.body.iter().enumerate().all(|(i, &s)| match a.get_stmt(s).0 {
                Stmt::Assign { target, value, .. } => straight(a, *target) && straight(a, *value),
                Stmt::DeclVar { value, .. } => value.is_none_or(|v| straight(a, v)),
                Stmt::Expr(e) if i + 1 < fd.body.len() => straight(a, *e),
                Stmt::Return(None) => true,
                _ => false,
            }),
        };
        if void && straight(a, call.id) { self.callbacks.void_call = Some((owner, call.id)); }
    }

    pub(super) fn global_ty(&mut self, ctx: &FnCtx, gid: GlobalId) -> TyId {
        let gi = gid.0 as usize;
        let ty = self.globals[gi].ty;
        if self.callbacks.probing && let Some(f) = ctx.fn_id && self.global_inferred[gi] && self.contains_void(ty) {
            self.callbacks.globals.insert((gi, f.0 as usize));
        }
        ty
    }

    pub(super) fn pending_callback(&mut self, fid: FnId) -> bool {
        let i = fid.0 as usize;
        let s = &self.fns[i];
        if !self.callbacks.probing || !s.ret_inferred || self.callbacks.ready(i) || !self.contains_void(s.ret) { return false; }
        self.callbacks.pending.insert(i);
        true
    }

    pub(super) fn fn_ptr_ty(&mut self, fid: FnId) -> TyId {
        if self.pending_callback(fid) { return self.types.void; }
        let s = &self.fns[fid.0 as usize];
        let (params, ret) = (s.params.iter().map(|p| p.1).collect(), s.ret);
        self.types.fn_ptr(params, ret)
    }

    #[inline]
    pub(super) fn record_caller(&mut self, ctx: &FnCtx, callee: FnId) {
        if ctx.report { return; }
        if let Some(caller) = ctx.fn_id { self.link_caller(caller, callee); }
        if !ctx.in_probe { self.owned.record_call(ctx.fn_id, callee); }
    }

    pub(super) fn link_caller(&mut self, caller: FnId, callee: FnId) {
        let list = &mut self.callers[callee.0 as usize];
        let id = caller.0;
        if list.last().is_none_or(|&last| last < id) { list.push(id); }
        else if list.last() != Some(&id) && let Err(i) = list.binary_search(&id) { list.insert(i, id); }
    }

    pub(super) fn queue_callers(&mut self, fi: usize, pending: &mut std::collections::VecDeque<usize>) {
        for &id in &self.callers[fi] {
            let caller = id as usize;
            if !self.dirty[caller] {
                self.dirty[caller] = true;
                pending.push_back(caller);
            }
        }
    }

    // Recheck only users of a changed signature. Newly instantiated functions
    // run in declaration order. Global initializers and extern contracts have
    // no caller ID, so revisit them after the function queue settles.
    pub(super) fn infer_bodies(&mut self, arena: &mut Arena, ctx: &mut FnCtx, start: usize) -> Result<(), Span> {
        self.callbacks.probing = true;
        self.callbacks.from = start;
        let ng = self.globals.len();
        let roots = start == 0 && (ng != 0 || self.externs.iter().any(|e| !e.reqs.is_empty() || !e.ens.is_empty()));
        let mut revisions = vec![0; ng + self.fns.len()];
        let mut pending = std::collections::VecDeque::new();
        let mut next = start;
        loop {
            let mut changed = false;
            if roots { self.owned.begin_roots(); }
            for gi in 0..if roots { ng } else { 0 } {
                let update = self.check_global_init(arena, ctx, gi, false);
                self.flush_pending_mono(arena);
                let desugared = self.flush_iter_desugars(arena);
                if update || !desugared.is_empty() {
                    self.record_revision(&mut revisions, gi, self.globals[gi].span)?;
                    changed = true;
                }
            }
            if changed && next != 0 {
                self.dirty.fill(true);
                next = 0;
            }
            if roots { self.check_extern_contracts(arena, ctx, false); }
            while let Some((fi, input_changed)) = self.next_inference_body(&mut next, &mut pending) {
                self.dirty[fi] = false;
                self.owned.begin_body(self.fns[fi].id, !self.callbacks.settled_errors.is_empty());
                self.maybe_expand_reflect(arena, fi);
                self.callbacks.in_named_probe = self.callbacks.named_probes.contains(&self.fns[fi].id);
                let update = self.check_fn(arena, ctx, fi, false);
                self.callbacks.in_named_probe = false;
                if let Some((owner, id)) = self.callbacks.void_call.take() {
                    let (fid, _, reqs, ens, body) = &self.fn_bodies[fi];
                    if owner == *fid && reqs.is_empty() && ens.is_empty() && let [s] = &body[..]
                        && matches!(arena.get_stmt(*s).0, Stmt::Expr(e) | Stmt::Return(Some(e)) if *e == id)
                    { self.callbacks.settle(owner.0 as usize); }
                }
                self.flush_pending_mono(arena);
                let desugared = self.flush_iter_desugars(arena);
                if !desugared.is_empty() {
                    if !self.dirty[fi] { self.dirty[fi] = true; pending.push_back(fi); }
                    for owner in desugared.into_iter().flatten() {
                        let oi = owner.0 as usize;
                        if oi < next && !self.dirty[oi] { self.dirty[oi] = true; pending.push_back(oi); }
                    }
                }
                if !update && !input_changed { continue; }
                if self.callbacks.settled_errors.contains(&fi) { self.callbacks.revised_callbacks.insert(fi); }
                self.record_revision(&mut revisions, ng + fi, self.fns[fi].span)?;
                changed = true;
                self.queue_callers(fi, &mut pending);
            }
            if roots && changed { continue; }
            if !self.resolve_callbacks(&mut pending) {
                self.owned.retired.extend(self.callbacks.named_probes.drain());
                let revised = std::mem::take(&mut self.callbacks.revised_callbacks);
                self.retire_owned_shapes(&revised);
                self.callbacks = Callbacks::default();
                return Ok(());
            }
        }
    }

    // Limit revisions of one declaration, not the length of an inference
    // chain. Generated cleanup helpers have fixed signatures and add no fuel.
    fn record_revision(&self, revisions: &mut Vec<usize>, index: usize, span: Span) -> Result<(), Span> {
        let n = self.globals.len() + self.fns.len();
        if revisions.len() < n { revisions.resize(n, 0); }
        revisions[index] += 1;
        if revisions[index] > n - self.drops.helpers.len() { return Err(span); }
        Ok(())
    }

    pub(super) fn infer_call_targs(
        &mut self, ctx: &mut FnCtx, tparams: &[String], (module, params): (usize, &[Param]),
        call: &CallSite<'_>, template: Option<&FnDecl>, preset: &mut FxMap<String, TyId>,
    ) -> Result<Vec<TyId>, DeferredCall> {
        if !call.type_args.is_empty() { return Ok(self.resolve_type_args_ctx(call.arena, ctx, call.type_args, call.span)); }
        let exits = std::mem::take(&mut self.body_exits);
        let (sr, sp, se, ser) = (ctx.report, ctx.in_probe, ctx.used_effects, ctx.raised_errs.clone());
        let sec = ctx.fn_id.map(|f| self.eff_callees[f.0 as usize].len());
        (ctx.report, ctx.in_probe) = (false, true);
        let mut arg_tys = vec![self.types.error; call.args.len()];
        let mut named_fns = Vec::new();
        let mut named_wait = Vec::new();
        let (mut has_inputs, mut has_deferred, mut pending) = (false, false, false);
        // Explicit move parameters can constrain peers. With no parameters, wait for a result hint.
        let deferred = |id| matches!(call.arena.get_expr(id).0, Expr::Lambda { move_captures, params, .. }
            if !*move_captures || params.is_empty() || params.iter().any(|p| p.ty.is_none()));
        for (i, a) in call.args.iter().enumerate() {
            has_inputs |= matches!(call.arena.get_expr(a.value).0, Expr::Lambda { params, .. } if !params.is_empty());
            if deferred(a.value) { has_deferred = true; }
            else {
                // Keep the source schema separate from the provisional pointer type.
                let pattern = matches!(call.arena.get_expr(a.value).0,
                    Expr::Ident(_) | Expr::Field { .. } | Expr::GenericRef { .. }).then(|| {
                    unify::named_payload_pattern(param_type(params, a, i)?)
                }).flatten();
                let probe = pattern.map(|_| (a.value, None));
                let saved = std::mem::replace(&mut self.callbacks.named_arg, probe);
                arg_tys[i] = self.probe_argument(call.arena, ctx, call.id, a.value);
                if let Some((_, Some(fid))) = std::mem::replace(&mut self.callbacks.named_arg, saved) {
                    self.record_caller(ctx, fid);
                    if self.pending_named_errors(fid) && let Some(pattern) = pattern { named_wait.push(pattern); }
                    if named_fns.is_empty() { named_fns.resize(call.args.len(), None); }
                    named_fns[i] = Some(fid);
                }
                pending |= self.contains_void(arg_tys[i]);
            }
        }
        let ret = template.and_then(|t| t.ret.as_ref());
        let errors = template.and_then(|t| t.err_set.as_ref());
        let ret_exp = self.result_shape(ret, call.expected);
        // Record the resolved template. A local function value may shadow a generic name.
        if (sp || !sr) && let Some(TypeExpr::Named(n)) = ret && tparams.contains(n)
            && let Some(max) = template.and_then(|f| Self::literal_call(call, f, n))
        {
            self.callbacks.contextual_calls.insert(call.id, max);
        }
        let mut probed = None;
        if has_deferred && !pending {
            let inp = InferInput {
                arena: call.arena, tparams, params, args: call.args, arg_tys: &arg_tys, ret_exp,
            };
            let bindings = self.infer_bindings(ctx, &inp, preset, call.literal_hint, &named_fns);
            let mut inputs = bindings.inputs.clone();
            probed = Some(bindings);
            if has_inputs { self.provisional_inputs(&inp, &mut inputs); }
            if !inputs.is_empty() { inputs.extend(preset.clone()); }
            let hints = if inputs.is_empty() { &*preset } else { &inputs };
            for (i, a) in call.args.iter().enumerate() {
                if !deferred(a.value) { continue; }
                let hint = param_type(params, a, i).and_then(|ty|
                    self.resolve_fnptr_hint(call.arena, (module, tparams), ty, (hints, preset), call.span));
                arg_tys[i] = self.check_expr(call.arena, ctx, a.value, hint);
                pending |= self.contains_void(arg_tys[i]);
            }
        }
        if !pending {
            for (i, (arg, &ty)) in call.args.iter().zip(&arg_tys).enumerate() {
                let Ty::Struct(sid) = *self.types.get(ty) else { continue };
                let Some(invoke) = self.types.owned_invoke(sid) else { continue };
                let Some(TypeExpr::Closure { owned: true, ret, err_set, .. }) = param_type(params, arg, i) else { continue };
                let pattern = err_set.as_ref().filter(|p| !p.payloads.is_empty());
                if ret.is_none() && pattern.is_none() { continue; }
                self.record_caller(ctx, invoke);
                if let Some(pat) = pattern && self.pending_named_errors(invoke) { named_wait.push(pat); }
                if ret.is_some() { pending |= self.pending_callback(invoke); }
            }
        }
        self.body_exits = exits;
        (ctx.report, ctx.in_probe, ctx.used_effects, ctx.raised_errs) = (sr, sp, se, ser);
        if let (Some(f), Some(len)) = (ctx.fn_id, sec) { self.eff_callees[f.0 as usize].truncate(len); }
        let inp = InferInput {
            arena: call.arena, tparams, params, args: call.args, arg_tys: &arg_tys, ret_exp,
        };
        let defaults = if !pending || !named_wait.is_empty() {
            let mut bindings = if let Some(b) = probed {
                self.bind_deferred(&inp, preset, deferred, &b);
                b
            } else { self.infer_bindings(ctx, &inp, preset, call.literal_hint, &named_fns) };
            if has_inputs || has_deferred || bindings.lifted { self.bind_results(&inp, preset, &mut bindings); }
            bindings.inputs
        } else { FxMap::default() };
        if let Some(partial) = named::missing_payload(&named_wait, tparams, preset)
            .or_else(|| self.missing_named_args(&inp, preset))
        {
            let ty = self.partial_named_call(module, (ret, errors), call, preset, &partial);
            // Receiver bindings alone do not constrain a method's own parameters.
            let args = (errors.is_none() && partial.len() < tparams.len()).then(|| {
                tparams.iter().map(|n| preset.get(n).copied().unwrap_or(self.types.error)).collect()
            });
            return Err(DeferredCall { ty, args });
        }
        if pending {
            if sr {
                for a in call.args {
                    if !deferred(a.value) { self.check_expr(call.arena, ctx, a.value, None); }
                }
                self.value_error(ctx, call.span);
            }
            if !named_wait.is_empty() {
                let missing: Vec<_> = tparams.iter().filter(|n| !preset.contains_key(*n)).map(String::as_str).collect();
                let ty = self.partial_named_call(module, (ret, errors), call, preset, &missing);
                return Err(DeferredCall { ty, args: None });
            }
            return Err(DeferredCall { ty: self.types.void, args: None });
        }
        let args: Vec<_> = tparams.iter().map(|tp| {
            preset.get(tp).copied()
                .or_else(|| self.slot_default(&inp, module, tp))
                .or_else(|| defaults.get(tp).copied())
                .unwrap_or(self.types.u64_)
        }).collect();
        // A later argument can change this result default. Only the call checked
        // with its final hint can supply the body's inferred error payloads.
        if ctx.in_probe && ret.is_some_and(|r| tparams.iter().any(|n| !preset.contains_key(n) && super::mono::mentions(r, n))) {
            preset.extend(tparams.iter().cloned().zip(args));
            let ty = self.partial_named_call(module, (ret, errors), call, preset, &[]);
            if errors.is_none() {
                let callee = *self.closure_bounds.probed_calls.entry(call.id).or_default();
                if let Some(fid) = callee {
                    let f = &self.fns[fid.0 as usize];
                    if f.fallible || !f.errs.is_empty() { self.set_expr_err(call.id, f.errs.clone()); }
                } else if template.is_some_and(|t| t.fallible) {
                    // An open error contract makes '?' propagate even before any tags are known.
                    self.set_expr_err(call.id, ErrSet::new());
                }
            }
            return Err(DeferredCall { ty, args: None });
        }
        Ok(args)
    }

    // Never visit another call or default while inferring a template.
    fn default_atom(&self, arena: &Arena, module: usize, id: ExprId) -> Option<TyId> {
        let (mi, n) = match arena.get_expr(id).0 {
            Expr::Str(_) => return Some(self.types.str_),
            Expr::Bool(_) => return Some(self.types.bool_),
            Expr::Float(_) => return Some(self.types.f64_),
            Expr::Unary { op: UnOp::Neg, inner } => return match arena.get_expr(*inner).0 {
                Expr::Int(v) if *v != 0 => Some(self.types.i64_),
                Expr::Float(_) => Some(self.types.f64_),
                _ => None,
            },
            Expr::Ident(n) if self.has_value(module, n) => (module, n),
            Expr::Ident(n) => (self.find_imported_mod_ro(module, n, Self::has_value).ok()??, n),
            // Type properties and .len can shadow a module with the same name.
            Expr::Field { base, name } if name != "len" && !super::reflect::is_any_type_prop(name) => {
                let Expr::Ident(m) = arena.get_expr(*base).0 else { return None };
                (self.lookup_member_mod(module, m, name)?, name)
            }
            _ => return None,
        };
        let &(ty, _, _) = self.consts[mi].get(n)?;
        if self.hidden(module, mi, n) || self.types.can_widen(ty, self.types.u64_) { return None; }
        // Preserve the historical uint fallback for nonnegative untyped values, including -0.
        (!self.const_untyped[mi].get(n).is_some_and(|v| v.fits(64, false))).then_some(ty)
    }

    // An omitted argument takes precedence over a result that needs optional wrapping.
    fn slot_default(&self, inp: &InferInput<'_>, module: usize, name: &str) -> Option<TyId> {
        if inp.args.len() >= inp.params.len() { return None; }
        for (i, p) in inp.params.iter().enumerate() {
            let Some(id) = p.default else { continue };
            let mut ty = &p.ty;
            while let TypeExpr::Opt(inner) = ty { ty = inner; }
            if !matches!(ty, TypeExpr::Named(n) if n == name) { continue; }
            if inp.args.iter().enumerate().any(|(j, a)| a.name.as_ref().map_or(i == j, |k| k == &p.name)) { continue; }
            if let Some(t) = self.default_atom(inp.arena, module, id) { return Some(t); }
        }
        None
    }

    // Unresolved results are provisionally void. Preserve that marker through
    // projections. Other errors can still resolve with a contextual type.
    pub(super) fn failed_projection(&self, ctx: &FnCtx, base: TyId) -> TyId {
        if !ctx.report && base == self.types.void { base } else { self.types.error }
    }

    pub(super) fn value_error(&mut self, ctx: &FnCtx, span: Span) -> TyId {
        if !ctx.report { return self.types.void; }
        self.report_void_value(span);
        self.types.error
    }

    // Arrays and tuples infer their components from expressions. Leave
    // declared fields, pointees and callback results alone.
    pub(super) fn contains_void(&self, ty: TyId) -> bool {
        fn visit(types: &TypeArena, mut ty: TyId, seen: &mut Vec<StructId>) -> bool {
            while let Ty::Array { inner, .. } = *types.get(ty) { ty = inner; }
            let Ty::Struct(id) = *types.get(ty) else { return ty == types.void };
            let s = &types.structs[id.0 as usize];
            if !s.name.starts_with("__tup$") || seen.contains(&id) { return false; }
            seen.push(id);
            s.fields.iter().any(|f| visit(types, f.ty, seen))
        }
        visit(&self.types, ty, &mut Vec::new())
    }

    pub(super) fn check_argument(&mut self, arena: &Arena, ctx: &mut FnCtx, value: ExprId, (ty, want): (TyId, TyId), param: Option<ClosureArg>, site: Option<super::compat::ArgSite<'_>>) {
        let (expr, span) = arena.get_expr(value);
        if ctx.report && self.contains_void(ty) {
            self.value_error(ctx, span);
        } else if ctx.report && self.is_format_view_ty(want) && ty != want && matches!(expr, Expr::FStr(_))
            && matches!(self.types.get(ty), Ty::Struct(s) if self.is_str_buf(*s))
        {
            self.diags.error("E116", span, super::fstr::format_mismatch(&self.types, want));
        } else {
            let named = ctx.report && param.is_none() && matches!(expr, Expr::Ident(_));
            let before = self.diags.items.len();
            self.closure_use(arena, ctx, value, ty, Some(want), param);
            self.check_compat_at(arena, ctx, value, (ty, want), span, site);
            if named { self.record_callback_argument(arena, ctx, value, (ty, want), before); }
        }
    }

    // A bare T can bind an optional. A structured result can widen into one.
    fn result_shape<'a>(&self, ret: Option<&'a TypeExpr>, exp: Option<TyId>) -> Option<(&'a TypeExpr, TyId)> {
        let (mut ret, mut exp) = ret.zip(exp)?;
        if exp == NO_TY { return None; }
        while let (TypeExpr::Opt(r), Ty::Opt(t)) = (ret, self.types.get(exp)) {
            ret = r;
            exp = *t;
        }
        if !matches!(ret, TypeExpr::Named(_)) { exp = self.types.unwrap_opts(exp); }
        Some((ret, exp))
    }

    fn infer_bindings(
        &self, ctx: &FnCtx, inp: &InferInput<'_>, out: &mut FxMap<String, TyId>,
        literal_hint: bool, named_fns: &[Option<FnId>],
    ) -> unify::Bindings {
        let context = literal_hint && inp.ret_exp.is_some();
        let mut bindings = unify::Bindings::default();
        let mut callbacks = false;
        let mut delayed = false;
        for literals in [false, true] {
            if literals && !delayed { break; }
            for (i, (a, &at)) in inp.args.iter().zip(inp.arg_tys).enumerate() {
                let expr = inp.arena.get_expr(a.value).0;
                callbacks |= matches!(expr, Expr::Lambda { .. });
                let lit = matches!(expr, Expr::Int(_) | Expr::Float(_) | Expr::None);
                if lit && !literals { delayed = true; continue; }
                if literals && !lit && !context { continue; }
                let Some(pt) = param_type(inp.params, a, i) else { continue };
                let complete = literals || !self.contains_void(at);
                let (hintable, number) = self.numeric_hint(ctx, inp, i, pt, context, literals);
                if context && (lit || hintable) && self.infer_hint(inp, pt, at, out, literals) {
                    delayed = true;
                } else if !literals && complete && (number || !bindings.inputs.is_empty())
                    && self.bind_numeric(inp, pt, at, number, out, &mut bindings.inputs) {
                    continue;
                } else if lit == literals {
                    let named = named_fns.get(i).copied().flatten();
                    // A bare T must include the optional when its argument is none.
                    let payload = matches!(expr, Expr::None) && matches!(pt, TypeExpr::Opt(_));
                    bindings.lifted |= matches!(pt, TypeExpr::Opt(_)) && !self.types.is_opt(at) && !matches!(expr, Expr::Int(_));
                    if payload || callbacks && matches!(expr, Expr::Int(_)) {
                        self.match_type_expr(inp.tparams, unify::input_type(pt, expr), at, &mut bindings.inputs);
                    } else if complete {
                        self.match_pattern(inp.tparams, pt, at, Some((inp.arena, expr)), out, Some(&bindings.inputs));
                    }
                    if let Some(fid) = named && let Some(pat) = unify::named_payload_pattern(pt) {
                        self.match_error_payloads(inp.tparams, pat, &self.fns[fid.0 as usize].errs, out);
                    }
                }
            }
            if !literals && !bindings.inputs.is_empty() { self.commit_numeric_inputs(inp, out, &mut bindings, callbacks); }
        }
        if let Some((rte, exp)) = inp.ret_exp { self.match_type_expr(inp.tparams, rte, exp, out); }
        bindings
    }
}

mod unify;
