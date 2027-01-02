//! Typed adapters for fallible callbacks. A borrowed environment never changes hands.
use super::collect::Checker;
use super::erased::Helper;
use super::fx::FnCtx;
use super::*;

pub(super) const INVALID_CONTRACT: &str = "fallible callback requires a resolved, nonempty set of error tags";

impl FnSig {
    // An indirect call can reach both infallible sources and sources with a narrower error set.
    pub(super) fn fits_callback_errors(&self, slot: &Ty) -> bool {
        if !self.fallible && self.errs.is_empty() { return true; }
        let (Ty::Closure { errors: Some(contract), .. } | Ty::FnPtr { errors: Some(contract), .. }) = slot else { return false };
        contract.closed_tags().is_some_and(|tags| self.errs.fits(tags))
    }
}

impl Checker<'_> {
    pub(super) fn callback_tags(&self, ty: TyId) -> Option<&ErrSet> {
        let (Ty::Closure { errors, .. } | Ty::FnPtr { errors, .. }) = self.types.get(ty) else { return None };
        errors.as_deref()?.closed_tags()
    }

    pub(super) fn borrowed_type(&mut self, sig: TyId, errors: Option<CallableErrors>, span: Span, report: bool) -> TyId {
        let Some(contract) = errors.filter(|e| e.closed_tags().is_some()) else {
            if report { self.diags.error("E116", span, INVALID_CONTRACT); }
            return self.types.error;
        };
        if !self.callable_contract_fits(sig, contract.closed_tags()) {
            self.mono_error(span, report, "fallible callback type exceeds the type complexity limit");
            return self.types.error;
        }
        let mut ty = self.types.get(sig).clone();
        let (Ty::Closure { errors, .. } | Ty::FnPtr { errors, .. }) = &mut ty else { unreachable!() };
        *errors = Some(Box::new(contract));
        self.types.intern(ty)
    }

    pub(super) fn inferred_type(&mut self, sig: TyId, errs: ErrSet, span: Span, report: bool) -> TyId {
        if errs.is_empty() { return sig; }
        if errs.iter().any(|tag| errs.payload(tag) == Some(self.types.error)) {
            return if report { self.types.error } else { sig };
        }
        let ty = self.borrowed_type(sig, Some(CallableErrors::Closed(errs)), span, report);
        if !report && ty == self.types.error { sig } else { ty }
    }

    // A generic callback slot may need the lambda's errors to resolve its types.
    pub(super) fn probe_callback_type(&mut self, sig: TyId, errs: ErrSet, span: Span) -> TyId {
        if errs.has_payloads() { self.inferred_type(sig, errs, span, false) } else { sig }
    }

    // Measure the resolved result without interning its adapter types before lowering.
    pub(super) fn check_callback_result(&mut self, ty: TyId, ret: TyId, span: Span) {
        let Some(tags) = self.callback_tags(ty).or_else(|| self.invoke_errors(ty)) else { return };
        let mut layout = Layout { size: 0, align: 1 };
        if ret != self.types.void { layout.push_field(self.types.layout(ret).optional()); }
        layout.push_field(self.types.layout(self.types.u64_));
        for payload in tags.payload_types() { layout.push_field(self.types.layout(payload).optional()); }
        if layout.padded().size > MAX_TYPE_BYTES { self.inline_limit_error(span, false); }
    }

    // The caller and every adapter use the slot's schema. A narrower source
    // can have different tag positions and a different set of payload types.
    pub(super) fn callback_result(&mut self, ret: TyId, errors: &ErrSet, span: Span) -> TyId {
        if !errors.has_payloads() {
            if ret == self.types.void { return self.types.u64_; }
            let value = self.types.opt(ret);
            return self.intern_tuple(&[value, self.types.u64_], span);
        }
        let mut parts = Vec::new();
        if ret != self.types.void { parts.push(self.types.opt(ret)); }
        parts.push(self.types.u64_);
        for ty in errors.payload_types() { parts.push(self.types.opt(ty)); }
        self.intern_tuple(&parts, span)
    }

    pub(super) fn pointer_callback(&mut self, ctx: &mut FnCtx, id: ExprId, fid: FnId, expected: Option<TyId>, span: Span) -> Option<TyId> {
        self.apply_call(ctx, fid, super::effects::EdgeKind::Call);
        let f = &self.fns[fid.0 as usize];
        if f.recv.is_some() || f.recv_enum.is_some() { return None; }
        let named_schema = self.callbacks.note_named_arg(id, fid);
        let to = if let Some(ty) = expected {
            let to = self.types.unwrap_opts(ty);
            if to == self.types.error && self.rejected_callback_contract(id) { return Some(to); }
            let Ty::FnPtr { params, ret, errors: Some(_) } = self.types.get(to) else { return None };
            if f.params.len() != params.len() || f.ret != *ret
                || !f.params.iter().zip(params).all(|((_, given, _), &slot)| self.types.fn_param_accepts(*given, slot)) {
                return None;
            }
            to
        } else {
            // A declared schema unifies its payloads independently of this raw type.
            if named_schema { return None; }
            // An unconstrained slot must not specialize against a partial error set.
            if self.pending_named_errors(fid) { return Some(self.types.void); }
            let errs = self.fns[fid.0 as usize].errs.clone();
            if errs.is_empty() { return None; }
            let sig = self.fn_ptr_ty(fid);
            if sig == self.types.void { return Some(sig); }
            let to = self.inferred_type(sig, errs, span, ctx.report);
            if to == self.types.error || to == sig { return Some(to); }
            if ctx.report && !ctx.in_probe { self.check_callback_result(to, self.fns[fid.0 as usize].ret, span); }
            to
        };
        if ctx.report && !ctx.in_probe {
            let thunk = self.callback_thunk(fid, to, span);
            self.erased.callback_sites.insert(id, (fid, thunk));
            self.expr_res.insert(id, ExprRes::FnVal(fid));
        }
        Some(to)
    }

    pub(super) fn callback_thunk(&mut self, target: FnId, to: TyId, span: Span) -> FnId {
        if let Some(&tid) = self.erased.fn_thunks.get(&(target, to)) { return tid; }
        let f = &self.fns[target.0 as usize];
        let (module, eff) = (f.module, f.effective_effects().union(self.closure_bounds.ceiling(target)));
        let (params, ret, closure) = match self.types.get(to).clone() {
            Ty::Closure { params, ret, .. } => (params, ret, true),
            Ty::FnPtr { params, ret, .. } => (params, ret, false),
            _ => unreachable!(),
        };
        let mut args = Vec::with_capacity(params.len() + usize::from(closure));
        if closure { args.push(("__env".to_string(), self.types.ptr(false, self.types.u8_), false)); }
        args.extend(params.into_iter().enumerate().map(|(i, t)| (format!("p${i}"), t, false)));
        let ctx = FnCtx { module, ..Default::default() };
        let name = format!("__callback_{}", self.fns.len());
        let tid = self.register_lambda(&ctx, &[], span, name, args, Some(ret));
        self.fns[tid.0 as usize].inferred_effects = eff;
        self.link_caller(tid, target);
        self.eff_callees[tid.0 as usize].push((target.0 as usize, false, super::effects::EdgeKind::Call));
        self.erased.generated.insert(tid);
        self.erased.bodies.push((tid, Helper::FnThunk(target, Some(to))));
        self.erased.fn_thunks.insert((target, to), tid);
        tid
    }

    pub(super) fn read_callback(&mut self, ctx: &FnCtx, id: ExprId, callee: ExprId, ty: TyId, span: Span) {
        if !self.erased.sites.insert(id) { return; }
        let (reader, result, raw) = if let Some(&entry) = self.erased.readers.get(&ty) { entry } else {
            let mut slot = self.types.get(ty).clone();
            let (Ty::Closure { ret, errors, .. } | Ty::FnPtr { ret, errors, .. }) = &mut slot else { unreachable!() };
            let tags = self.callback_tags(ty).unwrap().clone();
            let result = self.callback_result(*ret, &tags, span);
            let ret = std::mem::replace(ret, result);
            *errors = None;
            let raw = self.types.intern(slot);
            let caller = FnCtx { module: ctx.module, ..Default::default() };
            let name = format!("__read_callback_{}", self.fns.len());
            let reader = self.register_lambda(&caller, &[], span, name, vec![("raw".into(), result, false)], Some(ret));
            let f = &mut self.fns[reader.0 as usize];
            f.fallible = true;
            f.errs_explicit = Some(tags.clone());
            f.errs = tags;
            self.erased.generated.insert(reader);
            self.erased.bodies.push((reader, Helper::ReadCallback(result)));
            self.erased.readers.insert(ty, (reader, result, raw));
            (reader, result, raw)
        };
        self.erased.read_sites.push((id, callee, raw, result, reader));
    }
}
