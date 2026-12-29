use super::{Arena, Expr, ExprId, FPart, GuardAction, Stmt, StmtId};

#[inline]
fn or_tb(a: (bool, bool), b: (bool, bool)) -> (bool, bool) {
    (a.0 || b.0, a.1 || b.1)
}

pub(in crate::check) fn stmts_trust_kind(arena: &Arena, stmts: &[StmtId]) -> (bool, bool) {
    stmts.iter().fold((false, false), |acc, &sid| {
        let failure = || arena.fail_payloads.get(&sid).map_or((false, false), |&e| expr_trust_kind(arena, e));
        or_tb(
            acc,
            match arena.get_stmt(sid).0 {
                Stmt::Trust { is_arena, body } => or_tb((true, *is_arena), stmts_trust_kind(arena, body)),
                Stmt::Defer(b) => stmts_trust_kind(arena, b),
                Stmt::While { cond, invs, body, .. } => {
                    invs.iter().fold(or_tb(expr_trust_kind(arena, *cond), stmts_trust_kind(arena, body)), |x, &e| {
                        or_tb(x, expr_trust_kind(arena, e))
                    })
                }
                Stmt::ForRange { start, end, filter, invs, body, .. } => {
                    let bounds = or_tb(expr_trust_kind(arena, *start), expr_trust_kind(arena, *end));
                    filter
                        .iter()
                        .chain(invs)
                        .fold(or_tb(bounds, stmts_trust_kind(arena, body)), |a, &e| or_tb(a, expr_trust_kind(arena, e)))
                }
                Stmt::ForIter { iter, filter, invs, body, .. } => filter
                    .iter()
                    .chain(invs.iter())
                    .fold(or_tb(expr_trust_kind(arena, *iter), stmts_trust_kind(arena, body)), |x, &e| {
                        or_tb(x, expr_trust_kind(arena, e))
                    }),
                Stmt::If { cond, then_body, elifs, else_body, .. } => {
                    let mut r = or_tb(expr_trust_kind(arena, *cond), stmts_trust_kind(arena, then_body));
                    for (_, c, b) in elifs {
                        r = or_tb(r, or_tb(expr_trust_kind(arena, *c), stmts_trust_kind(arena, b)));
                    }
                    or_tb(r, stmts_trust_kind(arena, else_body))
                }
                Stmt::Match { scrut, arms } => {
                    arms.iter().fold(expr_trust_kind(arena, *scrut), |x, a| or_tb(x, stmts_trust_kind(arena, &a.body)))
                }
                Stmt::Expr(e)
                | Stmt::With(e)
                | Stmt::IncDec { target: e, .. }
                | Stmt::UseBind { value: e, .. }
                | Stmt::Unpack { value: e, .. } => expr_trust_kind(arena, *e),
                Stmt::Assign { target, value, .. } => {
                    or_tb(expr_trust_kind(arena, *target), expr_trust_kind(arena, *value))
                }
                Stmt::DeclVar { value: Some(e), .. } | Stmt::Return(Some(e)) => expr_trust_kind(arena, *e),
                Stmt::Fail(_) => failure(),
                Stmt::Guard { cond, action } => or_tb(
                    expr_trust_kind(arena, *cond),
                    match action {
                        GuardAction::Return(Some(e)) => expr_trust_kind(arena, *e),
                        GuardAction::Fail(_) => failure(),
                        GuardAction::Break | GuardAction::Continue | GuardAction::Return(None) => (false, false),
                    },
                ),
                Stmt::Break | Stmt::Continue | Stmt::Return(None) | Stmt::DeclVar { value: None, .. } => {
                    (false, false)
                }
            },
        )
    })
}

fn expr_trust_kind(arena: &Arena, id: ExprId) -> (bool, bool) {
    match arena.get_expr(id).0 {
        Expr::Trust { is_arena, body } => or_tb((true, *is_arena), stmts_trust_kind(arena, body)),
        Expr::IfExpr { cond, then_body, elifs, else_body, .. } => {
            let mut r = or_tb(expr_trust_kind(arena, *cond), stmts_trust_kind(arena, then_body));
            for (_, c, b) in elifs {
                r = or_tb(r, or_tb(expr_trust_kind(arena, *c), stmts_trust_kind(arena, b)));
            }
            or_tb(r, stmts_trust_kind(arena, else_body))
        }
        Expr::MatchExpr { scrut, arms } => {
            arms.iter().fold(expr_trust_kind(arena, *scrut), |x, a| or_tb(x, stmts_trust_kind(arena, &a.body)))
        }
        Expr::Catch { inner, arms, .. } => {
            arms.iter().fold(expr_trust_kind(arena, *inner), |x, a| or_tb(x, stmts_trust_kind(arena, &a.body)))
        }
        Expr::Call { callee, args, .. } => {
            args.iter().fold(expr_trust_kind(arena, *callee), |x, a| or_tb(x, expr_trust_kind(arena, a.value)))
        }
        Expr::Unary { inner, .. }
        | Expr::Cast { inner, .. }
        | Expr::Try(inner)
        | Expr::AddrOf(inner)
        | Expr::Deref(inner)
        | Expr::Field { base: inner, .. } => expr_trust_kind(arena, *inner),
        Expr::Binary { lhs, rhs, .. } | Expr::Coalesce { lhs, rhs } | Expr::Index { base: lhs, idx: rhs, .. } => {
            or_tb(expr_trust_kind(arena, *lhs), expr_trust_kind(arena, *rhs))
        }
        Expr::Slice { base, start, end } => [*start, *end]
            .into_iter()
            .flatten()
            .fold(expr_trust_kind(arena, *base), |x, e| or_tb(x, expr_trust_kind(arena, e))),
        Expr::FStr(ps) => ps.iter().fold((false, false), |x, p| {
            if let FPart::Expr(e, _) = p { or_tb(x, expr_trust_kind(arena, *e)) } else { x }
        }),
        Expr::ArrayLit(es) | Expr::ChainedCmp { vals: es, .. } => {
            es.iter().fold((false, false), |x, &e| or_tb(x, expr_trust_kind(arena, e)))
        }
        Expr::InList { val, items } => {
            items.iter().fold(expr_trust_kind(arena, *val), |x, &e| or_tb(x, expr_trust_kind(arena, e)))
        }
        Expr::StructLit { fields, .. } => {
            fields.iter().fold((false, false), |x, f| or_tb(x, expr_trust_kind(arena, f.value)))
        }
        _ => (false, false),
    }
}
