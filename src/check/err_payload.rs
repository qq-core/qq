//! Structural errors widen only when each escaping member has the same type.
use super::{collect::Checker, fx::*, sigs::emit_insert, *};
use super::{safety_state::{SCtx, State}, safety_sum::SafetySummaries};
use crate::ast::visit::Visit;

mod try_edits;

struct Initializer<'a> {
    arena: &'a Arena,
    locals: Vec<&'a str>,
    errors: &'a FxMap<ExprId, ErrSet>,
    typed: bool,
}

impl<'a> Visit<'a> for Initializer<'a> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}

    fn expr(&mut self, id: ExprId) {
        if self.typed { return; }
        let expr = self.arena.get_expr(id).0;
        if self.errors.get(&id).is_some_and(ErrSet::has_payloads) { self.typed = true; }
        else if !matches!(expr, Expr::Lambda { .. }) { self.children(expr); }
    }
}

impl Checker<'_> {
    pub(super) fn qualified_payload_labels(&self, actual: TyId, expected: TyId) -> Option<(String, String)> {
        let module = |mi: usize| self.modules.get(mi).map(|m| m.name.as_str());
        let a = self.types.display_qualified(actual, &module);
        let b = self.types.display_qualified(expected, &module);
        (a != b).then_some((a, b))
    }

    fn conflict_labels(&self, tag: &str, ty: Option<TyId>, prev: Option<TyId>) -> (String, String) {
        let (mut actual, mut previous) = (ty.map(|t| self.types.display(t)), prev.map(|t| self.types.display(t)));
        if let (Some(a), Some(b)) = (ty, prev) && actual == previous
            && let Some((a, b)) = self.qualified_payload_labels(a, b)
        { (actual, previous) = (Some(a), Some(b)); }
        let label = |name: Option<String>| name.map_or_else(|| tag.to_owned(), |name| format!("{tag}({name})"));
        (label(actual), label(previous))
    }

    fn conflict(&mut self, tag: &str, prev: (Option<TyId>, Span), ty: Option<TyId>, span: Span) {
        let (actual, previous) = self.conflict_labels(tag, ty, prev.0);
        let loc = self.sm.get(prev.1.file);
        let line = loc.line_number(prev.1.start);
        self.diags.error("E116", span, format!("error '{actual}' conflicts with '{previous}' at {}:{line}. Use a different tag or remap the error in a handler", loc.name));
    }

    fn insert_member(&mut self, set: &mut ErrSet, tag: &str, ty: Option<TyId>, span: Span, report: bool) {
        if let Some(prev) = set.member(tag) {
            let unknown = Some(self.types.error);
            if prev.0 == unknown && ty != unknown { set.add(tag, ty, span); }
            else if prev.0 != ty && ty != unknown && report { self.conflict(tag, prev, ty, span); }
        } else { set.add(tag, ty, span); }
    }

    pub(super) fn resolve_err_set(&mut self, arena: &Arena, mi: usize, expr: &ErrSetExpr, span: Span, subst: Option<&FxMap<String, TyId>>, register: bool) -> ErrSet {
        self.resolve_err_set_impl(arena, mi, expr, span, subst, (register, !self.probing_named_types()))
    }

    pub(super) fn resolve_err_set_impl(
        &mut self, arena: &Arena, mi: usize, expr: &ErrSetExpr, span: Span,
        subst: Option<&FxMap<String, TyId>>, mode: (bool, bool),
    ) -> ErrSet {
        self.expand_err_set(mi, expr, span, mode, |this, te, at| {
            Some(this.resolve_type_impl(arena, mi, te, at, subst, mode.1))
        }).0
    }

    pub(super) fn resolve_err_set_partial(
        &mut self, arena: &Arena, mi: usize, expr: &ErrSetExpr, span: Span,
        subst: &FxMap<String, TyId>, missing: &[&str],
    ) -> ErrSet {
        self.expand_err_set(mi, expr, span, (false, false), |this, te, at| {
            Some(if missing.iter().any(|n| super::mono::mentions(te, n)) { this.types.error }
                else { this.resolve_type_impl(arena, mi, te, at, Some(subst), false) })
        }).0
    }

    // Layout can intern provisional empty signatures before resolving aliases.
    // Revisit only committed source sites, including uninstantiated generics.
    pub(super) fn unsupported_callable_site(&mut self, arena: &Arena) -> bool {
        if arena.callable_sites.is_empty() { return false; }
        let files: FxMap<_, _> = self.modules.iter().enumerate().map(|(i, m)| (m.file, i)).collect();
        arena.callable_sites.iter().any(|(span, expr)| {
            let (Some(expr), Some(&mi)) = (expr, files.get(&span.file)) else { return true };
            // A generic payload can depend on its specialization. Only its tag matters here.
            let (set, resolved) = self.expand_err_set(mi, expr, *span, (false, false), |_, _, _| None);
            !resolved || set.is_empty()
        })
    }

    fn expand_err_set(
        &mut self, mi: usize, expr: &ErrSetExpr, span: Span, (register, report): (bool, bool),
        mut resolve_payload: impl FnMut(&mut Self, &TypeExpr, Span) -> Option<TyId>,
    ) -> (ErrSet, bool) {
        let mut resolved = true;
        let mut set = ErrSet::new();
        let mut reported_aliases: FxSet<&str> = FxSet::default();
        let mut payloads = expr.payloads.iter().peekable();
        for (i, tag) in expr.add.iter().enumerate() {
            if let Some((_, te, at)) = payloads.next_if(|(idx, _, _)| *idx == i) {
                let Some(mut ty) = resolve_payload(self, te, *at) else { set.insert(tag.clone()); continue };
                if ty == self.types.void {
                    if report { self.diags.error("E116", *at, "an error payload cannot be void, use the bare tag"); }
                    ty = self.types.error;
                }
                if register { self.register_tag_checked(tag, *at, true); }
                self.insert_member(&mut set, tag, Some(ty), *at, report);
                continue;
            }
            let report_alias = register && reported_aliases.insert(tag.as_str());
            match self.lookup_err_alias_any(mi, tag, span, report_alias) {
                Some(Some(alias)) => {
                    for t in &alias {
                        let (ty, origin) = alias.member(t).unwrap();
                        self.insert_member(&mut set, t, ty, origin, report);
                    }
                }
                Some(None) => resolved = false,
                None => {
                    if register { self.register_tag_checked(tag, span, true); }
                    self.insert_member(&mut set, tag, None, span, report);
                }
            }
        }
        for t in &expr.sub {
            let report_alias = register && reported_aliases.insert(t.as_str());
            match self.lookup_err_alias_any(mi, t, span, report_alias) {
                Some(Some(alias)) => for tag in &alias { set.remove(tag); },
                Some(None) => resolved = false,
                None => set.remove(t),
            }
        }
        (set, resolved)
    }

    fn raise(&mut self, ctx: &mut FnCtx, tag: &str, ty: Option<TyId>, span: Span) {
        if ctx.report && let Some(fid) = ctx.fn_id
            && let Some(allowed) = &self.fns[fid.0 as usize].errs_explicit
            && let Some(prev) = allowed.member(tag) && prev.0 != ty && ![ty, prev.0].contains(&Some(self.types.error))
        {
            if let (None, Some(required)) = (ty, prev.0) {
                let loc = self.sm.get(prev.1.file);
                let line = loc.line_number(prev.1.start);
                self.diags.error("E116", span, format!(
                    "error '{tag}' requires a payload of type '{}' (declared at {}:{line}). \
                     Use 'fail {tag}(value)' or catch and remap the error",
                    self.types.display(required), loc.name,
                ));
            } else {
                self.conflict(tag, prev, ty, span);
            }
            return;
        }
        self.insert_member(&mut ctx.raised_errs, tag, ty, span, ctx.report);
    }

    pub(super) fn propagate_errors(&mut self, ctx: &mut FnCtx, errs: &ErrSet, span: Span) {
        for tag in errs { self.raise(ctx, tag, errs.payload(tag), span); }
    }

    pub(super) fn check_fail(&mut self, arena: &Arena, ctx: &mut FnCtx, sid: StmtId, tag: &str, span: Span) {
        if ctx.in_defer && ctx.report { self.diags.error("E116", span, "'fail' cannot exit a 'defer' block"); }
        self.register_tag_checked(tag, span, ctx.report);
        let ty = arena.fail_payloads.get(&sid).map(|&e| {
            let declared = ctx.fn_id.and_then(|fid| {
                let errors = self.fns[fid.0 as usize].errs_explicit.as_ref().or_else(|| {
                    let &ty = self.erased.callback_error_types.get(&fid)?;
                    self.callback_tags(ty).or_else(|| self.invoke_errors(ty))
                });
                errors?.member(tag)
            });
            let expected = declared.and_then(|(ty, _)| ty);
            let ty = self.check_expr(arena, ctx, e, expected);
            if ty == self.types.void {
                if ctx.report {
                    let reason = "an error payload cannot be void";
                    let msg = match expected {
                        Some(want) if want != self.types.error && want != self.types.void => {
                            let label = self.types.display(want);
                            if label.contains("<err>") { reason.into() }
                            else { format!("{reason}. Supply a value of type '{label}'") }
                        }
                        Some(_) => reason.into(),
                        None if declared.is_some() => format!("{reason}. Use the bare tag"),
                        None => format!("{reason}. Supply a value or use a bare tag consistently"),
                    };
                    self.diags.error("E116", arena.get_expr(e).1, msg);
                }
                return self.types.error;
            }
            if ctx.report && ty != self.types.error {
                if declared.is_none() && ctx.fn_id.is_some_and(|id| self.fns[id.0 as usize].errs_explicit.is_some())
                    && ctx.lookup(tag).is_none() && ctx.lookup_capture(tag).is_none()
                {
                    let mi = ctx.module;
                    let owner = if self.has_callable(mi, tag) { Some(mi) }
                        else { self.find_imported_mod_ro(mi, tag, Self::has_callable).ok().flatten() };
                    ctx.ambiguous_fail |= owner.is_some_and(|m| !self.global_map[m].contains_key(tag));
                }
                let (expr, site) = arena.get_expr(e);
                let literal = ty == self.types.str_ && (matches!(expr, Expr::Str(_)) || matches!(self.expr_res.get(&e), Some(ExprRes::ConstStr(_))));
                if !literal && !self.is_send_expr_ty(e) {
                    self.diags.error("E116", site, "error payloads must be self-contained values or static text. Copy the borrowed data into an owner");
                }
            }
            ty
        });
        self.raise(ctx, tag, ty, span);
    }

    pub(super) fn report_missing_errors(&mut self, ctx: &FnCtx, fid: FnId, sig_span: Span) {
        let fi = fid.0 as usize;
        let f = &self.fns[fi];
        let allowed = f.errs_explicit.as_ref().unwrap();
        let mut tags = String::new();
        let mut may_fix = true;
        for tag in ctx.raised_errs.difference(allowed) {
            if !tags.is_empty() { tags.push('|'); }
            tags.push_str(tag);
            if let Some(ty) = ctx.raised_errs.payload(tag) {
                let edit_label = if f.is_mono { None } else {
                    self.types.display_for_edit(
                        ty, &|owner, name| self.type_repair_name(f.module, owner, name),
                        &|tag| self.bare_error_tag(f.module, tag),
                    )
                };
                may_fix &= edit_label.is_some();
                let label = edit_label.unwrap_or_else(|| self.types.display(ty));
                if label.contains("<err>") { may_fix = false; }
                else {
                    tags.push('(');
                    tags.push_str(&label);
                    tags.push(')');
                }
            } else { may_fix &= self.bare_error_tag(f.module, tag); }
            if self.excluded.get(&fid).is_some_and(|set| set.contains(tag)) { may_fix = false; }
        }
        if tags.is_empty() { return; }
        if ctx.ambiguous_fail {
            may_fix = false;
            tags.push_str(". 'fail name(x)' raises the tag 'name'. Call a helper with 'fail tag(helper(x))'");
        }
        let msg = format!("function '{}' raises undeclared error(s): {tags}", f.display_name(&self.types));
        if may_fix {
            let at = self.header_ends.get(fi).map_or(0, |h| h.0);
            emit_insert(self.sm, self.diags, "E104", sig_span, msg, at, &format!("|{tags}"));
        } else {
            self.diags.error("E104", sig_span, msg);
        }
    }

    // A global has no caller to own catch bindings. After checking the source
    // initializer in its original scope, give it an ordinary cleanup frame.
    pub(super) fn payload_initializer(&mut self, arena: &mut Arena, ctx: &mut FnCtx, gi: usize) {
        if self.diags.has_errors() || (!arena.has_payload_type && arena.fail_payloads.is_empty()) { return; }
        let g = &self.globals[gi];
        let Some(init) = g.init else { return };
        let (module, ty, span) = (g.module, g.ty, arena.get_expr(init).1);
        if ctx.raised_errs.has_payloads() {
            self.diags.error("E112", span, "a global initializer must handle typed errors with 'catch'");
            return;
        }
        let mut scan = Initializer { arena, locals: Vec::new(), errors: &self.expr_err, typed: false };
        scan.expr(init);
        if !scan.typed { return; }
        let name = format!("__qq_init${gi}");
        let body = [arena.stmt(Stmt::Expr(init), span)];
        let fid = self.register_lambda(ctx, &body, span, name.clone(), Vec::new(), Some(ty));
        self.fn_map[module].insert(name.clone(), fid);
        self.fns[fid.0 as usize].is_mono = true;
        self.check_fn(arena, ctx, fid.0 as usize, false);
        self.flush_pending_mono(arena);
        let callee = arena.expr(Expr::Ident(name), span);
        let call = arena.expr(Expr::Call { callee, args: Vec::new(), type_args: Vec::new() }, span);
        // Preserve any bare tags which still escape the original initializer.
        let call = if self.fns[fid.0 as usize].fallible { arena.expr(Expr::Try(call), span) } else { call };
        self.expr_ty.resize(arena.exprs.len(), NO_TY);
        self.expr_has_err.resize(arena.exprs.len(), false);
        self.globals[gi].init = Some(call);
        self.check_global_init(arena, ctx, gi, true);
    }

    // The host reports the tag and drops any payload that actually escapes.
    pub(super) fn check_entry_drops(&mut self, arena: &Arena, ctx: &mut FnCtx, fi: usize) {
        let sig = &self.fns[fi];
        if !sig.is_test && (!sig.is_main() || Some(sig.id) != FnSig::main_id(&self.fns)) { return; }
        let span = sig.span;
        for ty in ctx.raised_errs.payload_types() {
            if ty != self.types.error && let Some(method) = self.lookup_close_fn(arena, ty, span, ctx.report) {
                self.apply_close(ctx, method, span, false);
            }
        }
    }

    // A close can write globals before the selected handler runs. Keep
    // disjoint handlers separate until their states join after the catch.
    pub(super) fn invalidate_discard(
        &mut self, arena: &Arena, (id, arm): (ExprId, Option<usize>), sum: &SafetySummaries,
        sc: &mut SCtx, st: &mut State,
    ) {
        let mut mask = 0;
        for &(at, method) in self.drops.implicit.discards(id) {
            if arm == at { mask |= self.close_globals_mask(sum, method); }
        }
        if mask != 0 { self.invalidate_globals(sc, st, mask, None, id.0 | (1 << 30), arena.get_expr(id).1); }
    }

    pub(super) fn discard_errors(
        &mut self, arena: &Arena, ctx: &mut FnCtx, errs: &ErrSet, arm: Option<(usize, &CatchArm)>, id: ExprId,
    ) {
        let span = arena.get_expr(id).1;
        for tag in errs {
            if arm.is_some_and(|(_, a)| !a.tags.is_empty() && !a.tags.contains(tag)) { continue; }
            if let Some(ty) = errs.payload(tag) && ty != self.types.error
                && let Some(fid) = self.lookup_close_fn(arena, ty, span, ctx.report)
            {
                if ctx.report {
                    self.drops.implicit.record_discard(id, arm.map(|(ai, _)| ai), fid, ctx.fn_id);
                }
                self.apply_close(ctx, fid, span, false);
            }
        }
    }

    fn unavailable_catch_tag(&self, tag: &str, rem: &ErrSet, inner: ExprId, earlier: &[CatchArm]) -> String {
        let original = self.expr_err.get(&inner);
        let open = self.expr_has_err[inner.0 as usize] && original.is_none_or(ErrSet::is_empty);
        if original.is_some_and(|set| set.contains(tag))
            || (open && earlier.iter().any(|arm| arm.tags.is_empty() || arm.tags.iter().any(|name| name == tag)))
        {
            return format!("error tag '{tag}' was already handled by an earlier arm");
        }
        if open {
            return format!("cannot bind a payload for '{tag}' without a known payload type");
        }
        let mut message = format!("error tag '{tag}' is not raised by this expression");
        if !rem.is_empty() {
            let available = rem.iter().map(String::as_str).collect::<Vec<_>>().join("|");
            message.push_str(&format!(". Available tags are '{available}'"));
        }
        message
    }

    fn catch_payload_mismatch(&self, (first, expected): (&str, TyId), (tag, actual): (&str, TyId)) -> String {
        if expected == self.types.error || actual == self.types.error {
            return "a payload binding requires every matched tag to carry the same payload type".into();
        }
        let (mut a, mut b) = (self.types.display(expected), self.types.display(actual));
        if a == b {
            let module = |mi: usize| self.modules.get(mi).map(|m| m.name.as_str());
            (a, b) = (self.types.display_qualified(expected, &module), self.types.display_qualified(actual, &module));
        }
        format!("'{first}({a})' and '{tag}({b})' have different payload types. Give them separate catch arms")
    }

    pub(super) fn catch_ty(
        &mut self, arm: &CatchArm, rem: &ErrSet, inner: ExprId, earlier: &[CatchArm], span: Span, report: bool,
    ) -> TyId {
        if !arm.is_payload { return self.types.str_; }
        let mut first = None;
        for tag in &arm.tags {
            let Some((Some(ty), _)) = rem.member(tag) else {
                if report {
                    let message = if rem.contains(tag) {
                        let hint = if arm.tags.len() == 1 { "Remove the payload binding" }
                            else { "Give this tag a separate arm without a payload binding" };
                        format!("error tag '{tag}' carries no payload. {hint}")
                    } else { self.unavailable_catch_tag(tag, rem, inner, earlier) };
                    self.diags.error("E116", span, message);
                }
                return self.types.error;
            };
            if let Some(previous @ (_, expected)) = first {
                if expected == ty { continue; }
                if report {
                    let message = self.catch_payload_mismatch(previous, (tag, ty));
                    self.diags.error("E116", span, message);
                }
                return self.types.error;
            }
            first = Some((tag.as_str(), ty));
        }
        if let Some((_, ty)) = first { return ty; }
        if report { self.diags.error("E116", span, "a payload binding requires a named error tag"); }
        self.types.error
    }
}

impl Checked {
    pub fn has_err_payloads(&self) -> bool {
        // Subtraction and uninstantiated templates can hide a declared payload from the checked sets.
        self.program.arena.has_payload_type || !self.program.arena.fail_payloads.is_empty()
            || self.fns.iter().any(|f| f.errs.has_payloads() || f.errs_explicit.as_ref().is_some_and(ErrSet::has_payloads))
            || self.err_aliases.values().any(ErrSet::has_payloads)
    }
}
