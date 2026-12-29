use super::*;

pub(super) fn named_payload_pattern(ty: &TypeExpr) -> Option<&ErrSetExpr> {
    match ty {
        TypeExpr::FnPtr { err_set: Some(errors), .. }
        | TypeExpr::Closure { owned: false, err_set: Some(errors), .. } if !errors.payloads.is_empty() => Some(errors),
        _ => None,
    }
}

impl Checker<'_> {
    pub(super) fn match_type_expr(
        &self, tparams: &[String], pat: &TypeExpr, actual: TyId, out: &mut FxMap<String, TyId>,
    ) {
        if actual == NO_TY || actual == self.types.error { return; }
        let concrete = actual;
        let actual = if let TypeExpr::Closure { owned: true, params, ret, .. } = pat {
            if let Some(sig) = self.types.erased_signature(actual) { sig } else {
                let Ty::Struct(sid) = *self.types.get(actual) else { return };
                let Some(id) = self.types.owned_invoke(sid) else { return };
                let f = &self.fns[id.0 as usize];
                for (p, &(_, t, _)) in params.iter().zip(&f.params) { self.match_type_expr(tparams, p, t, out); }
                if let Some(r) = ret && f.ret != self.types.void { self.match_type_expr(tparams, r, f.ret, out); }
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
