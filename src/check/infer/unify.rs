use super::*;

pub(in crate::check) fn param_type<'a>(params: &'a [Param], arg: &CallArg, i: usize) -> Option<&'a TypeExpr> {
    let slot = arg.name.as_ref().and_then(|n| params.iter().position(|p| p.name == *n)).unwrap_or(i);
    Some(&params.get(slot)?.ty)
}

pub(super) fn named_payload_pattern(ty: &TypeExpr) -> Option<&ErrSetExpr> {
    match ty {
        TypeExpr::FnPtr { err_set: Some(errors), .. }
        | TypeExpr::Closure { owned: false, err_set: Some(errors), .. } if !errors.payloads.is_empty() => Some(errors),
        _ => None,
    }
}

// Even a generic call like id(-0) can still take a contextual uint.
fn fixed_signed_result(arena: &Arena, body: &[StmtId]) -> bool {
    let [id] = body else { return false };
    let (Stmt::Expr(e) | Stmt::Return(Some(e))) = *arena.get_stmt(*id).0 else { return false };
    matches!(arena.get_expr(e).0, Expr::Cast { .. }) || numeric::negative_integer_literal(arena, e)
}

impl Checker<'_> {
    pub(super) fn match_type_expr(
        &self, tparams: &[String], pat: &TypeExpr, actual: TyId, out: &mut FxMap<String, TyId>,
    ) {
        if actual == NO_TY || actual == self.types.error { return; }
        let concrete = actual;
        let actual = if let TypeExpr::Closure { owned: true, params, ret, err_set, .. } = pat {
            if let Some(sig) = self.types.erased_signature(actual) { sig } else {
                let Ty::Struct(sid) = *self.types.get(actual) else { return };
                let Some(id) = self.types.owned_invoke(sid) else { return };
                let f = &self.fns[id.0 as usize];
                for (p, &(_, t, _)) in params.iter().zip(&f.params) { self.match_type_expr(tparams, p, t, out); }
                if let Some(r) = ret && f.ret != self.types.void { self.match_type_expr(tparams, r, f.ret, out); }
                if let Some(pattern) = err_set { self.match_error_payloads(tparams, pattern, &f.errs, out); }
                return;
            }
        } else { actual };
        match (pat, self.types.get(actual)) {
            (TypeExpr::Named(n), _) if tparams.iter().any(|p| p == n) => { out.entry(n.clone()).or_insert(actual); }
            (TypeExpr::Ptr { inner: pi, .. }, Ty::Ptr { inner: ai, .. })
            | (TypeExpr::Slice { inner: pi, .. }, Ty::Slice { inner: ai, .. } | Ty::Array { inner: ai, .. })
            | (TypeExpr::Array { inner: pi, .. }, Ty::Array { inner: ai, .. })
            | (TypeExpr::Opt(pi), Ty::Opt(ai)) => self.match_type_expr(tparams, pi, *ai, out),
            (TypeExpr::Slice { inner: pi, .. }, Ty::Str | Ty::Bytes) => {
                self.match_type_expr(tparams, pi, self.types.u8_, out);
            }
            (TypeExpr::Slice { is_const: true, inner: pi }, _) if let Some((_, _, elem)) = self.vec_buf_elem(actual) =>
                self.match_type_expr(tparams, pi, elem, out),
            (TypeExpr::Generic { name, args, .. }, ty) => {
                let origin = match ty {
                    Ty::Struct(s) => &self.types.structs[s.0 as usize].generic_origin,
                    Ty::Enum(e) => &self.types.enums[e.0 as usize].generic_origin,
                    _ => return,
                };
                if let Some((_, tn, aa)) = origin && tn == name {
                    for (p, &a) in args.iter().zip(aa) { self.match_type_expr(tparams, p, a, out); }
                }
            }
            (TypeExpr::FnPtr { params, ret, err_set, .. }, Ty::FnPtr { params: pp, ret: r, .. })
            | (TypeExpr::Closure { params, ret, err_set, .. }, Ty::Closure { params: pp, ret: r, .. })
            | (TypeExpr::Closure { params, ret, err_set, owned: false, .. }, Ty::FnPtr { params: pp, ret: r, .. }) => {
                for (p, &a) in params.iter().zip(pp) { self.match_type_expr(tparams, p, a, out); }
                if let Some(p) = ret { self.match_type_expr(tparams, p, *r, out); }
                let owned = || self.types.erased_errors(concrete)?.closed_tags();
                if let Some(pattern) = err_set && let Some(errors) = self.callback_tags(concrete).or_else(owned) {
                    self.match_error_payloads(tparams, pattern, errors, out);
                }
            }
            (TypeExpr::Tuple(pe), Ty::Struct(sid))
                if self.types.structs[sid.0 as usize].name.starts_with("__tup$")
                    && pe.len() == self.types.structs[sid.0 as usize].fields.len() =>
            {
                for (p, f) in pe.iter().zip(&self.types.structs[sid.0 as usize].fields) {
                    self.match_type_expr(tparams, p, f.ty, out);
                }
            }
            _ => {}
        }
    }

    // A lambda literal can wrap a plain result in an optional. Use a common
    // result only after exact bindings and omitted arguments.
    pub(super) fn optional_result(&self, inp: &InferInput<'_>, name: &str) -> Option<TyId> {
        let mut candidate = None;
        for (i, (arg, &ty)) in inp.args.iter().zip(inp.arg_tys).enumerate() {
            let Expr::Lambda { body, move_captures, .. } = inp.arena.get_expr(arg.value).0 else { continue };
            let Some(pt) = param_type(inp.params, arg, i) else { continue };
            let (result, got) = match (pt, self.types.get(ty)) {
                (TypeExpr::FnPtr { ret: Some(r), .. }, Ty::FnPtr { ret, .. })
                | (TypeExpr::Closure { owned: false, ret: Some(r), .. }, Ty::Closure { ret, .. }) => (r, *ret),
                (TypeExpr::Closure { owned: true, ret: Some(r), .. }, Ty::Struct(sid)) if *move_captures => {
                    let Some(invoke) = self.types.owned_invoke(*sid) else { continue };
                    (r, self.fns[invoke.0 as usize].ret)
                }
                _ => continue,
            };
            let TypeExpr::Opt(inner) = result.as_ref() else { continue };
            if !matches!(inner.as_ref(), TypeExpr::Named(n) if n == name) { continue; }
            if got == NO_TY || got == self.types.error || got == self.types.void || self.types.is_opt(got) { return None; }
            if self.types.is_int(got) && !(self.types.is_signed(got) && fixed_signed_result(inp.arena, body)) { return None; }
            candidate = Some(match candidate {
                Some(t) if self.types.is_float(t) && self.types.is_float(got)
                    || self.types.is_signed(t) && self.types.is_signed(got) => self.unify_ty(t, got),
                Some(t) if t != got => return None,
                _ => got,
            });
        }
        candidate
    }

    pub(super) fn match_error_payloads(
        &self, tparams: &[String], pattern: &ErrSetExpr, errors: &ErrSet, out: &mut FxMap<String, TyId>,
    ) {
        for (slot, payload, _) in &pattern.payloads {
            if let Some(tag) = pattern.add.get(*slot) && let Some(ty) = errors.payload(tag) {
                self.match_type_expr(tparams, payload, ty, out);
            }
        }
    }
}
