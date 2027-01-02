use super::*;
use crate::ast::visit::Visit;
use crate::span::Level;

// Resolve postconditions normally. Hiding a late declaration would silently rebind
// an assignment or a capture to an earlier local of the same name.
struct PostScope<'a, 't> {
    arena: &'a Arena,
    ctx: &'a FnCtx,
    locals: Vec<&'a str>,
    checker: &'a Checker<'t>,
    late: Option<(usize, &'a str)>,
    in_lambda: bool,
    moving: bool,
}

impl<'a> Visit<'a> for PostScope<'a, '_> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, name: &'a str) {
        if !self.locals.contains(&name) && let Some(i) = self.ctx.late_local(name) {
            // Bindings have a stable order even when arguments are checked out of order.
            if self.late.is_none_or(|(best, _)| i < best) { self.late = Some((i, name)); }
        }
    }
    fn unpack(&mut self, name: &'a str) {
        if self.in_lambda && name != "self" { self.bind(name); } else { self.assign(name); }
    }
    fn expr(&mut self, id: ExprId) {
        match self.arena.get_expr(id).0 {
            Expr::Ident(n) if self.in_lambda || matches!(self.checker.expr_res.get(&id), Some(ExprRes::Local(_))) => {
                self.assign(n);
            }
            // Generic references name declarations. Inference knows which lambdas
            // are function pointers before the checker reports their bodies.
            Expr::GenericRef { .. } if !self.moving => {}
            Expr::Lambda { .. } if !self.moving && self.checker.is_ty(id, |t| matches!(t, Ty::FnPtr { .. })) => {}
            e @ Expr::Lambda { move_captures, .. } => {
                // A move literal copies every lexical capture into its record.
                let outer = (self.in_lambda, self.moving);
                self.in_lambda = true;
                self.moving |= *move_captures;
                self.children(e);
                (self.in_lambda, self.moving) = outer;
            }
            e => self.children(e),
        }
    }
}

impl Checker<'_> {
    pub(super) fn check_ens(&mut self, arena: &Arena, ctx: &mut FnCtx, ens: &[ExprId], ret: TyId) {
        if ens.is_empty() { return; }
        ctx.push_scope();
        if ret != self.types.void { ctx.define("ret", ret); }
        ctx.in_ens = true;
        for &e in ens {
            let before = self.diags.items.len();
            self.check_cond(arena, ctx, e, None, None);
            if ctx.scopes.post_end.is_none() || self.diags.items[before..].iter().any(|d| d.level == Level::Error) {
                continue;
            }
            let mut scan = PostScope {
                arena, ctx, checker: self, locals: Vec::new(), late: None, in_lambda: false, moving: false,
            };
            scan.expr(e);
            if let Some((_, name)) = scan.late {
                self.diags.error("E116", arena.get_expr(e).1, format!("'ens' can run before '{name}' is defined"));
            }
        }
        ctx.in_ens = false;
        ctx.pop_scope();
    }

    pub(super) fn check_empty_return(&mut self, ctx: &mut FnCtx, span: Span, ret: TyId, inferred: bool) {
        ctx.note_return();
        if !ctx.report { return; }
        if inferred { ctx.empty_return.get_or_insert(span); }
        else if ret != self.types.void && ret != self.types.error {
            let ty = self.types.display(ret);
            self.diags.error("E116", span, format!("missing return value of type '{ty}'"));
        }
    }

    // Successful returns evaluate postconditions. Error exits skip them.
    pub(in crate::check) fn post_return(&mut self, ctx: &FnCtx, span: Span, message: &str) -> bool {
        if !ctx.in_ens || ctx.in_defer { return false; }
        if ctx.report { self.diags.error("E116", span, message); }
        true
    }

    pub(in crate::check) fn check_extern_contracts(&mut self, arena: &mut Arena, ctx: &mut FnCtx, report: bool) {
        for ei in 0..self.externs.len() {
            if self.externs[ei].reqs.is_empty() && self.externs[ei].ens.is_empty() { continue; }
            let (reqs, ens) = (std::mem::take(&mut self.externs[ei].reqs), std::mem::take(&mut self.externs[ei].ens));
            let (mi, ret) = (self.externs[ei].module, self.externs[ei].ret);
            ctx.reset(None, mi, None, report);
            for (pn, pt) in &self.externs[ei].params { ctx.define(pn, *pt); }
            for &r in &reqs { self.check_cond(arena, ctx, r, None, None); }
            self.check_ens(arena, ctx, &ens, ret);
            (self.externs[ei].reqs, self.externs[ei].ens) = (reqs, ens);
            self.flush_pending_mono(arena);
        }
    }

    pub(in crate::check) fn check_cond(&mut self, arena: &Arena, ctx: &mut FnCtx, id: ExprId, bind: Option<&str>, exp: Option<TyId>) -> TyId {
        let before = self.diags.items.len();
        let hint = if bind == Some("$v") { exp.map(|t| self.types.opt(t)) } else { None };
        let t = match bind {
            Some("$v") => self.check_expr_inner(arena, ctx, id, hint, MODE_ALLOW_ERR),
            Some(_) if matches!(arena.get_expr(id).0, Expr::Catch { .. }) => {
                let saved = ctx.bound_catch.replace(id);
                let ty = self.check_expr(arena, ctx, id, None);
                ctx.bound_catch = saved;
                ty
            }
            _ => self.check_expr(arena, ctx, id, None),
        };
        if !ctx.report || t == self.types.error { return t; }
        // A typed 'else' binding may supply the only optional type in the expression.
        if hint == Some(t) { self.checked_inline(t, arena.get_expr(id).1, true); }
        if bind == Some("$v") && self.types.is_opt(t) && self.expr_has_err[id.0 as usize] {
            let (e, span) = arena.get_expr(id);
            self.emit_e112(e, span, id, ctx, false);
        }
        let msg = match bind {
            None if t != self.types.bool_ => self.condition_type_message(t),
            Some("$v") if !self.types.is_opt(t) => if self.expr_has_err[id.0 as usize] {
                "cannot use 'else' on a fallible expression (use '!_: ...' or 'catch { _: ... }' for errors, 'else' is for '?T' optionals)".into()
            } else if matches!(arena.get_expr(id).0, Expr::Catch { .. }) {
                if self.diags.items.len() != before { return t; }
                format!("catch yields '{}'. 'else' requires an optional. Remove 'else' or use an optional result", self.types.display(t))
            } else {
                "binding with 'else' requires an optional".into()
            },
            Some(_) if !self.types.is_opt(t) && (!self.types.is_scalar(t) || self.types.is_float(t) || t == self.types.void) => {
                if self.catch_none_condition(arena, id, t, before) { return t; }
                let rule = "condition binding requires an optional or non-floating scalar";
                let clean = !self.expr_has_err[id.0 as usize]
                    && !self.diags.items[before..].iter().any(|d| d.level == Level::Error);
                match arena.get_expr(id).0 {
                    Expr::Catch { arms, .. } if clean && t != self.types.void && !arms.is_empty()
                        && arms.iter().all(|a| self.stmts_diverge(arena, &a.body)) =>
                        format!("catch yields '{}'. Use a plain assignment for the result", self.types.display(t)),
                    _ if !clean => rule.into(),
                    Expr::Catch { .. } => rule.into(),
                    _ if t == self.types.void => "condition binding requires a value, got 'void'".into(),
                    _ if t == self.types.str_ && let Some(name) = self.optional_strip(arena, id) =>
                        format!("{rule}, got 'str'. Use '{name}' from 'std/str' to bind only on a match"),
                    _ => {
                        let ty = self.types.display(t);
                        format!("{rule}, got '{ty}'. Use a plain assignment or bind '?{ty}' to test for a value")
                    }
                }
            }
            _ => return t,
        };
        self.diags.error("E116", arena.get_expr(id).1, msg);
        t
    }

    // The optional forms are re-exported. Check the loaded SDK before naming one.
    fn optional_strip(&self, arena: &Arena, id: ExprId) -> Option<&'static str> {
        let Expr::Call { callee, args, .. } = arena.get_expr(id).0 else { return None };
        let ExprRes::Fn(fid) = self.expr_res.get(callee)? else { return None };
        let f = &self.fns[fid.0 as usize];
        let name = match f.name.as_str() {
            "strip_prefix" => "strip_prefix_opt",
            "strip_suffix" => "strip_suffix_opt",
            _ => return None,
        };
        if args.len() != 2 || self.std_name(f.module) != Some("str") || f.is_private || f.is_mono { return None; }
        let owner = self.exports.owner(f.module, name);
        let opt = &self.fns[self.fn_map[owner].get(name)?.0 as usize];
        (!opt.is_private && !opt.fallible && opt.effective_effects().0 == 0
            && self.types.unwrap_opt(opt.ret) == Some(self.types.str_)
            && opt.params == f.params && opt.params.len() == 2
            && opt.params.iter().all(|p| p.1 == self.types.str_)).then_some(name)
    }
}
