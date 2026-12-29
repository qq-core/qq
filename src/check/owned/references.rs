//! A superseded capture representation may survive only in unreachable metadata.
use super::*;
use crate::ast::visit::Visit;

struct References<'a, 'c> {
    checker: &'a Checker<'c>,
    arena: &'a Arena,
    locals: Vec<&'a str>,
    types: FxMap<TyId, bool>,
    invalid: Option<Span>,
}

impl References<'_, '_> {
    fn retired_type(&mut self, ty: TyId) -> bool {
        *self.types.entry(ty).or_insert_with(|| {
            self.checker.uses_obsolete_capture(vec![ty], &self.checker.owned.obsolete)
        })
    }

    fn retired_call(&self, res: &ExprRes) -> bool {
        let retired = |id| self.checker.owned.retired.contains(id);
        match res {
            ExprRes::Fn(f) | ExprRes::FnVal(f) | ExprRes::MethodCall { func: f, .. }
                | ExprRes::Closure { thunk: f, .. } | ExprRes::Builtin(Builtin::DropVal(Some(f))) => retired(f),
            ExprRes::SelfField(s, _) | ExprRes::WithField(_, s, _) | ExprRes::FieldAccess(s, _) => {
                self.checker.owned.obsolete.contains(s)
            }
            ExprRes::FStr { buf_new, parts, close_fn, .. } => {
                retired(buf_new) || parts.iter().any(retired) || close_fn.as_ref().is_some_and(retired)
            }
            ExprRes::PushFStr { push_fn, buf_new, push_buf, close_fn, parts, .. } => {
                [push_fn, buf_new, push_buf, close_fn].into_iter().any(retired) || parts.iter().any(retired)
            }
            _ => false,
        }
    }
}

impl<'a> Visit<'a> for References<'a, '_> {
    fn arena(&self) -> &'a Arena { self.arena }
    fn locals(&mut self) -> &mut Vec<&'a str> { &mut self.locals }
    fn assign(&mut self, _: &'a str) {}
    fn bind_typed(&mut self, _: &'a str, _: Option<&'a TypeExpr>) {}

    fn block(&mut self, body: &[StmtId]) {
        let checker = self.checker;
        for id in body {
            if self.invalid.is_some() { return; }
            if checker.stmt_var_ty.get(id).is_some_and(|&t| self.retired_type(t))
                || checker.stmt_close.get(id).is_some_and(|f| checker.owned.retired.contains(f))
            {
                self.invalid = Some(self.arena.get_stmt(*id).1);
                return;
            }
        }
        self.walk_block(body);
    }

    fn expr(&mut self, id: ExprId) {
        if self.invalid.is_some() { return; }
        let (expr, span) = self.arena.get_expr(id);
        let checker = self.checker;
        if checker.expr_res.get(&id).is_some_and(|r| self.retired_call(r))
            || checker.expr_ty.get(id.0 as usize).is_some_and(|&t| self.retired_type(t))
            || checker.expr_err.get(&id).is_some_and(|errs| {
                errs.payload_types().into_iter().any(|t| self.retired_type(t))
            })
            || checker.drops.implicit.temps.get(&id).is_some_and(|&(f, _)| checker.owned.retired.contains(&f))
            || checker.drops.implicit.discards(id).iter().any(|(_, f)| checker.owned.retired.contains(f))
        {
            self.invalid = Some(span);
        } else if !matches!(expr, Expr::Lambda { .. }) {
            // Thunks are visited through the function table after report.
            self.children(expr);
        }
    }
}

impl Checker<'_> {
    pub(in crate::check) fn check_retired_owned_shapes(&mut self, arena: &Arena) -> bool {
        if self.owned.retired.is_empty() { return true; }
        let retired = |f| self.owned.retired.contains(&f);
        let obsolete = |s| self.owned.obsolete.contains(&s);
        let mut refs = References { checker: self, arena, locals: Vec::new(), types: FxMap::default(), invalid: None };
        let vtable = self.vtables.iter().find(|(_, s, methods)| obsolete(*s) || methods.iter().copied().any(retired));
        refs.invalid = vtable.map(|(_, s, _)| self.struct_spans[s.0 as usize]);
        for &(id, _, fid) in &self.owned.calls {
            if retired(fid) { refs.invalid.get_or_insert(arena.get_expr(id).1); }
        }
        for &(id, sid) in &self.owned.literals {
            if obsolete(sid) { refs.invalid.get_or_insert(arena.get_expr(id).1); }
        }
        for bound in &self.erased.bounds {
            if retired(bound.invoke) || bound.close.is_some_and(retired) { refs.invalid.get_or_insert(bound.span); }
        }
        for plan in &self.drops.implicit.owners {
            if !retired(plan.caller) && (plan.method.is_some_and(retired) || refs.retired_type(plan.ty)) {
                refs.invalid.get_or_insert(plan.span);
            }
        }
        for global in &self.globals {
            if refs.retired_type(global.ty) { refs.invalid.get_or_insert(global.span); }
            if let Some(init) = global.init { refs.expr(init); }
        }
        for ext in &self.externs {
            refs.list(&ext.reqs);
            refs.list(&ext.ens);
        }
        for (sig, (_, _, reqs, ens, body)) in self.fns.iter().zip(&self.fn_bodies) {
            if retired(sig.id) { continue; }
            let types = sig.params.iter().map(|p| p.1).chain([sig.ret]).chain(sig.errs.payload_types());
            if types.into_iter().any(|t| refs.retired_type(t)) { refs.invalid.get_or_insert(sig.span); }
            refs.list(reqs);
            refs.list(ens);
            for id in sig.defaults.iter().flatten() { refs.expr(*id); }
            refs.block(body);
        }
        if let Some(span) = refs.invalid {
            self.diags.error("E116", span, "owned closure capture types did not settle during inference");
            return false;
        }
        true
    }
}
