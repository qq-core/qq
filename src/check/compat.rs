use super::collect::Checker;
use super::fx::{FnCtx, NO_TY};
use super::*;
use crate::span::Fix;
use std::borrow::Cow;

type EditHint = (String, Option<Box<Fix>>);

pub(super) enum ArgSite<'a> {
    Named(&'a str, usize),
    Written(ExprId, usize),
}

pub(super) enum CompatSite<'a> {
    Expr,
    Argument(ArgSite<'a>),
    ZeroInitializer(Span),
    FunctionResult,
}

pub(super) fn call_arg_name(arena: &Arena, id: ExprId) -> Option<Cow<'_, str>> {
    let mut callee = arena.get_expr(id).0;
    if let Expr::GenericRef { base, .. } = callee { callee = arena.get_expr(*base).0; }
    match callee {
        Expr::Ident(name) => Some(Cow::Borrowed(name)),
        Expr::DotIdent(name) => Some(Cow::Owned(format!(".{name}"))),
        Expr::Field { base, name } => Some(match arena.get_expr(*base).0 {
            Expr::Ident(prefix) => Cow::Owned(format!("{prefix}.{name}")),
            _ => Cow::Borrowed(name),
        }),
        _ => None,
    }
}

impl Checker<'_> {
    fn array_element_hint(
        &self, arena: &Arena, ctx: &FnCtx, (id, span): (ExprId, Span), elem: TyId, write: bool,
    ) -> Option<EditHint> {
        let Expr::Index { base, idx, checked: false } = *arena.get_expr(id).0 else { return None };
        let (Expr::Ident(name), at) = arena.get_expr(base) else { return None };
        let ptr = self.expr_ty[base.0 as usize];
        let index = self.expr_ty[idx.0 as usize];
        if ptr == NO_TY || index == NO_TY || !self.types.is_int(index) { return None; }
        let Ty::Ptr { inner, is_const } = *self.types.get(ptr) else { return None };
        let Ty::Array { inner, len } = *self.types.get(inner) else { return None };
        if inner != elem || len == 0 || (write && is_const) || self.vec_buf_elem(ptr).is_some() { return None; }
        let i = match arena.get_expr(idx).0 {
            Expr::Ident(i) => Cow::Borrowed(i.as_str()),
            Expr::Int(n) if *n < len => Cow::Owned(n.to_string()),
            _ => return None,
        };
        let edit = if at.file == span.file && self.cur_inst_span.is_none()
            && self.is_local_expr(base) && (base.0 as usize) < ctx.parsed_exprs
        {
            self.sm.local_edit(name, at, format!("(*{name})"))
        } else { None };
        Some((format!(" (use '(*{name})[{i}]' for one element)"), edit))
    }

    fn satisfies_iface(&mut self, arena: &Arena, sid: StructId, iid: IfaceId, receiver: TyId) -> Result<u32, String> {
        if let Some(&idx) = self.vtable_map.get(&(iid, sid)) { return Ok(idx); }
        self.ensure_iface_methods(arena, sid, iid, self.struct_spans[sid.0 as usize]);
        let sname = || self.diagnostic_type(receiver);
        let iname = &self.types.ifaces[iid.0 as usize].name;
        let methods = &self.types.ifaces[iid.0 as usize].methods;
        let mut fns = Vec::with_capacity(methods.len());
        for m in methods {
            let Some(&fid) = self.method_map[sid.0 as usize].get(&m.name) else {
                return Err(format!("type '{}' does not implement interface '{iname}': missing method '{}'", sname(), m.name));
            };
            let sig = &self.fns[fid.0 as usize];
            if sig.fallible || !sig.errs.is_empty() {
                return Err(format!("method '{}.{}' cannot be fallible to implement '{iname}'", sname(), m.name));
            }
            if self.preconditions.contains(&fid) {
                return Err(format!("method '{}.{}' has preconditions absent from interface '{iname}'", sname(), m.name));
            }
            if sig.params.len() != m.params.len() {
                return Err(format!("method '{}.{}' has {} param(s), '{iname}' expects {}", sname(), m.name, sig.params.len(), m.params.len()));
            }
            for (pi, ((_, pt, _), (_, mt))) in sig.params.iter().zip(&m.params).enumerate() {
                if pt != mt {
                    return Err(format!("method '{}.{}' parameter {} has type '{}', '{iname}' expects '{}'", sname(), m.name, pi + 1, self.types.display(*pt), self.types.display(*mt)));
                }
            }
            if sig.ret != m.ret {
                return Err(format!("method '{}.{}' returns '{}', '{iname}' expects '{}'", sname(), m.name, self.types.display(sig.ret), self.types.display(m.ret)));
            }
            fns.push(fid);
        }
        let idx = self.vtables.len() as u32;
        self.vtables.push((iid, sid, fns));
        self.vtable_map.insert((iid, sid), idx);
        Ok(idx)
    }

    pub(super) fn check_compat_expr(&mut self, arena: &Arena, ctx: &FnCtx, eid: ExprId, from: TyId, to: TyId, span: Span) {
        self.check_compat_at(arena, ctx, eid, (from, to), span, None);
    }

    pub(super) fn check_builtin_arg(&mut self, ctx: &FnCtx, call: &super::call::CallSite<'_>, name: &str, index: usize, from: TyId, to: TyId) {
        let id = call.args[index].value;
        self.check_compat_at(call.arena, ctx, id, (from, to), call.arena.get_expr(id).1, Some(ArgSite::Named(name, index)));
    }

    pub(super) fn check_compat_at(
        &mut self, arena: &Arena, ctx: &FnCtx, eid: ExprId, types: (TyId, TyId), span: Span, arg: Option<ArgSite<'_>>,
    ) {
        self.check_compat_site(arena, ctx, eid, types, span, arg.map_or(CompatSite::Expr, CompatSite::Argument));
    }

    pub(super) fn check_compat_site(
        &mut self, arena: &Arena, ctx: &FnCtx, eid: ExprId, (from, to): (TyId, TyId), span: Span, site: CompatSite<'_>,
    ) {
        if ctx.report && from == self.types.u64_ && from != to && self.types.unwrap_opts(to) == self.types.i64_
            && self.fits_index(arena, ctx, eid) { return; }
        self.check_resolved_expr(arena, ctx, eid, (from, to), span, site);
    }

    pub(super) fn check_tail_compat(
        &mut self, arena: &Arena, ctx: &FnCtx, body: &[StmtId], from: TyId, to: TyId, span: Span,
    ) {
        self.check_tail_compat_at(arena, ctx, body, (from, to), span, CompatSite::Expr);
    }

    pub(super) fn check_assignment_compat(&mut self, arena: &Arena, ctx: &FnCtx, target: Option<ExprId>, value: ExprId, (from, to): (TyId, TyId), span: Span) {
        if ctx.report && from == self.types.i64_ && to == self.types.u64_
            && let Some(target) = target && let Expr::Ident(name) = arena.get_expr(target).0
            && let Some((_, _, super::fx::BindingKind::Zero(decl))) = ctx.local(name)
        {
            let site = CompatSite::ZeroInitializer(arena.get_expr(*decl).1);
            self.check_resolved_expr(arena, ctx, value, (from, to), span, site);
        } else {
            let first = self.diags.items.len();
            self.check_compat_expr(arena, ctx, value, from, to, span);
            if self.diags.items.len() == first + 1 && self.diags.items[first].code == "E116"
                && let Some(target) = target
                && let Some((hint, edit)) = self.array_element_hint(arena, ctx, (target, span), from, true)
            {
                self.diags.items[first].msg.push_str(&hint);
                self.diags.items[first].local_edit = edit;
            }
        }
    }

    // Delayed checks on block tails must not resolve names in a different scope.
    pub(super) fn check_resolved_expr(
        &mut self, arena: &Arena, ctx: &FnCtx, eid: ExprId, (from, to): (TyId, TyId), span: Span, site: CompatSite<'_>,
    ) {
        let to_in = self.types.unwrap_opts(to);
        if !ctx.report {
            if let Ty::Iface(iid) = *self.types.get(to_in) && let Ty::Ptr { is_const: false, inner } = *self.types.get(from) && let Ty::Struct(sid) = *self.types.get(inner) { self.ensure_iface_methods(arena, sid, iid, span); }
            return;
        }
        if self.packed_arr_exprs.contains(&eid) && self.types.is_slice_like(to_in) {
            self.diags.error("E116", span, "cannot slice unaligned packed struct field");
            return;
        }
        if !ctx.in_trust && !ctx.declares_mem && self.const_arr_exprs.contains(&eid) && matches!(self.types.get(to_in), Ty::Slice { is_const: false, .. } | Ty::Bytes) {
            self.diags.error("E114", span, "cannot coerce immutable 'const' array to mutable slice or 'bytes'");
            return;
        }
        if self.types.can_widen(from, to) || self.fits_result(arena, eid, from, to_in) || self.is_owner_view(from, to) { return; }
        if self.report_none_arm(arena, &[], Some(eid), from, to) { return; }
        if let Ty::Iface(iid) = *self.types.get(to_in) {
            if let Ty::Ptr { is_const, inner } = *self.types.get(from) && let Ty::Struct(sid) = *self.types.get(inner) {
                if is_const {
                    self.diags.error("E116", span, "cannot box const pointer into interface");
                } else {
                    match self.satisfies_iface(arena, sid, iid, inner) {
                        Ok(vt) => {
                            // The vtable is shared, but visibility depends on the site that boxes the pointer.
                            for &fid in &self.vtables[vt as usize].2 {
                                let f = &self.fns[fid.0 as usize];
                                if self.method_hidden(ctx.module, fid, &f.name) {
                                    self.diags.error("E113", span, format!("interface method '{}' is private", f.name));
                                    return;
                                }
                            }
                            self.expr_iface_box.insert(eid, vt);
                        }
                        Err(msg) => { self.diags.error("E116", span, msg); }
                    }
                }
                return;
            }
            if matches!(self.types.get(from), Ty::Struct(_)) {
                let d = self.diagnostic_type(from);
                let hint = match arena.exprs.get(eid.0 as usize) {
                    Some((Expr::Ident(name), _)) => format!("pass '&{name}' for a '*{d}'"),
                    _ => "pass a pointer, as in '&value'".into(),
                };
                self.diags.error("E116", span, format!("cannot coerce '{d}' to interface '{}' ({hint})", self.types.display(to_in)));
                return;
            }
        }
        if self.is_owned_closure(to) && self.is_owned_closure(from) && self.types.erased_signature(to).is_none() && self.types.erased_signature(from).is_none() {
            self.diags.error("E116", span, "type mismatch: each 'move' closure expression has a distinct type");
        } else {
            let mut local_edit = None;
            let mut msg = match site {
                CompatSite::Argument(ArgSite::Written(callee, index)) => {
                    let label = call_arg_name(arena, callee).unwrap_or_else(|| {
                        let ty = self.expr_ty[callee.0 as usize];
                        if ty != NO_TY && self.is_owned_closure(ty) { "owned closure" }
                        else if ty != NO_TY && matches!(self.types.get(ty), Ty::Closure { .. }) { "closure" }
                        else { "function pointer" }.into()
                    });
                    let mut msg = self.type_mismatch(Some(eid), from, to, Some((&label, index)));
                    if let Some(hint) = self.mutable_arg_hint(from, to) {
                        msg.push_str(" ("); msg.push_str(hint); msg.push(')');
                    } else if let Some((hint, edit)) = self.local_argument_hint(arena, ctx, eid, from, to, callee) {
                        msg.push_str(&hint);
                        if arena.get_expr(eid).1 == span { local_edit = edit; }
                    }
                    msg
                }
                CompatSite::Argument(ArgSite::Named(name, index)) => {
                    self.type_mismatch(Some(eid), from, to, Some((name, index)))
                }
                _ => self.type_mismatch(Some(eid), from, to, None),
            };
            if matches!(self.types.get(from), Ty::Array { .. }) && self.expr_ty.get(eid.0 as usize) == Some(&from)
                && let Some((hint, edit)) = self.array_element_hint(arena, ctx, (eid, span), to, false)
            {
                msg.push_str(&hint);
                local_edit = edit;
            }
            let first = self.diags.items.len();
            self.emit_compat_mismatch(ctx, Some(eid), span, msg, site);
            if local_edit.is_some() && self.diags.items.len() == first + 1 {
                self.diags.items[first].local_edit = local_edit;
            }
        }
    }

    pub(super) fn emit_compat_mismatch(
        &mut self, ctx: &FnCtx, eid: Option<ExprId>, span: Span, msg: String, site: CompatSite<'_>,
    ) {
        if let CompatSite::ZeroInitializer(at) = site {
            self.emit_result_error(span, at, msg, "local inferred as 'uint' from this zero initializer");
            return;
        }
        if let Some((at, fid)) = self.cur_inst_span.zip(ctx.fn_id) {
            let from = eid.and_then(|id| ctx.generic_parameter_reads.get(&id)).copied();
            let result = matches!(site, CompatSite::FunctionResult);
            if self.generic_signature_type(fid, from, result) {
                self.emit_result_error(span, at, msg, "generic function instantiated here");
                return;
            }
        }
        self.diags.error("E116", span, msg);
    }

    fn local_argument_hint(
        &self, arena: &Arena, ctx: &FnCtx, id: ExprId, from: TyId, to: TyId, callee: ExprId,
    ) -> Option<EditHint> {
        let borrow = match (self.types.get(from), self.types.get(to)) {
            (_, Ty::Ptr { is_const: true, inner }) if *inner == from => true,
            (Ty::Ptr { inner, .. }, Ty::Bool | Ty::Int { .. } | Ty::Float { .. }) if *inner == to => false,
            _ => return None,
        };
        if self.expr_ty[id.0 as usize] != from || !self.is_local_expr(id) { return None; }
        // Taking a callback's address can change its inferred effects.
        if self.cur_inst_span.is_some() || self.callable_field(from) { return None; }
        let fid = self.free_call(callee)?;
        let f = &self.fns[fid.0 as usize];
        if f.params.len() != 1 || !self.independent_result(f) { return None; }
        let bounded = |f: &FnSig| !f.is_private && !f.is_test && f.declared_effects.0 & Effects::MEM.0 == 0;
        let editable = !ctx.in_trust && bounded(f) && ctx.fn_id.is_some_and(|id| bounded(&self.fns[id.0 as usize]));
        if !borrow && !editable { return None; }
        let (Stmt::Expr(value) | Stmt::Return(Some(value))) = self.single_body(arena, fid)? else { return None };
        if super::fstr::may_exit(arena, *value) { return None; }
        let (Expr::Ident(name), span) = arena.get_expr(id) else { return None };
        if name == "self" || name.contains('$') { return None; }
        // Reflected copies can pass different types at the same written argument.
        let index = id.0 as usize;
        if index >= ctx.parsed_exprs && arena.exprs[ctx.parsed_exprs..].iter().enumerate().any(|(i, (other, at))| {
            ctx.parsed_exprs + i != index && *at == span && matches!(other, Expr::Ident(s) if s == name)
        }) { return None; }
        let hint = if borrow { format!(" (pass '&{name}' to borrow it)") } else { format!(" (pass '*{name}' to read the value)") };
        let prefix = if borrow { '&' } else { '*' };
        Some((hint, if editable { self.sm.local_edit(name, span, format!("{prefix}{name}")) } else { None }))
    }

    pub(super) fn mutable_arg_hint(&self, from: TyId, to: TyId) -> Option<&'static str> {
        match (self.types.get(from), self.types.get(to)) {
            (Ty::Ptr { is_const: true, inner: a }, Ty::Ptr { is_const: false, inner: b }) if a == b =>
                Some("pass a pointer to a mutable value"),
            (Ty::Slice { is_const: true, inner: a }, Ty::Slice { is_const: false, inner: b }) if a == b =>
                Some("pass a mutable slice"),
            (Ty::Slice { is_const: true, inner }, Ty::Bytes) if *inner == self.types.u8_ => Some("pass a mutable slice"),
            _ => None,
        }
    }

    pub(super) fn type_mismatch(&self, eid: Option<ExprId>, from: TyId, to: TyId, arg: Option<(&str, usize)>) -> String {
        let (mut want, mut got) = (self.diagnostic_type(to), self.diagnostic_type(from));
        if from != to && want == got && want != "owned closure" {
            let module = |mi: usize| self.modules.get(mi).map(|m| m.name.as_str());
            let (a, b) = (self.types.display_qualified(to, &module), self.types.display_qualified(from, &module));
            if a != b { (want, got) = (a, b); }
        }
        let mut msg = match arg {
            Some((name, i)) => format!("argument {} of '{name}' expects '{want}', got '{got}'", i + 1),
            None => format!("type mismatch: expected '{want}', got '{got}'"),
        };
        if let Some(hint) = self.optional_mismatch_hint(from, to) {
            msg.push_str(hint);
            return msg;
        }
        // Cast to the payload. A plain value can widen to its optional type.
        let to = self.types.unwrap_opts(to);
        // Only name a local. Repeating a call or field access may read a different value.
        let local = eid.filter(|id| self.expr_ty.get(id.0 as usize) == Some(&from)).and_then(|id| self.expr_res.get(&id));
        if let (Some(ExprRes::Local(_)), Ty::FnPtr { params, ret, errors }) = (local, self.types.get(from))
            && let Ty::Closure { params: args, ret: result, errors: tags, .. } = self.types.get(to)
            && params == args && ret == result && errors == tags
        {
            msg.push_str(" (pass the function directly or call the pointer inside a closure)");
        } else if from == self.types.f64_ && to == self.types.f32_ {
            let cast = if let Some(ExprRes::Local(x)) = local { format!("{x} as f32") } else { "as f32".into() };
            msg.push_str(&format!(" (check range and precision before '{cast}')"));
        } else if let (Some(src), Some(max)) = (self.integer_max(from), self.integer_max(to)) {
            let want = self.types.display(to);
            let lower = self.types.is_signed(from);
            let upper = src > max;
            let min = if self.types.is_signed(to) && lower { -1 - max as i64 } else { 0 };
            if let Some(ExprRes::Local(x)) = local {
                let guard = if !lower { format!("{x} <= {max}") }
                    else if !upper { format!("{x} >= 0") }
                    else { format!("{x} >= {min} && {x} <= {max}") };
                msg.push_str(&format!(" (check '{guard}' before '{x} as {want}')"));
            } else {
                let range = if !lower { format!("at most {max}") }
                    else if !upper { "nonnegative".into() }
                    else { format!("between {min} and {max}") };
                msg.push_str(&format!(" (check the result is {range} before 'as {want}')"));
            }
        }
        msg
    }

    fn optional_mismatch_hint(&self, from: TyId, to: TyId) -> Option<&'static str> {
        match (self.types.get(from), self.types.get(to)) {
            (Ty::Opt(inner), want) if !matches!(want, Ty::Opt(_)) && self.types.can_widen(*inner, to) => {
                Some(" (use '??' for a fallback or bind the value with 'if value = opt:')")
            }
            (Ty::Ptr { is_const: source_const, inner: slot }, Ty::Ptr { is_const: target_const, inner: want })
                if !self.freestanding && matches!(self.types.get(*slot), Ty::Opt(payload) if payload == want) =>
            {
                Some(match (*source_const, *target_const) {
                    (_, true) => " (import 'std/opt' and bind the pointer with 'if value = opt.as_ref(p):', then use 'value')",
                    (false, false) => " (import 'std/opt' and bind the pointer with 'if value = opt.as_mut(p):', then use 'value')",
                    (true, false) => " (start with a mutable optional pointer 'q'. Import 'std/opt' and bind the payload pointer with 'if value = opt.as_mut(q):')",
                })
            }
            _ => None,
        }
    }

    pub(super) fn missing_result(&mut self, arena: &Arena, fi: usize, sig: Span, body: &[StmtId], value: bool) {
        let f = &self.fns[fi];
        let literal = f.recv.is_some_and(|sid| self.types.owned_invoke(sid) == Some(f.id))
            || self.lambda_fns.values().any(|&(fid, _)| fid == f.id);
        let (subject, reason) = if literal { ("closure".into(), "result required by this closure") }
            else { (format!("function '{}'", f.display_name(&self.types)), "result required by this function") };
        let (site, gap) = self.result_block_gap(arena, sig, body, value);
        let hint = gap.hint(false);
        self.emit_result_error(site, sig, format!("{subject} must return a value on all paths ({hint})"), reason);
    }

    pub(super) fn missing_owner_result(&mut self, arena: &Arena, id: ExprId) {
        let at = arena.get_expr(id).1;
        let (site, gap) = self.result_expr_gap(arena, at, id, true);
        let hint = gap.hint(true);
        self.emit_result_error(site, at, format!("owning expression must yield a value on all paths ({hint})"), "owning expression starts here");
    }

    pub(super) fn catch_none_condition(&self, arena: &Arena, id: ExprId, ty: TyId, before: usize) -> bool {
        self.diags.items.len() > before && matches!(arena.get_expr(id).0, Expr::Catch { arms, .. }
            if arms.iter().any(|a| self.catch_none_tail(arena, &a.body, ty) && !self.stmts_diverge(arena, &a.body)))
    }

    pub(super) fn catch_none_tail(&self, arena: &Arena, body: &[StmtId], ty: TyId) -> bool {
        ty != self.types.void && ty != self.types.error && !self.types.is_opt(ty) && body.last().is_some_and(|&s| {
            matches!(arena.get_stmt(s).0, Stmt::Expr(e) if matches!(arena.get_expr(*e).0, Expr::None))
        })
    }

    pub(super) fn catch_propagates_void(&self, arena: &Arena, body: &[StmtId]) -> bool {
        let Some(&last) = body.last() else { return false };
        let Stmt::Expr(tail) = arena.get_stmt(last).0 else { return false };
        let Expr::Try(inner) = arena.get_expr(*tail).0 else { return false };
        let index = inner.0 as usize;
        self.expr_has_err[index] && self.expr_ty[index] == self.types.void
    }

    pub(super) fn emit_missing_catch_value(&mut self, site: Span, ty: TyId, void_try: bool) {
        let end = if self.tuple_sid(ty).is_some() { "exit. Use '_ =' to discard the whole result" } else { "diverge" };
        let hint = if void_try {
            ". On success, this expression yields no value. Add a final value or exit with 'return' or 'fail'"
        } else { "" };
        let msg = format!("catch arm must yield a value of type '{}' or {end}{hint}", self.types.display(ty));
        self.diags.error("E116", site, msg);
    }

    pub(super) fn check_catch_tail(&mut self, arena: &Arena, ctx: &FnCtx, body: &[StmtId], inner: ExprId, (from, to): (TyId, TyId), site: Span) {
        if !self.catch_none_tail(arena, body, to) {
            self.check_tail_compat(arena, ctx, body, from, to, site);
            self.closure_store_tail(body, to);
            return;
        }
        let (source, at) = arena.get_expr(inner);
        let reason = if matches!(source, Expr::Call { .. }) { "success type comes from this call" } else { "success type comes from this expression" };
        let msg = format!("catch arm must yield '{}' or exit (use 'return none' in a function returning an optional)", self.types.display(to));
        self.emit_result_error(site, at, msg, reason);
    }

    pub(super) fn report_void_value(&mut self, span: Span) {
        let inst = self.cur_inst_span.filter(|at| at.file != span.file).unwrap_or(span);
        self.emit_result_error(span, inst, "expression must produce a value", "generic function instantiated here");
    }

    fn emit_result_error(&mut self, site: Span, at: Span, msg: impl Into<String>, reason: &str) {
        self.diags.error("E116", site, msg);
        if (site.file, site.start) != (at.file, at.start) {
            self.diags.items.last_mut().unwrap().origin = Some(crate::span::EffectOrigin {
                span: at, reason: reason.into(), chain: Vec::new(),
            });
        }
    }

    fn result_block_gap(&self, arena: &Arena, fallback: Span, body: &[StmtId], value: bool) -> (Span, ResultGap) {
        let Some(&last) = body.last() else { return (fallback, ResultGap::Value); };
        let (st, at) = arena.get_stmt(last);
        match st {
            Stmt::If { then_body, elifs, else_body, .. } => self.result_if_gap(arena, at, then_body, elifs, else_body, value),
            Stmt::Match { scrut, arms } => self.result_match_gap(arena, at, *scrut, arms, value),
            Stmt::Trust { body, .. } => self.result_block_gap(arena, at, body, value),
            Stmt::Expr(e) => self.result_expr_gap(arena, at, *e, value),
            _ => (at, ResultGap::Value),
        }
    }

    fn result_expr_gap(&self, arena: &Arena, at: Span, id: ExprId, value: bool) -> (Span, ResultGap) {
        match arena.get_expr(id).0 {
            Expr::IfExpr { then_body, elifs, else_body, .. } => self.result_if_gap(arena, at, then_body, elifs, else_body, value),
            Expr::MatchExpr { scrut, arms } => self.result_match_gap(arena, at, *scrut, arms, value),
            Expr::Trust { body, .. } => self.result_block_gap(arena, at, body, value),
            Expr::Catch { inner, arms, .. } => {
                if !self.expr_exits(arena, *inner, value) { return self.result_expr_gap(arena, arena.get_expr(*inner).1, *inner, value); }
                arms.iter().find(|a| !self.block_exits(arena, &a.body, value))
                    .map_or((at, ResultGap::Value), |a| self.result_block_gap(arena, at, &a.body, value))
            }
            _ => (at, ResultGap::Value),
        }
    }

    fn result_if_gap(&self, arena: &Arena, at: Span, then: &[StmtId], elifs: &[(Option<String>, ExprId, Vec<StmtId>)], other: &[StmtId], value: bool) -> (Span, ResultGap) {
        if other.is_empty() { return (at, ResultGap::Else); }
        let branches = std::iter::once(then).chain(elifs.iter().map(|(_, _, b)| b.as_slice())).chain(std::iter::once(other));
        branches.into_iter().find(|b| !self.block_exits(arena, b, value))
            .map_or((at, ResultGap::Value), |b| self.result_block_gap(arena, at, b, value))
    }

    fn result_match_gap(&self, arena: &Arena, at: Span, scrut: ExprId, arms: &[MatchArm], value: bool) -> (Span, ResultGap) {
        let ty = self.expr_ty[scrut.0 as usize];
        if !self.result_match_exhaustive(ty, arms, value) {
            return (at, ResultGap::Match);
        }
        arms.iter().find(|a| !self.block_exits(arena, &a.body, value))
            .map_or((at, ResultGap::Value), |a| self.result_block_gap(arena, at, &a.body, value))
    }
}

enum ResultGap { Value, Else, Match }

impl ResultGap {
    fn hint(self, owned: bool) -> &'static str {
        match self {
            Self::Value if owned => "end this branch with a value",
            Self::Value => "add a final value or return one explicitly",
            Self::Else if owned => "add an 'else' branch that produces a value",
            Self::Else => "add an 'else' result or return a value after the 'if'",
            Self::Match => "add a result for the remaining match cases",
        }
    }
}

impl Checker<'_> {
    pub(super) fn condition_type_message(&self, got: TyId) -> String {
        let hint = match self.types.get(got) {
            Ty::Opt(inner) if *inner == self.types.bool_ =>
                ". Use '?? false' to treat absence as false, or '!= none' to test for a value",
            Ty::Opt(_) => ". Use '!= none' to test for a value",
            Ty::Int { .. } | Ty::Float { .. } => ". Use '!= 0' to test for a nonzero value",
            Ty::Str | Ty::Bytes | Ty::Slice { .. } | Ty::Array { .. } =>
                ". Use '(value).len != 0' to test for a nonempty value",
            _ => "",
        };
        format!("condition must have type 'bool', got '{}'{hint}", self.types.display(got))
    }
}
