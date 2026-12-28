use super::fmt_type_expr;
use crate::ast::{Arena, ArrayLen, Expr, ExprId, TypeExpr};
use crate::check::Checked;
use crate::types::TyId;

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
