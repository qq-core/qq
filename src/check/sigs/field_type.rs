use super::fmt_type_expr;
use crate::ast::{Arena, ArrayLen, Expr, ExprId, ErrSetExpr, FieldDecl, ImportItems, TypeExpr};
use crate::check::Checked;
use crate::types::{CallableErrors, ErrSet, StructFieldInfo, Ty, TyId};

impl Checked {
    // The resolved type loses the spelling of aliases and re-exports at the field site.
    pub(super) fn field_type(&self, declared: &TypeExpr, ty: TyId) -> String {
        fn member(name: &str) -> bool { !matches!(name, "len" | "size" | "align") }
        fn qualified_len(arena: &Arena, id: ExprId) -> bool {
            let visit = |e| qualified_len(arena, e);
            match arena.get_expr(id).0 {
                Expr::Field { name, base } => member(name) || visit(*base),
                Expr::Unary { inner, .. } | Expr::Cast { inner, .. } => visit(*inner),
                Expr::Binary { lhs, rhs, .. } => visit(*lhs) || visit(*rhs),
                Expr::Call { args, .. } => args.iter().any(|a| visit(a.value)),
                _ => false,
            }
        }
        fn qualified(arena: &Arena, t: &TypeExpr) -> bool {
            let visit = |t| qualified(arena, t);
            match t {
                TypeExpr::Qual(..) => true,
                TypeExpr::Generic { module, args, .. } => module.is_some() || args.iter().any(visit),
                TypeExpr::Array { inner, len } => visit(inner) || match len {
                    ArrayLen::Prop(_, name) => member(name),
                    ArrayLen::Expr(id) => qualified_len(arena, *id),
                    _ => false,
                },
                TypeExpr::Ptr { inner, .. } | TypeExpr::Slice { inner, .. } | TypeExpr::Opt(inner) => visit(inner),
                TypeExpr::FnPtr { params, ret, .. } | TypeExpr::Closure { params, ret, .. } =>
                    params.iter().any(visit) || ret.as_deref().is_some_and(visit),
                TypeExpr::Tuple(items) => items.iter().any(visit),
                TypeExpr::Named(_) | TypeExpr::Void => false,
            }
        }
        if qualified(&self.program.arena, declared) { fmt_type_expr(&self.program.arena, declared) } else { self.types.display(ty) }
    }
}

impl Checked {
    // Only names that form part of the field type matter. In particular, a
    // public record may contain private implementation details of its own.
    pub(super) fn private_type(&self, ty: TyId) -> bool {
        let visit = |ty| self.private_type(ty);
        let nominal = |name: &str, origin: &Option<(usize, String, Vec<TyId>)>| match origin {
            Some((_, name, args)) => name.starts_with('_') || args.iter().copied().any(visit),
            None => name.starts_with('_'),
        };
        match self.types.get(ty) {
            Ty::Ptr { inner, .. } | Ty::Slice { inner, .. } | Ty::Array { inner, .. } | Ty::Opt(inner) => visit(*inner),
            Ty::Struct(id) => {
                let s = &self.types.structs[id.0 as usize];
                if let Some(sig) = s.erased_signature {
                    visit(sig) || self.types.erased_errors(ty).is_some_and(|e| e.payload_types().any(visit))
                } else if s.name.starts_with("__tup$") {
                    s.fields.iter().any(|f| visit(f.ty))
                } else { nominal(&s.name, &s.generic_origin) }
            }
            Ty::Enum(id) => {
                let e = &self.types.enums[id.0 as usize];
                nominal(&e.name, &e.generic_origin)
            }
            Ty::Iface(id) => self.types.ifaces[id.0 as usize].name.starts_with('_'),
            Ty::FnPtr { params, ret, errors } | Ty::Closure { params, ret, errors, .. } => {
                params.iter().copied().any(visit) || CallableErrors::result_types(*ret, errors.as_deref()).any(visit)
            }
            _ => false,
        }
    }

    // Uninstantiated records still have syntax for their type parameters.
    // An alias already has a resolved payload in its defining module.
    pub(super) fn private_template_type(&self, mi: usize, params: &[String], ty: &TypeExpr) -> bool {
        let visit = |t| self.private_template_type(mi, params, t);
        match ty {
            TypeExpr::Named(n) => n.starts_with('_') && !params.contains(n),
            TypeExpr::Qual(_, n) => n.starts_with('_'),
            TypeExpr::Generic { name, args, .. } => name.starts_with('_') || args.iter().any(visit),
            TypeExpr::Ptr { inner, .. } | TypeExpr::Slice { inner, .. } | TypeExpr::Array { inner, .. }
            | TypeExpr::Opt(inner) => visit(inner),
            TypeExpr::Tuple(items) => items.iter().any(visit),
            TypeExpr::FnPtr { params: args, ret, err_set, .. } | TypeExpr::Closure { params: args, ret, err_set, .. } => {
                args.iter().any(visit) || ret.as_deref().is_some_and(visit)
                    || err_set.as_ref().is_some_and(|e| self.private_payload(mi, params, e))
            }
            TypeExpr::Void => false,
        }
    }

    fn field_alias(&self, mi: usize, name: &str) -> Option<&ErrSet> {
        if let Some((prefix, member)) = name.split_once('.') {
            return self.err_aliases.get(&(self.lookup_member_mod(mi, prefix, member)?, member.to_owned()));
        }
        let lookup = |owner| self.err_aliases.get(&(owner, name.to_owned()));
        if let Some(local) = lookup(mi) { return Some(local); }
        if name.starts_with('_') { return None; }
        let mut glob = None;
        for imp in &self.program.modules[mi].imports {
            let Some(target) = imp.target else { continue };
            let owner = self.exports.owner(target, name);
            match &imp.items {
                ImportItems::List(items) if items.iter().any(|(n, _)| n == name) => {
                    if let Some(set) = lookup(owner) { return Some(set); }
                }
                ImportItems::All if glob.is_none() => glob = lookup(owner),
                _ => {}
            }
        }
        glob
    }

    fn private_payload(&self, mi: usize, params: &[String], set: &ErrSetExpr) -> bool {
        let removed = |tag: &str| set.sub.iter().any(|n| {
            self.field_alias(mi, n).map_or(n == tag, |alias| alias.contains(tag))
        });
        let mut payloads = set.payloads.iter().peekable();
        set.add.iter().enumerate().any(|(i, tag)| {
            if let Some((_, ty, _)) = payloads.next_if(|(slot, ..)| *slot == i) {
                return !removed(tag) && self.private_template_type(mi, params, ty);
            }
            self.field_alias(mi, tag).is_some_and(|set| set.iter().any(|t| {
                !removed(t) && set.payload(t).is_some_and(|id| self.private_type(id))
            }))
        })
    }

    pub(super) fn field_note(&self, mi: usize, opts: &super::SigsOpts, fields: &[FieldDecl],
        params: &[String], resolved: &[StructFieldInfo]) -> String {
        let mut note = String::new();
        if !opts.only_pub { return note; }
        for (i, f) in fields.iter().enumerate() {
            if !f.is_public() { continue; }
            let hidden = if let Some(info) = resolved.get(i) { self.private_type(info.ty) }
                else { self.private_template_type(mi, params, &f.ty) };
            if hidden {
                note.push_str(if note.is_empty() { " [module-private type in ." } else { ", ." });
                note.push_str(&f.name);
            }
        }
        if !note.is_empty() { note.push(']'); }
        note
    }
}

pub(super) fn layout(opts: &super::SigsOpts, info: &crate::types::StructInfo) -> String {
    if opts.layout { format!("({}/{})", info.layout.size, info.layout.align) } else { String::new() }
}
