use std::sync::Arc;
use super::{collect::Checker, fx::FxMap, *};

fn map_err_payload_types(es: &ErrSetExpr, mut map: impl FnMut(&TypeExpr) -> TypeExpr) -> Arc<ErrSetExpr> {
    Arc::new(ErrSetExpr {
        add: es.add.clone(),
        payloads: es.payloads.iter().map(|(i, ty, span)| (*i, map(ty), *span)).collect(),
        sub: es.sub.clone(),
    })
}

impl Checker<'_> {
    fn ty_to_te(&self, ty: TyId, from_mod: (usize, &FxMap<String, TyId>), budget: &mut u32) -> TypeExpr {
        if *budget == 0 { return TypeExpr::Void; }
        *budget -= 1;
        let (module, subst) = from_mod;
        let resolved = || format!("__rf${}", ty.0);
        // Local specializations can share a mangled name when their arguments come from different modules.
        let qual = |m: usize, n: &str| TypeExpr::Named(if m == module && !n.contains('$') {
            n.to_owned()
        } else { resolved() });
        let te = match self.types.get(ty) {
            Ty::Void => TypeExpr::Void,
            Ty::Error => TypeExpr::Named(resolved()),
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
            Ty::FnPtr { errors: Some(_), .. } | Ty::Closure { errors: Some(_), .. } => {
                return TypeExpr::Named(resolved());
            }
            Ty::FnPtr { params, ret, .. } => TypeExpr::FnPtr {
                fallible: false, err_set: None,
                params: params.iter().map(|&p| self.ty_to_te(p, from_mod, budget)).collect(),
                ret: (*ret != self.types.void).then(|| Box::new(self.ty_to_te(*ret, from_mod, budget))),
            },
            Ty::Closure { params, ret, effects, .. } => TypeExpr::Closure {
                owned: false,
                params: params.iter().map(|&p| self.ty_to_te(p, from_mod, budget)).collect(),
                ret: (*ret != self.types.void).then(|| Box::new(self.ty_to_te(*ret, from_mod, budget))),
                effects: effects.names().into_iter().map(String::from).collect(),
                fallible: false,
                err_set: None,
            },
        };
        // A reified leaf may share its spelling with another parameter in the cloned body.
        if let TypeExpr::Named(n) = &te && subst.contains_key(n) { TypeExpr::Named(resolved()) } else { te }
    }

    pub(super) fn subst_te(&self, te: &TypeExpr, mi: usize, s: &FxMap<String, TyId>) -> TypeExpr {
        match te {
            TypeExpr::Named(n) => s.get(n).map_or_else(|| te.clone(), |&t| self.ty_to_te(t, (mi, s), &mut 4096)),
            _ => te.map_children(|child| self.subst_te(child, mi, s)),
        }
    }
}

impl TypeExpr {
    // Substitution and reflection must descend into the same types, including error payloads.
    pub(super) fn map_children(&self, mut map: impl FnMut(&Self) -> Self) -> Self {
        match self {
            Self::Named(_) | Self::Qual(..) | Self::Void => self.clone(),
            Self::Generic { module, name, args } => Self::Generic {
                module: module.clone(), name: name.clone(), args: args.iter().map(map).collect(),
            },
            Self::Ptr { is_const, inner } => Self::Ptr { is_const: *is_const, inner: Box::new(map(inner)) },
            Self::Slice { is_const, inner } => Self::Slice { is_const: *is_const, inner: Box::new(map(inner)) },
            Self::Array { inner, len } => Self::Array { inner: Box::new(map(inner)), len: len.clone() },
            Self::Opt(i) => Self::Opt(Box::new(map(i))),
            Self::Tuple(items) => Self::Tuple(items.iter().map(map).collect()),
            Self::FnPtr { params, ret, fallible, err_set } | Self::Closure { params, ret, fallible, err_set, .. } => {
                let params = params.iter().map(&mut map).collect();
                let ret = ret.as_ref().map(|r| Box::new(map(r)));
                let err_set = err_set.as_deref().map(|es| map_err_payload_types(es, map));
                let fallible = *fallible;
                if let Self::Closure { effects, owned, .. } = self {
                    Self::Closure { params, ret, effects: effects.clone(), owned: *owned, fallible, err_set }
                } else {
                    Self::FnPtr { params, ret, fallible, err_set }
                }
            }
        }
    }
}
