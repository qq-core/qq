use super::*;
use crate::check::mono::mentions;

pub(in crate::check) struct DeferredCall {
    pub(in crate::check) ty: TyId,
    pub(in crate::check) args: Option<Vec<TyId>>,
}

pub(super) fn missing_payload<'a>(
    patterns: &[&ErrSetExpr], tparams: &'a [String], args: &FxMap<String, TyId>,
) -> Option<Vec<&'a str>> {
    if patterns.is_empty() { return None; }
    let missing: Vec<_> = tparams.iter().filter(|n| !args.contains_key(*n)).map(String::as_str).collect();
    patterns.iter().any(|pat| pat.payloads.iter().any(|(_, ty, _)| missing.iter().any(|n| mentions(ty, n))))
        .then_some(missing)
}

impl Checker<'_> {
    pub(in crate::check) fn probing_named_types(&self) -> bool { self.callbacks.probe_named_types }

    pub(in crate::check) fn probe_named_call(
        &mut self, ctx: &FnCtx, call: &CallSite<'_>, deferred: &DeferredCall,
        instantiate: impl FnOnce(&mut Self, &[TyId]) -> Option<FnId>,
    ) -> Option<TyId> {
        let args = deferred.args.as_deref()?;
        let saved = std::mem::replace(&mut self.callbacks.in_named_probe, true);
        let fid = instantiate(self, args);
        self.callbacks.in_named_probe = saved;
        let fid = fid?;
        self.callbacks.named_probes.insert(fid);
        if let Some(caller) = ctx.fn_id { self.link_caller(caller, fid); }
        let probe = &self.fns[fid.0 as usize];
        if probe.fallible || !probe.errs.is_empty() { self.set_expr_err(call.id, probe.errs.clone()); }
        Some(deferred.ty)
    }

    pub(in crate::check) fn named_signature<T>(
        &mut self, fid: FnId, subst: &FxMap<String, TyId>, build: impl FnOnce(&mut Self) -> T,
    ) -> T {
        let probe = self.callbacks.in_named_probe && subst.values().any(|&ty| self.unresolved_named_arg(ty));
        if probe { self.callbacks.named_probes.insert(fid); }
        let saved = std::mem::replace(&mut self.callbacks.probe_named_types, probe);
        let result = build(self);
        self.callbacks.probe_named_types = saved;
        result
    }

    pub(in crate::check) fn unresolved_named_arg(&self, ty: TyId) -> bool {
        if ty == self.types.error { return true; }
        if ty == NO_TY { return false; }
        let has_error = |ty| self.unresolved_named_arg(ty);
        match self.types.get(ty) {
            Ty::Ptr { inner, .. } | Ty::Slice { inner, .. } | Ty::Array { inner, .. } | Ty::Opt(inner) =>
                has_error(*inner),
            Ty::FnPtr { params, ret, errors } | Ty::Closure { params, ret, errors, .. } =>
                has_error(*ret) || params.iter().copied().any(has_error)
                    || errors.as_deref().is_some_and(|e| e.payload_types().any(has_error)),
            Ty::Struct(s) => {
                let info = &self.types.structs[s.0 as usize];
                if let Some((_, _, args)) = &info.generic_origin { args.iter().copied().any(has_error) }
                else { info.name.starts_with("__tup$") && info.fields.iter().any(|f| has_error(f.ty)) }
            }
            Ty::Enum(e) => self.types.enums[e.0 as usize].generic_origin.as_ref()
                .is_some_and(|(_, _, args)| args.iter().copied().any(has_error)),
            _ => false,
        }
    }

    pub(super) fn missing_named_args<'a>(
        &self, inp: &InferInput<'a>, args: &FxMap<String, TyId>,
    ) -> Option<Vec<&'a str>> {
        if !self.callbacks.in_named_probe { return None; }
        // A probe can pass an unresolved payload or its callable to another generic.
        for (i, (arg, &ty)) in inp.args.iter().zip(inp.arg_tys).enumerate() {
            if !self.unresolved_named_arg(ty) { continue; }
            let slot = arg.name.as_ref().and_then(|n| inp.params.iter().position(|p| p.name == *n)).unwrap_or(i);
            let Some(param) = inp.params.get(slot) else { continue };
            if inp.tparams.iter().any(|n| !args.contains_key(n) && mentions(&param.ty, n)) {
                return Some(inp.tparams.iter().filter(|n| !args.contains_key(*n)).map(String::as_str).collect());
            }
        }
        None
    }

    pub(in crate::check) fn pending_named_errors(&mut self, fid: FnId) -> bool {
        let i = fid.0 as usize;
        if !self.callbacks.probing || i < self.callbacks.from || self.fns[i].errs_explicit.is_some()
            || self.callbacks.settled_errors.contains(&i)
        {
            return false;
        }
        self.callbacks.pending_errors.insert(i);
        true
    }

    // A caller can use the known portion of the declared signature while its
    // callback is still being inferred. Do not materialize a generic body yet.
    pub(super) fn partial_named_call(
        &mut self, module: usize, (ret, errors): (Option<&TypeExpr>, Option<&ErrSetExpr>),
        call: &CallSite<'_>, args: &FxMap<String, TyId>, missing: &[&str],
    ) -> TyId {
        if let Some(errors) = errors {
            let set = self.resolve_err_set_partial(call.arena, module, errors, call.span, args, missing);
            self.set_expr_err(call.id, set);
        }
        ret.map_or(self.types.void, |r| {
            // Outer generic calls already wait for an unknown return. An error would let them default.
            if missing.iter().any(|n| mentions(r, n)) { self.types.void }
            else { self.resolve_type_impl(call.arena, module, r, call.span, Some(args), false) }
        })
    }

    // Wait for callback results and inferred error schemas before specializing.
    // Release leaf callbacks first, since a producer may itself consume one.
    pub(super) fn resolve_callbacks(&mut self, pending: &mut std::collections::VecDeque<usize>) -> bool {
        if self.callbacks.pending.is_empty() && self.callbacks.pending_errors.is_empty() { return false; }
        let mut wait: Vec<_> = self.callbacks.pending.iter().copied().filter(|&i| self.contains_void(self.fns[i].ret))
            .chain(self.callbacks.pending_errors.iter().copied()).collect();
        if wait.is_empty() { return false; }
        wait.sort_unstable();
        wait.dedup();
        if wait.len() > 1 {
            let mut blocked = vec![false; self.fns.len()];
            let mut stack = Vec::new();
            let mut visit = |i: usize, blocked: &mut [bool]| {
                stack.push(i);
                while let Some(k) = stack.pop() {
                    for &id in &self.callers[k] {
                        let c = id as usize;
                        if !std::mem::replace(&mut blocked[c], true) { stack.push(c); }
                    }
                }
            };
            for &(g, i) in &self.callbacks.globals {
                if self.contains_void(self.globals[g].ty) && !std::mem::replace(&mut blocked[i], true) {
                    visit(i, &mut blocked);
                }
            }
            let mut root = wait[0];
            for &i in &wait {
                if !blocked[i] { root = i; visit(i, &mut blocked); }
            }
            // In a cycle the last untouched root belongs to a source component.
            wait.retain(|&i| !blocked[i] || (self.callbacks.ready(i) && !self.callbacks.pending_errors.contains(&i)));
            if wait.is_empty() { wait.push(root); }
        }
        for i in wait {
            if self.contains_void(self.fns[i].ret) && self.callbacks.pending.remove(&i) { self.callbacks.settle(i); }
            if self.callbacks.pending_errors.remove(&i) { self.callbacks.settled_errors.insert(i); }
            self.queue_callers(i, pending);
        }
        true
    }
}
