use super::{CallableErrors, Effects, StructId, Ty, TyId, TypeArena};

impl TypeArena {
    pub fn display(&self, id: TyId) -> String { self.display_with(id, &|_| None) }

    pub(crate) fn display_with(&self, id: TyId, label: &impl Fn(StructId) -> Option<String>) -> String {
        self.display_named(id, label, &|_| None)
    }

    pub(crate) fn display_qualified<'a>(&self, id: TyId, module: &impl Fn(usize) -> Option<&'a str>) -> String {
        self.display_named(id, &|_| None, module)
    }

    fn display_named<'a>(&self, id: TyId, label: &impl Fn(StructId) -> Option<String>, module: &impl Fn(usize) -> Option<&'a str>) -> String {
        let display = |ty| self.display_named(ty, label, module);
        let list = |ids: &[TyId]| ids.iter().map(|&t| display(t)).collect::<Vec<_>>().join(", ");
        let name_of = |mi, name: &str| match module(mi) {
            Some(prefix) => format!("{prefix}.{name}"),
            None => name.to_owned(),
        };
        let nominal = |mi, name: &str, origin: &Option<(usize, String, Vec<TyId>)>| match origin {
            Some((mi, n, args)) => {
                let args = list(args);
                match module(*mi) {
                    Some(prefix) => format!("{prefix}.{n}<{args}>"),
                    None => format!("{n}<{args}>"),
                }
            }
            None => name_of(mi, name),
        };
        match self.get(id) {
            Ty::Error => "<err>".into(),
            Ty::Void => "void".into(),
            Ty::Bool => "bool".into(),
            Ty::Int { bits: 8, signed: false } => "byte".into(),
            Ty::Int { bits: 16, signed: false } => "half".into(),
            Ty::Int { bits: 32, signed: false } => "word".into(),
            Ty::Int { bits: 64, signed: false } => "uint".into(),
            Ty::Int { bits: 64, signed: true } => "int".into(),
            Ty::Int { bits, signed: true } => format!("i{bits}"),
            Ty::Int { bits, signed: false } => format!("u{bits}"),
            Ty::Float { bits } => format!("f{bits}"),
            Ty::Str => "str".into(),
            Ty::Bytes => "bytes".into(),
            Ty::Ptr { is_const: true, inner } => format!("const *{}", display(*inner)),
            Ty::Ptr { is_const: false, inner } => format!("*{}", display(*inner)),
            Ty::Slice { is_const, inner } => format!("{}[]{}", if *is_const { "const " } else { "" }, display(*inner)),
            Ty::Array { inner, len } => {
                // A postfix length binds to a named type. On []T it would change [N][]T into []T[N].
                let mut base = self.get(*inner);
                while let Ty::Array { inner, .. } = base { base = self.get(*inner); }
                let prefix = matches!(base, Ty::Void | Ty::Ptr { .. } | Ty::Slice { .. } | Ty::Opt(_) | Ty::FnPtr { .. } | Ty::Closure { .. })
                    || matches!(base, Ty::Struct(sid) if self.structs[sid.0 as usize].name.starts_with("__tup$") || self.structs[sid.0 as usize].erased_signature.is_some());
                if prefix { format!("[{len}]{}", display(*inner)) } else { format!("{}[{len}]", display(*inner)) }
            }
            Ty::Opt(inner) => format!("?{}", display(*inner)),
            Ty::Struct(sid) => {
                let s = &self.structs[sid.0 as usize];
                if let Some(sig) = s.erased_signature {
                    let Ty::Closure { params, ret, effects, .. } = self.get(sig) else { unreachable!() };
                    return self.display_callable("OwnedFn", params, *ret, *effects, self.erased_errors(id), &display);
                }
                if let Some(text) = label(*sid) { return text; }
                if s.name.starts_with("__tup$") {
                    format!("({})", s.fields.iter().map(|f| display(f.ty)).collect::<Vec<_>>().join(", "))
                } else { nominal(s.module, &s.name, &s.generic_origin) }
            }
            Ty::Enum(eid) => {
                let e = &self.enums[eid.0 as usize];
                nominal(e.module, &e.name, &e.generic_origin)
            }
            Ty::Iface(iid) => {
                let i = &self.ifaces[iid.0 as usize];
                name_of(i.module, &i.name)
            }
            Ty::FnPtr { params, ret, errors } => self.display_callable("fn", params, *ret, Effects::EMPTY, errors.as_deref(), &display),
            Ty::Closure { params, ret, effects, errors } => self.display_callable("Fn", params, *ret, *effects, errors.as_deref(), &display),
        }
    }

    fn display_callable(&self, head: &str, params: &[TyId], ret: TyId, effects: Effects,
                        errors: Option<&CallableErrors>, display: &impl Fn(TyId) -> String) -> String {
        let params = params.iter().copied().map(display).collect::<Vec<_>>().join(", ");
        let mut s = format!("{head}({params})");
        if ret != self.void {
            let text = display(ret);
            let mut inner = ret;
            while let Ty::Ptr { inner: t, .. } | Ty::Slice { inner: t, .. } | Ty::Array { inner: t, .. } | Ty::Opt(t) = self.get(inner) {
                inner = *t;
            }
            s.push(' ');
            let nested = self.erased_errors(inner).is_some()
                || matches!(self.get(inner), Ty::Closure { errors: Some(_), .. } | Ty::FnPtr { errors: Some(_), .. });
            if nested { s.push('('); }
            s.push_str(&text);
            if nested { s.push(')'); }
        }
        if let Some(errors) = errors {
            s.push('!');
            if let CallableErrors::Closed(set) = errors {
                if set.is_empty() { s.push_str("{}"); }
                for (i, tag) in set.iter().enumerate() {
                    if i != 0 { s.push('|'); }
                    s.push_str(tag);
                    if let Some(ty) = set.payload(tag) { s.push('('); s.push_str(&display(ty)); s.push(')'); }
                }
            }
        }
        if !effects.is_empty() { s.push_str(" uses "); s.push_str(&effects.format()); }
        s
    }
}
