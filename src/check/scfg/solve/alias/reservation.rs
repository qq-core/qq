//! Check that a nested scalar write finishes before the outer call uses the same slot.
use super::*;

fn scalar_body<'a>(c: &'a Checked, f: &crate::check::FnSig) -> Option<&'a [crate::ast::StmtId]> {
    if f.has_trust
        || f.has_arena_trust
        || f.fallible
        || f.declared_effects.0 | f.inferred_effects.0 != 0
        || f.defaults.iter().any(Option::is_some)
    {
        return None;
    }
    let (id, _, req, ens, body) = c.fn_bodies.get(f.id.0 as usize)?;
    (*id == f.id && req.is_empty() && ens.is_empty() && !body.is_empty()).then_some(body)
}

fn reservation_call(c: &Checked, sum: &Summary, call: ExprId, count: usize) -> bool {
    let Expr::Call { callee, args, .. } = c.program.arena.get_expr(call).0 else {
        return false;
    };
    if args.len() != count || !matches!(c.expr_res.get(callee), Some(ExprRes::Fn(_))) {
        return false;
    }
    let Some(f) = call_sig(c, *callee) else {
        return false;
    };
    if f.recv.is_some()
        || f.recv_enum.is_some()
        || f.params.len() != count
        || scalar_body(c, f).is_none()
    {
        return false;
    }
    if f.params.iter().any(|p| p.2)
        || actual_args(c, call.0)
            .enumerate()
            .any(|(i, a)| a.param != Some(i) || f.params[i].1 != c.ty_of(a.expr))
    {
        return false;
    }
    let cs = call_summary(c, sum, call.0);
    split_contract(c, sum, call, *callee, cs)
        && !cs.ret_all
        && !cs.glob_all
        && !cs.is_arena
        && (cs.mut_p | cs.scalar_mut) == 2
        && (cs.close_p | cs.reset_p | cs.invoke_p | cs.close_borrow | cs.must_close | cs.glob_mut)
            == 0
}

// The inner scalar call finishes before the outer call uses its first
// operand. Only a direct parameter or the address of a scalar local is stable.
pub(super) fn stable_slot(
    c: &Checked,
    cfg: &Scfg,
    st: &State,
    sum: &Summary,
    call: ExprId,
    vals: &[AliasPlace],
) -> bool {
    let Some((effect, prior)) = vals.split_last() else {
        return false;
    };
    if effect.group != 1 || effect.expr.is_some() || !effect.mutable || prior.is_empty() {
        return false;
    }
    let key = effect.key;
    if st.saturated || key != root_only(key) || c.ty_of(call) != c.types.void {
        return false;
    }
    let arena = &c.program.arena;
    let Expr::Call { args, .. } = arena.get_expr(call).0 else {
        return false;
    };
    let [slot, scalar] = args.as_slice() else {
        return false;
    };
    if prior
        .iter()
        .any(|v| v.group != 0 || v.key != key || v.expr != Some(slot.value))
    {
        return false;
    }
    let Expr::Call { args, .. } = arena.get_expr(scalar.value).0 else {
        return false;
    };
    let [other] = args.as_slice() else {
        return false;
    };
    let ty = c.ty_of(slot.value);
    if ty != c.ty_of(other.value)
        || !matches!(c.types.get(ty),
        Ty::Ptr { inner, is_const: false } if is_scalar_ty(c, *inner))
    {
        return false;
    }
    let stable = |id| {
        let local = match *arena.get_expr(id).0 {
            Expr::AddrOf(x) if root_kind(key) == SC_ROOT_LOCAL => x,
            Expr::Ident(_) if root_kind(key) == SC_ROOT_PARAM => id,
            _ => return false,
        };
        matches!(arena.get_expr(local).0, Expr::Ident(_))
            && matches!(c.expr_res.get(&local), Some(ExprRes::Local(_)))
            && expr_key(c, cfg, local, 0) == key
    };
    stable(slot.value)
        && stable(other.value)
        && !st.deps.iter().any(|d| d.place == key)
        && (root_kind(key) != SC_ROOT_PARAM
            || copy::incoming_parameter(c, cfg, st, slot.value, key))
        && reservation_call(c, sum, call, 2)
        && reservation_call(c, sum, scalar.value, 1)
}

// A stable incoming pointer is evaluated first. The method returns
// a scalar before the outer call starts, so no second loan survives.
pub(super) fn completed_scalar(
    c: &Checked,
    cfg: &Scfg,
    st: &State,
    facts: &Facts,
    call: ExprId,
) -> bool {
    let arena = &c.program.arena;
    let Expr::Call { callee, args, .. } = arena.get_expr(call).0 else {
        return false;
    };
    let Some(f) = call_sig(c, *callee) else {
        return false;
    };
    let [first, inner] = args.as_slice() else {
        return false;
    };
    if f.params.len() != 2
        || f.recv.is_some()
        || f.recv_enum.is_some()
        || scalar_body(c, f).is_none()
        || (!is_scalar_ty(c, f.ret) && f.ret != c.types.void)
        || args
            .iter()
            .zip(&f.params)
            .any(|(a, p)| p.2 || a.name.is_some() || p.1 != c.ty_of(a.value))
    {
        return false;
    }
    let ty = c.ty_of(first.value);
    if !matches!(c.types.get(ty), Ty::Ptr { inner, is_const: false }
        if matches!(c.types.get(*inner), Ty::Struct(_)))
        || !is_scalar_ty(c, c.ty_of(inner.value))
        || !matches!(c.expr_res.get(&first.value), Some(ExprRes::Local(_)))
    {
        return false;
    }
    let key = expr_key(c, cfg, first.value, 0);
    if !copy::incoming_parameter(c, cfg, st, first.value, key)
        || st
            .deps
            .iter()
            .any(|x| root_only(x.place) == key && x.physical())
    {
        return false;
    }
    let Expr::Call { callee, .. } = *arena.get_expr(inner.value).0 else {
        return false;
    };
    let Expr::Field { base, .. } = *arena.get_expr(callee).0 else {
        return false;
    };
    c.ty_of(base) == ty
        && matches!(arena.get_expr(base).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_)))
        && expr_key(c, cfg, base, 0) == key
        && scalar_method(c, facts, inner.value, 0, &mut 256)
}

// Check the body, including implicit helpers. Summary bits alone can
// miss a deferred action, an indirect store or a write through a view.
fn scalar_method(c: &Checked, facts: &Facts, call: ExprId, d: u8, budget: &mut usize) -> bool {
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
        || super::super::super::summary::is_close(f)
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
