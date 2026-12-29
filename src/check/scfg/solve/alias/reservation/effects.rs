use super::*;
use crate::check::scfg::summary::is_close;

// Check the body, including implicit helpers. Summary bits alone can
// miss a deferred action, an indirect store or a write through a view.
pub(super) fn scalar_method(
    c: &Checked,
    facts: &Facts,
    call: ExprId,
    d: u8,
    budget: &mut usize,
) -> bool {
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(call).0 else {
        return false;
    };
    if d > 12
        || !matches!(
            c.expr_res.get(callee),
            Some(ExprRes::MethodCall { .. } | ExprRes::Fn(_))
        )
    {
        return false;
    }
    let Some(f) = call_sig(c, *callee) else {
        return false;
    };
    let Some(body) = scalar_body(c, f) else {
        return false;
    };
    if f.recv.is_none()
        || f.recv_enum.is_some()
        || is_close(f)
        || f.params.len() != args.len()
        || args.len() >= 63
        || !is_scalar_ty(c, f.ret)
        || f.params.iter().any(|p| !is_scalar_ty(c, p.1))
        || !args
            .iter()
            .all(|a| read::expr(c, facts, a.value, d, budget, true))
    {
        return false;
    }
    scalar_effects(c, facts, body, d + 1, budget)
}

fn scalar_effects(
    c: &Checked,
    facts: &Facts,
    body: &[crate::ast::StmtId],
    d: u8,
    budget: &mut usize,
) -> bool {
    use crate::ast::Stmt;
    if d > 12 || body.len() > *budget {
        return false;
    }
    *budget -= body.len();
    let arena = &c.program.arena;
    for s in body {
        let id = match arena.get_stmt(*s).0 {
            Stmt::If {
                cond_bind: None,
                cond,
                then_body,
                elifs,
                else_body,
            } => {
                if !read::expr(c, facts, *cond, d, budget, true)
                    || !scalar_effects(c, facts, then_body, d + 1, budget)
                    || !scalar_effects(c, facts, else_body, d + 1, budget)
                {
                    return false;
                }
                for (bind, cond, block) in elifs {
                    if bind.is_some()
                        || !read::expr(c, facts, *cond, d, budget, true)
                        || !scalar_effects(c, facts, block, d + 1, budget)
                    {
                        return false;
                    }
                }
                continue;
            }
            stmt @ (Stmt::Assign { target, .. } | Stmt::IncDec { target, .. }) => {
                let ty = c.ty_of(*target);
                let valid = match *arena.get_expr(*target).0 {
                    Expr::Index { base, idx, .. } => {
                        is_scalar_ty(c, ty)
                            && matches!(arena.get_expr(base).0, Expr::Ident(_))
                            && matches!(c.expr_res.get(&base), Some(ExprRes::SelfField(..)))
                            && matches!(c.vec_buf_elem(c.ty_of(base)), Some((_, false, elem)) if elem == ty)
                            && read::expr(c, facts, idx, d, budget, true)
                    }
                    Expr::Ident(_) => {
                        matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                            || is_scalar_ty(c, ty)
                                && matches!(c.expr_res.get(target), Some(ExprRes::SelfField(..)))
                    }
                    _ => false,
                };
                if !valid {
                    return false;
                }
                let Stmt::Assign { value, .. } = stmt else {
                    if !is_scalar_ty(c, ty) {
                        return false;
                    }
                    continue;
                };
                let ty = c.ty_of(*value);
                if facts.moves(ty) || facts.owns(ty) {
                    return false;
                }
                if let Expr::AddrOf(e) = *arena.get_expr(*value).0 {
                    e
                } else {
                    *value
                }
            }
            Stmt::Expr(id) | Stmt::Return(Some(id)) => *id,
            _ => return false,
        };
        if matches!(*arena.get_expr(id).0, Expr::Call { callee, .. }
            if implicit_receiver(c, callee))
        {
            if !scalar_method(c, facts, id, d + 1, budget) {
                return false;
            }
        } else if !read::expr(c, facts, id, d, budget, true) {
            return false;
        }
    }
    true
}
