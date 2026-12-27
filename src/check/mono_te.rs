use super::{collect::Checker, fx::FxMap, *};

pub(super) fn map_err_payload_types(es: &ErrSetExpr, mut map: impl FnMut(&TypeExpr) -> TypeExpr) -> Box<ErrSetExpr> {
    Box::new(ErrSetExpr {
        add: es.add.clone(),
        payloads: es.payloads.iter().map(|(i, ty, span)| (*i, map(ty), *span)).collect(),
        sub: es.sub.clone(),
    })
}

impl Checker<'_> {
    fn ty_to_type_expr(&self, ty: TyId, from_mod: usize) -> TypeExpr {
        let mut budget = 4096u32;
        self.ty_to_te(ty, from_mod, &mut budget)
    }

    fn ty_to_te(&self, ty: TyId, from_mod: usize, budget: &mut u32) -> TypeExpr {
        if *budget == 0 { return TypeExpr::Void; }
        *budget -= 1;
        // Local specializations can share a mangled name when their arguments come from different modules.
        let qual = |m: usize, n: &str| TypeExpr::Named(if m == from_mod && !n.contains('$') {
            n.to_owned()
        } else { format!("__rf${}", ty.0) });
        match self.types.get(ty) {
            Ty::Void | Ty::Error => TypeExpr::Void,
            Ty::Bool => TypeExpr::Named("bool".into()),
            Ty::Int { bits, signed: false } => TypeExpr::Named(format!("u{bits}")),
            Ty::Int { bits, signed: true } => TypeExpr::Named(format!("i{bits}")),
            Ty::Float { bits } => TypeExpr::Named(format!("f{bits}")),
            Ty::Str => TypeExpr::Named("str".into()),
            Ty::Bytes => TypeExpr::Named("bytes".into()),
            Ty::Ptr { is_const, inner } => TypeExpr::Ptr { is_const: *is_const, inner: Box::new(self.ty_to_te(*inner, from_mod, budget)) },
            Ty::Slice { is_const, inner } => TypeExpr::Slice { is_const: *is_const, inner: Box::new(self.ty_to_te(*inner, from_mod, budget)) },
            Ty::Array { inner, len } => TypeExpr::Array { inner: Box::new(self.ty_to_te(*inner, from_mod, budget)), len: ArrayLen::Lit(*len) },
            Ty::Opt(inner) => TypeExpr::Opt(Box::new(self.ty_to_te(*inner, from_mod, budget))),
            Ty::Struct(sid) => {
                let si = &self.types.structs[sid.0 as usize];
                if si.name.starts_with("__tup$") {
                    TypeExpr::Tuple(si.fields.iter().map(|f| self.ty_to_te(f.ty, from_mod, budget)).collect())
                } else { qual(si.module, &si.name) }
            }
            Ty::Enum(eid) => { let ei = &self.types.enums[eid.0 as usize]; qual(ei.module, &ei.name) }
            Ty::Iface(iid) => { let ii = &self.types.ifaces[iid.0 as usize]; qual(ii.module, &ii.name) }
            Ty::FnPtr { params, ret } => TypeExpr::FnPtr {
                params: params.iter().map(|&p| self.ty_to_te(p, from_mod, budget)).collect(),
                ret: (*ret != self.types.void).then(|| Box::new(self.ty_to_te(*ret, from_mod, budget))),
            },
            Ty::Closure { params, ret, effects } => TypeExpr::Closure {
                owned: false,
                params: params.iter().map(|&p| self.ty_to_te(p, from_mod, budget)).collect(),
                ret: (*ret != self.types.void).then(|| Box::new(self.ty_to_te(*ret, from_mod, budget))),
                effects: effects.names().into_iter().map(String::from).collect(),
                fallible: false,
                err_set: None,
            },
        }
    }

    pub(super) fn subst_te(&self, te: &TypeExpr, mi: usize, s: &FxMap<String, TyId>) -> TypeExpr {
        match te {
            TypeExpr::Named(n) => s.get(n).map_or_else(|| TypeExpr::Named(n.clone()), |&t| self.ty_to_type_expr(t, mi)),
            TypeExpr::Qual(m, n) => TypeExpr::Qual(m.clone(), n.clone()),
            TypeExpr::Generic { module, name, args } => TypeExpr::Generic {
                module: module.clone(),
                name: name.clone(),
                args: args.iter().map(|a| self.subst_te(a, mi, s)).collect(),
            },
            TypeExpr::Ptr { is_const, inner } => TypeExpr::Ptr { is_const: *is_const, inner: Box::new(self.subst_te(inner, mi, s)) },
            TypeExpr::Slice { is_const, inner } => TypeExpr::Slice { is_const: *is_const, inner: Box::new(self.subst_te(inner, mi, s)) },
            TypeExpr::Array { inner, len } => TypeExpr::Array { inner: Box::new(self.subst_te(inner, mi, s)), len: len.clone() },
            TypeExpr::Opt(i) => TypeExpr::Opt(Box::new(self.subst_te(i, mi, s))),
            TypeExpr::FnPtr { params, ret } => TypeExpr::FnPtr {
                params: params.iter().map(|p| self.subst_te(p, mi, s)).collect(),
                ret: ret.as_ref().map(|r| Box::new(self.subst_te(r, mi, s))),
            },
            TypeExpr::Closure { params, ret, effects, owned, fallible, err_set } => TypeExpr::Closure {
                owned: *owned,
                params: params.iter().map(|p| self.subst_te(p, mi, s)).collect(),
                ret: ret.as_ref().map(|r| Box::new(self.subst_te(r, mi, s))),
                effects: effects.clone(),
                fallible: *fallible,
                err_set: err_set.as_deref().map(|es| map_err_payload_types(es, |ty| self.subst_te(ty, mi, s))),
            },
            TypeExpr::Tuple(es) => TypeExpr::Tuple(es.iter().map(|e| self.subst_te(e, mi, s)).collect()),
            TypeExpr::Void => TypeExpr::Void,
        }
    }
}
