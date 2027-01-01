//! Generic calls forward effects determined by their concrete type arguments.
pub(super) mod global;
use super::call::CallSite;
use super::collect::Checker;
use super::fx::FnCtx;
use super::{Effects, Expr, FnId, Span, Ty};

// Keep a literal call distinct from a second call that forwards a borrowed value.
// Drops and calls on a supplied closure can carry type-dependent effects.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum EdgeKind { Call, TypeDependent, LiteralStr }

impl Checker<'_> {
    pub(super) fn record_call(&mut self, ctx: &FnCtx, fid: FnId) {
        self.effect_edge(ctx, fid, EdgeKind::Call);
    }

    fn effect_edge(&mut self, ctx: &FnCtx, fid: FnId, kind: EdgeKind) {
        if ctx.report { return; }
        self.record_caller(ctx, fid);
        if let Some(caller) = ctx.fn_id {
            let edges = &mut self.eff_callees[caller.0 as usize];
            let edge = (fid.0 as usize, ctx.in_trust, kind);
            if edges.last() != Some(&edge) && !edges.contains(&edge) { edges.push(edge); }
        }
    }

    // Check inferred signatures at actual cleanup sites, never on a trait query alone.
    pub(super) fn invalid_close(&self, fid: FnId) -> Option<&'static str> {
        for (id, _) in self.close_calls(fid) {
            let sig = &self.fns[id.0 as usize];
            if sig.fallible || !sig.errs.is_empty() {
                return Some("automatic cleanup requires an infallible 'close()'");
            }
            if sig.ret != self.types.void && sig.ret != self.types.error {
                return Some("automatic cleanup requires 'close()' to return void");
            }
        }
        None
    }

    pub(super) fn apply_close(&mut self, ctx: &mut FnCtx, fid: FnId, span: Span, generic_drop: bool) {
        if ctx.report && let Some(msg) = self.invalid_close(fid) {
            self.diags.error("E116", span, msg);
        }
        self.apply_call(ctx, fid, if generic_drop { EdgeKind::TypeDependent } else { EdgeKind::Call });
    }

    pub(super) fn apply_site_call(&mut self, ctx: &mut FnCtx, fid: FnId, call: &CallSite<'_>) {
        let f = &self.fns[fid.0 as usize];
        let literal = !ctx.report && !ctx.in_probe && call.args.len() == 1 && f.params.len() == 1
            && f.params[0].1 == self.types.str_ && f.recv.is_none() && f.recv_enum.is_none()
            && matches!(call.arena.get_expr(call.args[0].value).0, Expr::Str(_))
            && !self.fn_captures.contains_key(&fid);
        let kind = if literal { EdgeKind::LiteralStr }
            else if !ctx.type_subst.is_empty() && self.is_owned_invoke(fid)
                && ctx.type_subst.values().any(|&t| matches!(*self.types.get(t), Ty::Struct(s) if Some(s) == f.recv))
            { EdgeKind::TypeDependent }
            else { EdgeKind::Call };
        self.apply_call(ctx, fid, kind);
    }

    // A locally supplied callback pays only for its own invocations, never for
    // independent cleanup or another callback passed to the same adapter.
    pub(super) fn forwarded_effects(&self, caller: Option<FnId>, callee: usize) -> Effects {
        let Some(mut effects) = self.type_only.get(&callee).copied() else { return Effects::EMPTY };
        if self.owned.invoked.is_empty() { return effects; }
        let Some(args) = self.fn_type_subst.get(&FnId(callee as u32)) else { return effects };
        let inputs = caller.and_then(|id| self.fn_type_subst.get(&id));
        for &ty in args.values() {
            if let Ty::Struct(s) = *self.types.get(ty)
                && let Some(mask) = self.owned.invoked.get(&(callee, s))
                && !inputs.is_some_and(|ts| ts.values().any(|&t| t == ty))
            {
                effects = effects.diff(*mask);
            }
        }
        effects
    }

    pub(super) fn apply_call(&mut self, ctx: &mut FnCtx, fid: FnId, kind: EdgeKind) {
        self.effect_edge(ctx, fid, kind);
        let ci = fid.0 as usize;
        let all = self.fns[ci].effective_effects();
        if let Some(gi) = ctx.effect_global && !ctx.in_probe {
            self.observe_global_call(gi, fid, all, ctx.in_trust);
        }
        if !ctx.type_subst.is_empty() && !ctx.in_probe {
            let derived = if kind == EdgeKind::TypeDependent { all } else { self.forwarded_effects(ctx.fn_id, ci) };
            ctx.type_effects = ctx.type_effects.union(if ctx.in_trust { derived.diff(Effects::MEM) } else { derived });
            ctx.used_effects = ctx.used_effects.union(all.diff(derived));
        } else {
            ctx.used_effects = ctx.used_effects.union(all);
        }
    }

    // A bit also required by an ordinary call or declared by the API stays visible.
    pub(super) fn set_fn_effects(&mut self, fi: usize, plain: Effects, derived: Effects) {
        let f = &mut self.fns[fi];
        f.inferred_effects = plain.union(derived);
        let only = derived.diff(plain).diff(f.declared_effects);
        if !only.is_empty() { self.type_only.insert(fi, only); }
        else if !self.type_only.is_empty() { self.type_only.remove(&fi); }
    }

    pub(super) fn propagate_effects(&mut self) {
        // Reuse the now drained type inference queue flags. An edge wakes
        // its caller even if only the type-dependent classification changed.
        self.dirty.fill(true);
        let mut pending = (0..self.fns.len()).collect::<std::collections::VecDeque<_>>();
        while let Some(fi) = pending.pop_front() {
            self.dirty[fi] = false;
            if self.eff_callees[fi].is_empty() { continue; }
            let prev = self.fns[fi].inferred_effects;
            let auto = self.type_only.get(&fi).copied().unwrap_or(Effects::EMPTY);
            let mono = self.fn_type_subst.contains_key(&FnId(fi as u32));
            let (mut all, mut plain) = (prev, prev.diff(auto));
            let mut changed = false;
            for i in 0..self.eff_callees[fi].len() {
                let (ci, trusted, kind) = self.eff_callees[fi][i];
                let mut ef = self.fns[ci].effective_effects();
                if trusted { ef = ef.diff(Effects::MEM); }
                all = all.union(ef);
                if !mono || ef.is_empty() { continue; }
                let direct = kind == EdgeKind::TypeDependent;
                let derived = if direct { ef } else {
                    Effects(ef.0 & self.forwarded_effects(Some(FnId(fi as u32)), ci).0)
                };
                plain = plain.union(ef.diff(derived));
                if !derived.is_empty() {
                    changed |= self.note_invocations(fi, ci, derived, direct);
                }
            }
            let only = if mono { all.diff(plain).diff(self.fns[fi].declared_effects) } else { auto };
            if !changed && all == prev && only == auto { continue; }
            if only != auto { self.type_only.insert(fi, only); }
            self.fns[fi].inferred_effects = all;
            self.queue_callers(fi, &mut pending);
        }
    }

    // Follow only calls that pass a private implementation's mem effect to the caller.
    fn len_hint(&self, root: usize) -> (&'static str, Option<Span>) {
        if self.len_sites.is_empty() { return ("", None); }
        let mut seen = super::fx::FxSet::default();
        let mut pending = std::collections::VecDeque::from([root]);
        seen.insert(root);
        while let Some(fi) = pending.pop_front() {
            if let Some(&(span, hint)) = self.len_sites.get(&fi) { return (hint, Some(span)); }
            let caller = FnId(fi as u32);
            // An adapter can pass a type-only effect to the caller that supplied
            // the callback. Prefer ordinary edges when they already require mem.
            let plain = self.fn_type_subst.contains_key(&caller)
                && self.type_only.get(&fi).is_none_or(|m| m.0 & Effects::MEM.0 == 0);
            for &(ci, trusted, kind) in self.eff_callees[fi].iter().rev() {
                let f = &self.fns[ci];
                if trusted || !f.is_private || f.inferred_effects.0 & Effects::MEM.0 == 0 { continue; }
                if plain && (kind == EdgeKind::TypeDependent || self.forwarded_effects(Some(caller), ci).0 & Effects::MEM.0 != 0) { continue; }
                if seen.insert(ci) { pending.push_back(ci); }
            }
        }
        ("", None)
    }

    pub(super) fn is_foreign_std_field_target(&self, arena: &crate::ast::Arena, from_mod: usize, mut target: super::ExprId) -> bool {
        for _ in 0..32 {
            match arena.get_expr(target).0 {
                Expr::Field { base, .. } => {
                    let bt = self.expr_ty[base.0 as usize];
                    if bt != super::fx::NO_TY && let Some((sid, _)) = self.types.struct_id_of(bt) && self.is_foreign_std_invariant(from_mod, sid) {
                        return true;
                    }
                    target = *base;
                }
                Expr::Index { base, .. } | Expr::Deref(base) | Expr::Cast { inner: base, .. } => target = *base,
                Expr::Ident(_) => return matches!(self.expr_res.get(&target), Some(super::ExprRes::WithField(_, sid, _)) if self.is_foreign_std_invariant(from_mod, *sid)),
                _ => return false,
            }
        }
        false
    }




    pub(super) fn report_effects(&mut self, arena: &crate::ast::Arena, ctx: &mut FnCtx) {
        // Later effect and target diagnostics cannot affect the already-checked ownership sites.
        if self.legacy_safety_runs != 0 {
            *self.timeline_end = super::scfg::ownership_timeline::prefix(self.diags);
        }
        self.propagate_effects();
        // A closure may acquire effects through calls or implicit cleanup.
        let calls = self.closure_bounds.calls(&self.fns, |id| self.fn_captures.contains_key(&id));
        let mut changed = false;
        for (fid, eff) in self.closure_bounds.charges() {
            let i = fid.0 as usize;
            self.fns[i].inferred_effects = self.fns[i].inferred_effects.union(eff);
            if let Some(mask) = self.type_only.get_mut(&i) { *mask = mask.diff(eff); }
            changed = true;
        }
        if changed || !calls.is_empty() {
            for (caller, callee, trusted) in calls {
                self.link_caller(caller, callee);
                self.eff_callees[caller.0 as usize].push((callee.0 as usize, trusted, EdgeKind::Call));
            }
            self.propagate_effects();
        }
        self.report_late_global_effects();
        for i in 0..self.diags.items.len() {
            if let Some(orig) = &self.diags.items[i].origin
                && orig.reason.is_empty()
                && let Some(tag) = orig.chain.first().and_then(|s| s.strip_prefix("#glob:"))
                && let Some((gis, bs)) = tag.split_once(':')
                && let (Ok(gi), Ok(bits)) = (gis.parse::<usize>(), bs.parse::<u16>())
                && let Some(init) = self.globals[gi].init
            {
                let mi = self.globals[gi].module;
                self.diags.items[i].origin = self.blame_global_effect(arena, mi, init, Effects(bits));
            }
        }
        self.resolve_callback_arguments(arena);
        self.finish_call_views();
        let limits = self.lambda_fns.values().copied().filter(|(id, mask)| {
            !mask.is_empty() && !self.closure_bounds.redirected.contains(id)
        }).collect();
        let used = |fi: usize| self.fns[fi].inferred_effects.diff(self.type_only.get(&fi).copied().unwrap_or(Effects::EMPTY));
        let (uses, bad) = self.closure_bounds.resolve(&self.fns, &self.types, limits, used);
        for sid in bad {
            self.diags.error("E116", arena.get_stmt(sid).1, "incompatible branch types: closure effects differ");
        }
        let mut invalid = Vec::new();
        for (id, forbidden) in uses {
            if forbidden.is_empty() { continue; }
            let f = &self.fns[id.0 as usize];
            let miss = Effects(f.inferred_effects.0 & forbidden.0);
            if !miss.is_empty() { invalid.push((f.span, miss, id, Effects::ENFORCED.diff(forbidden))); }
        }
        invalid.sort_unstable_by_key(|(span, miss, id, _)| (span.file, span.start, miss.0, id.0));
        invalid.dedup_by(|a, b| a.0 == b.0 && a.1 == b.1);
        for (span, miss, id, allowed) in invalid {
            let msg = callback_miss_message(miss, allowed);
            let span = callback_argument_span(ctx, id, miss, allowed).unwrap_or(span);
            if self.diags.items.iter().any(|d| d.code == "E105" && d.span == span && d.msg == msg) { continue; }
            let origin = self.blame_fn_effect(arena, id.0 as usize, miss);
            self.diags.error("E105", span, msg);
            self.diags.items.last_mut().unwrap().origin = origin;
        }
        for (fid, ..) in &self.fn_bodies {
            let fi = fid.0 as usize;
            let f = &self.fns[fi];
            if f.intrinsic.is_some() && (f.inferred_effects.0 & Effects::ENFORCED.0 != 0 || self.fn_calls_extern.contains(fid) || !f.errs.is_empty()) {
                self.diags.error("E012", f.span, "'@intrinsic' requires a pure, infallible body without extern calls");
                continue;
            }
            if f.is_private || f.is_test { continue; }
            let missing = Effects(used(fi).diff(f.declared_effects).0 & Effects::ENFORCED.0);
            if !missing.is_empty() {
                let effects = missing.format();
                let needs_mem = missing.0 & Effects::MEM.0 != 0;
                let (hint, site) = if needs_mem { self.len_hint(fi) } else { ("", None) };
                let origin = self.blame_fn_effect_with_len(arena, fi, missing, site);
                let name = self.clean_fn_label(fi);
                let msg = format!("function '{name}' performs undeclared effect(s): {effects}{hint}");
                if needs_mem {
                    self.diags.error("E105", f.span, msg);
                    let d = self.diags.items.last_mut().unwrap();
                    d.mutation = site;
                    d.origin = origin;
                    continue;
                }
                let (start, at) = self.header_ends.get(fi).copied().unwrap_or_default();
                let prefix = if start == at { " uses " } else { " " };
                super::sigs::emit_insert(self.sm, self.diags, "E105", f.span, msg, at, &format!("{prefix}{effects}"));
                self.diags.items.last_mut().unwrap().origin = origin;
            }
        }
        self.report_forwarded();
        // A generic implementation can acquire effects through implicit cleanup.
        for (idx, (iid, sid, fns)) in self.vtables.iter().enumerate() {
            let iface = &self.types.ifaces[iid.0 as usize];
            for (m, &fid) in iface.methods.iter().zip(fns) {
                let sig = &self.fns[fid.0 as usize];
                let actual = sig.effective_effects().union(self.closure_bounds.ceiling(fid));
                let extra = Effects(actual.0 & Effects::ENFORCED.0).diff(m.effects);
                if extra.is_empty() { continue; }
                let receiver = self.types.intern(Ty::Struct(*sid));
                let iface = &self.types.ifaces[iid.0 as usize];
                let effects = extra.format();
                let msg = format!("method '{}.{}' performs effect(s) '{effects}' not declared on '{}'", self.types.display(receiver), sig.name, iface.name);
                let span = self.expr_iface_box.iter().filter(|&(_, &vt)| vt as usize == idx)
                    .map(|(&id, _)| arena.get_expr(id).1).min_by_key(|s| (s.file.0, s.start));
                let origin = span.map(|_| self.blame_fn_effect(arena, fid.0 as usize, extra).unwrap_or_else(|| crate::span::EffectOrigin {
                    span: sig.span, reason: format!("method effects include '{effects}'"), chain: Vec::new(),
                }));
                self.diags.error("E116", span.unwrap_or(sig.span), msg);
                self.diags.items.last_mut().unwrap().origin = origin;
                break;
            }
        }
    }
}

// A named local can still have its provisional callback type at this call.
pub(super) struct CallbackArgument {
    id: FnId,
    span: Span,
    allowed: Effects,
}

pub(super) fn enforced_effect_limit(allowed: Effects) -> String {
    let allowed = Effects(allowed.0 & Effects::ENFORCED.0);
    if allowed.is_empty() { "no enforced effects".into() } else { format!("only {}", allowed.format()) }
}

fn callback_miss_message(miss: Effects, allowed: Effects) -> String {
    let limit = enforced_effect_limit(allowed);
    format!("closure performs undeclared effect(s): {} (callback permits {limit})", miss.format())
}

fn callback_argument_span(ctx: &FnCtx, id: FnId, miss: Effects, allowed: Effects) -> Option<Span> {
    let mut site = None;
    for arg in ctx.callback_arguments.iter().filter(|a| a.id == id && !miss.diff(a.allowed).is_empty()) {
        if arg.allowed != allowed || site.is_some_and(|s| s != arg.span) { return None; }
        site = Some(arg.span);
    }
    site
}

impl Checker<'_> {
    pub(super) fn record_callback_argument(&mut self, arena: &crate::ast::Arena, ctx: &mut FnCtx,
        value: crate::ast::ExprId, (from, to): (crate::types::TyId, crate::types::TyId), before: usize,
    ) {
        let Some((effects, allowed)) = self.types.get(from).callback_effects(self.types.get(to)) else { return };
        let allowed = Effects(allowed.0 & Effects::ENFORCED.0);
        if allowed == Effects::ENFORCED { return; }
        let Some(id) = self.named_callback_source(arena, ctx, value) else { return };
        let early = Effects(effects.0 & Effects::ENFORCED.0).diff(allowed);
        let span = arena.get_expr(value).1;
        if !early.is_empty() {
            let Some(d) = self.diags.items.get_mut(before).filter(|d| d.code == "E116" && d.span == span && d.origin.is_none()) else { return };
            // Keep the error counted during checking and bind the deferred origin to this row.
            d.origin = Some(crate::span::EffectOrigin {
                span, reason: String::new(), chain: vec![format!("#callback:{}:{}:{}", id.0, allowed.0, early.0)],
            });
        }
        ctx.callback_arguments.push(CallbackArgument { id, span, allowed });
    }

    fn resolve_callback_arguments(&mut self, arena: &crate::ast::Arena) {
        let mut reported = std::collections::BTreeMap::<_, Vec<usize>>::new();
        let mut duplicates = Vec::new();
        for i in 0..self.diags.items.len() {
            let Some((fi, allowed, early)) = self.diags.items[i].origin.as_ref().filter(|o| o.reason.is_empty()).and_then(|o| {
                let (fi, masks) = o.chain.first()?.strip_prefix("#callback:")?.split_once(':')?;
                let (allowed, early) = masks.split_once(':')?;
                Some((fi.parse::<usize>().ok()?, Effects(allowed.parse().ok()?), Effects(early.parse().ok()?)))
            }) else { continue };
            let miss = Effects(self.fns[fi].inferred_effects.0 & Effects::ENFORCED.0).diff(allowed);
            let verified = early.diff(miss).is_empty();
            let origin = if verified { self.blame_fn_effect(arena, fi, miss) } else { None };
            let d = &mut self.diags.items[i];
            d.origin = origin;
            if verified {
                d.code = "E105";
                d.msg = callback_miss_message(miss, allowed);
                let at = (d.span.file, d.span.start, d.span.end);
                let previous = reported.entry(at).or_default();
                if previous.iter().any(|&j| {
                    let other = &self.diags.items[j];
                    let d = &self.diags.items[i];
                    d.msg == other.msg && match (&d.origin, &other.origin) {
                        (Some(a), Some(b)) => a.span == b.span && a.reason == b.reason && a.chain == b.chain,
                        (None, None) => true,
                        _ => false,
                    }
                }) {
                    duplicates.push(i);
                } else {
                    previous.push(i);
                }
            }
        }
        if !duplicates.is_empty() {
            let mut skip = duplicates.into_iter().peekable();
            let mut row = 0;
            self.diags.items.retain(|_| {
                let keep = skip.next_if_eq(&row).is_none();
                row += 1;
                keep
            });
        }
    }
}
