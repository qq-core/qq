use super::*;
use super::super::safety_util::std_short_name;

pub(super) fn strip_mono(name: &str) -> &str { name.find('$').map_or(name, |i| &name[..i]) }

pub(super) const VEC_LITERAL_ALLOC: &str = "allocating Vec literal requires alloc";

pub(super) fn is_vec_literal_alloc(arena: &Arena, callee: ExprId) -> bool {
    // The lowered call carries the literal's span and a synthetic module name.
    let Expr::Field { base, name } = arena.get_expr(callee).0 else { return false };
    name == "with_cap" && matches!(arena.get_expr(*base).0, Expr::Ident(name) if name == "std/vec")
}

impl Checker<'_> {
    pub(super) fn written_function(&self, fid: FnId) -> bool {
        !self.drops.helpers.contains_key(&fid) && !self.erased.generated.contains(&fid)
    }

    pub(in crate::check) fn clean_fn_label(&self, fi: usize) -> String {
        let f = &self.fns[fi];
        if f.is_test { return format!("test \"{}\"", f.name); }
        if f.recv.is_some_and(|s| self.types.owned_invoke(s).is_some())
            || f.is_private && self.lambda_fns.values().any(|&(id, _)| id == f.id)
        {
            return "closure".into();
        }
        // A compact specialization keeps only a prefix of the declared name.
        let mut nm = strip_mono(&f.name);
        if f.is_mono && super::super::mono_name::is_compact_name(&f.name)
            && let Some(name) = self.modules[f.module].decls.iter().find_map(|d| match d {
                Decl::Fn(fd) if fd.span == f.span => Some(fd.name.as_str()),
                _ => None,
            })
        {
            nm = name;
        }
        if let Some(s) = f.recv {
            let si = &self.types.structs[s.0 as usize];
            return format!("{}.{nm}", si.generic_origin.as_ref().map_or(strip_mono(&si.name), |o| o.1.as_str()));
        }
        if let Some(e) = f.recv_enum {
            let ei = &self.types.enums[e.0 as usize];
            return format!("{}.{nm}", ei.generic_origin.as_ref().map_or(strip_mono(&ei.name), |o| o.1.as_str()));
        }
        nm.into()
    }

    pub(super) fn fmt_callee_name(&self, from_mod: usize, fid: FnId) -> String {
        let fi = fid.0 as usize;
        let base = self.clean_fn_label(fi);
        let fmod = self.fns[fi].module;
        if fmod == from_mod { return base; }
        let mn = std_short_name(self.mod_meta(), fmod).unwrap_or(self.modules[fmod].name.as_str());
        format!("{mn}.{base}")
    }

    pub(super) fn fmt_std_struct(&self, sid: StructId) -> String {
        let si = &self.types.structs[sid.0 as usize];
        let mn = std_short_name(self.mod_meta(), si.module).unwrap_or(self.modules[si.module].name.as_str());
        let base = si.generic_origin.as_ref().map_or(strip_mono(&si.name), |o| o.1.as_str());
        format!("{mn}.{base}")
    }
}

impl BlameScan<'_, '_> {
    pub(super) fn raw_pointee(&self, id: ExprId) -> Option<TyId> {
        let t = self.ck.expr_ty[id.0 as usize];
        if t == NO_TY { return None; }
        match *self.ck.types.get(t) {
            Ty::Ptr { inner, .. } if self.ck.vec_buf_elem(t).is_none() => Some(inner),
            _ => None,
        }
    }

    // Trace inferred effects into private bodies before blaming the reference.
    fn trace_inferred(&self, fid: FnId) -> bool {
        let f = &self.ck.fns[fid.0 as usize];
        !self.global_init && self.first_call.is_some() && f.is_private && f.declared_effects.0 & self.bit.0 == 0
    }

    // A forwarded parameter charges the actual callback even when the callee never invokes it.
    pub(super) fn forwarded_callback(&self, id: ExprId, fid: FnId, args: &[CallArg]) -> Option<(Span, String)> {
        let slots = self.ck.closure_bounds.forwarded_params.get(&fid)?;
        let order = self.ck.call_arg_order.get(&id);
        args.iter().enumerate().find_map(|(i, arg)| {
            let pi = order.and_then(|o| o.get(i)).copied().unwrap_or(i);
            if !slots.contains(&pi) { return None; }
            let (span, target) = self.callback_source(arg.value)?;
            if self.trace_inferred(target) { return None; }
            let name = self.ck.fmt_callee_name(self.from_mod, target);
            let callee = self.ck.fmt_callee_name(self.from_mod, fid);
            Some((span, format!("passing '{name}' to '{callee}' requires {}", self.eff_name)))
        })
    }

    // Only branch results can supply this argument. An earlier conversion in the same arm is unrelated.
    fn callback_tail(&self, body: &[StmtId]) -> Option<(Span, FnId)> {
        match self.arena.get_stmt(*body.last()?).0 {
            Stmt::Expr(id) => self.callback_source(*id),
            Stmt::Trust { body, .. } => self.callback_tail(body),
            Stmt::If { then_body, elifs, else_body, .. } => self.callback_if(then_body, elifs, else_body),
            Stmt::Match { arms, .. } => arms.iter().find_map(|a| self.callback_tail(&a.body)),
            _ => None,
        }
    }

    fn callback_if(&self, first: &[StmtId], elifs: &[(Option<String>, ExprId, Vec<StmtId>)],
                   last: &[StmtId]) -> Option<(Span, FnId)> {
        self.callback_tail(first).or_else(|| elifs.iter().find_map(|(_, _, b)| self.callback_tail(b)))
            .or_else(|| self.callback_tail(last))
    }

    fn callback_source(&self, id: ExprId) -> Option<(Span, FnId)> {
        match self.arena.get_expr(id).0 {
            Expr::Trust { body, .. } => self.callback_tail(body),
            Expr::IfExpr { then_body, elifs, else_body, .. } => self.callback_if(then_body, elifs, else_body),
            Expr::MatchExpr { arms, .. } => arms.iter().find_map(|a| self.callback_tail(&a.body)),
            _ => {
                // Lowering consumes fn_sites. The bound still identifies the written argument.
                let &(span, target, _) = self.ck.erased.fn_bounds.get(&id)?;
                let &ExprRes::Closure { thunk, .. } = self.ck.expr_res.get(&id)? else { return None };
                (self.ck.erased.generated.contains(&thunk)
                    && self.ck.fns[thunk.0 as usize].effective_effects().0 & self.bit.0 != 0).then_some((span, target))
            }
        }
    }

    pub(super) fn fn_value_reason(&self, fid: FnId) -> Option<String> {
        let f = &self.ck.fns[fid.0 as usize];
        if f.effective_effects().0 & self.bit.0 == 0 || self.trace_inferred(fid) { return None; }
        let label = self.ck.fmt_callee_name(self.from_mod, fid);
        Some(format!("taking '{label}' as a function pointer requires {}", self.eff_name))
    }
}
