use super::*;

fn expr_mentions_reflect(arena: &Arena, id: ExprId, is_type: &impl Fn(ExprId) -> bool) -> bool {
    let expr = |e| expr_mentions_reflect(arena, e, is_type);
    let ty = |t: &TypeExpr| t.any_bound(expr);
    let block = |b: &[StmtId]| stmts_need_reflect(arena, b, is_type);
    match arena.get_expr(id).0 {
        Expr::Field { base, name } =>
            ((matches!(name.as_str(), "fields" | "variants") || is_any_type_prop(name)) && is_type(*base))
                || expr(*base),
        Expr::Unary { inner, .. } | Expr::Deref(inner) | Expr::AddrOf(inner) | Expr::Try(inner) => expr(*inner),
        Expr::Cast { ty: t, inner } => ty(t) || expr(*inner),
        Expr::Binary { lhs, rhs, .. } | Expr::Coalesce { lhs, rhs }
        | Expr::Index { base: lhs, idx: rhs, .. } => expr(*lhs) || expr(*rhs),
        Expr::ChainedCmp { vals, .. } | Expr::ArrayLit(vals) => vals.iter().copied().any(expr),
        Expr::InList { val, items } => expr(*val) || items.iter().copied().any(expr),
        Expr::Call { callee, args, type_args, .. } =>
            type_args.iter().any(ty) || expr(*callee) || args.iter().any(|a| expr(a.value)),
        Expr::Slice { base, start, end } => expr(*base) || start.is_some_and(expr) || end.is_some_and(expr),
        Expr::StructLit { ty: t, fields } => t.as_ref().is_some_and(ty) || fields.iter().any(|f| expr(f.value)),
        Expr::FStr(ps) => ps.iter().any(|p| matches!(p, FPart::Expr(e, _) if expr(*e))),
        Expr::IfExpr { cond, then_body, elifs, else_body, .. } => expr(*cond) || block(then_body)
            || elifs.iter().any(|(_, c, b)| expr(*c) || block(b)) || block(else_body),
        Expr::MatchExpr { scrut, arms } => expr(*scrut) || arms.iter().any(|a| block(&a.body)),
        Expr::Trust { body, .. } => block(body),
        Expr::Lambda { params, body, .. } => params.iter().any(|p| p.ty.as_ref().is_some_and(ty)) || block(body),
        Expr::Catch { inner, arms, .. } => expr(*inner) || arms.iter().any(|a| block(&a.body)),
        Expr::GenericRef { base, type_args } => type_args.iter().any(ty) || expr(*base),
        _ => false,
    }
}

pub(in crate::check) fn stmts_need_reflect(
    arena: &Arena, stmts: &[StmtId], is_type: &impl Fn(ExprId) -> bool,
) -> bool {
    let expr = |e| expr_mentions_reflect(arena, e, is_type);
    let block = |b: &[StmtId]| stmts_need_reflect(arena, b, is_type);
    stmts.iter().any(|&sid| arena.fail_payloads.get(&sid).is_some_and(|&e| expr(e)) || match arena.get_stmt(sid).0 {
        Stmt::ForIter { iter, filter, invs, body, .. } =>
            expr(*iter) || filter.is_some_and(expr) || invs.iter().copied().any(expr) || block(body),
        Stmt::If { cond, then_body, elifs, else_body, .. } => expr(*cond) || block(then_body)
            || elifs.iter().any(|(_, c, b)| expr(*c) || block(b)) || block(else_body),
        Stmt::Match { scrut, arms } => expr(*scrut) || arms.iter().any(|a| block(&a.body)),
        Stmt::While { cond, invs, body, .. } => expr(*cond) || invs.iter().copied().any(expr) || block(body),
        Stmt::ForRange { start, end, filter, invs, body, .. } =>
            expr(*start) || expr(*end) || filter.is_some_and(expr) || invs.iter().copied().any(expr) || block(body),
        Stmt::Defer(b) | Stmt::Trust { body: b, .. } => block(b),
        Stmt::Assign { target, value, .. } => expr(*target) || expr(*value),
        Stmt::DeclVar { ty, value, .. } => value.is_some_and(expr) || ty.as_ref().is_some_and(|t| t.any_bound(expr)),
        Stmt::Expr(e) | Stmt::With(e) | Stmt::UseBind { value: e, .. }
        | Stmt::Unpack { value: e, .. } | Stmt::IncDec { target: e, .. } => expr(*e),
        Stmt::Return(v) => v.is_some_and(expr),
        Stmt::Guard { cond, action } => expr(*cond) || matches!(action, GuardAction::Return(Some(e)) if expr(*e)),
        Stmt::Fail(_) | Stmt::Break | Stmt::Continue => false,
    })
}
