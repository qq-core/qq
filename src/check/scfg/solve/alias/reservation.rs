//! Check that a nested scalar write finishes before the outer call uses the same slot.
use super::*;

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
        || f.fallible
        || f.has_trust
        || f.has_arena_trust
        || f.declared_effects.0 | f.inferred_effects.0 != 0
        || f.defaults.iter().any(Option::is_some)
    {
        return false;
    }
    let Some((id, _, req, ens, body)) = c.fn_bodies.get(f.id.0 as usize) else {
        return false;
    };
    if *id != f.id || !req.is_empty() || !ens.is_empty() || body.is_empty() {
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
