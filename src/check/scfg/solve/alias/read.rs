//! Certify that evaluating an operand cannot write to another argument.
use super::*;

#[derive(Clone, Copy)]
enum Scope { Caller, Callee, Observer, Operand }

impl Facts {
    // A scalar observer may read vector elements. A cast could return an address as an integer.
    pub(in crate::check::scfg) fn vector_observer(&self, c: &Checked, call: ExprId) -> bool {
        reads_only(c, self, call, 0, &mut 384, Scope::Observer)
    }
}

// An optional lookup may copy a plain value inside a scalar reader.
// Count the field checks against the same budget as the expression walk.
fn copied_option(c: &Checked, facts: &Facts, ty: crate::types::TyId, scope: Scope, budget: &mut usize) -> bool {
    if !matches!(scope, Scope::Callee) { return false; }
    let Ty::Opt(inner) = *c.types.get(ty) else { return false };
    let leaf = |t| t == c.types.str_ || is_scalar_ty(c, t);
    if leaf(inner) { return true; }
    let Ty::Struct(sid) = *c.types.get(inner) else { return false };
    let Some(record) = c.types.structs.get(sid.0 as usize) else { return false };
    if record.opaque || facts.moves(inner) || facts.owns(inner) || record.fields.len() > *budget { return false; }
    *budget -= record.fields.len();
    record.fields.iter().all(|field| leaf(field.ty))
}

// Summary bits alone cannot certify a read. In particular, a deferred
// action or a write through an iterator binding may lack a parameter bit.
fn reads_only(c: &Checked, facts: &Facts, call: ExprId, d: u8, budget: &mut usize, scope: Scope) -> bool {
    let Expr::Call { callee, ref args, .. } = *c.program.arena.get_expr(call).0 else { return false };
    let Some(sig) = call_sig(c, callee) else { return false };
    match c.expr_res.get(&callee) {
        Some(ExprRes::Fn(_)) if sig.recv.is_none() && sig.recv_enum.is_none() => {}
        Some(ExprRes::MethodCall { .. }) if sig.recv.is_some() => {
            let Expr::Field { base, .. } = *c.program.arena.get_expr(callee).0 else { return false };
            if !matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. }) { return false; }
        }
        _ => return false,
    }
    if matches!(scope, Scope::Observer) {
        let Some((first, rest)) = sig.params.split_first() else { return false };
        if sig.recv.is_some() || first.2 || !matches!(c.types.get(first.1), Ty::Ptr { is_const: true, .. })
            || !rest.iter().all(|p| is_scalar_ty(c, p.1)) { return false; }
    }
    let fid = &sig.id;
    if matches!(scope, Scope::Operand)
        && (sig.recv.is_some() || sig.params.len() != args.len() || c.erased_generated.contains(fid)
            || facts.cleanup.has_drops(*fid) || sig.params.iter().any(|p| !is_scalar_ty(c, p.1))) {
        return false;
    }
    if super::super::super::summary::is_close(sig) || sig.has_trust || sig.has_arena_trust || sig.fallible
        || sig.declared_effects.0 | sig.inferred_effects.0 != 0
        || sig.params.len() >= 64 || sig.defaults.iter().any(Option::is_some) { return false; }
    // Only the inner calls can return a string or optional value.
    if !is_scalar_ty(c, sig.ret) && (!matches!(scope, Scope::Callee) || sig.ret != c.types.str_)
        && !copied_option(c, facts, sig.ret, scope, budget) { return false; }
    // A by-value owner can run its close method on exit.
    if sig.params.iter().any(|p| facts.moves(p.1) || facts.owns(p.1)) { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid.0 as usize) else { return false };
    let scope = if matches!(scope, Scope::Caller) { Scope::Callee } else { scope };
    id == fid && reqs.is_empty() && ens.is_empty() && !body.is_empty() && read_block(c, facts, body, d, budget, scope)
}

// Only callees have private locals. Keep caller blocks with assignments
// out of the proof, including those nested in bounds and comparisons.
pub(super) fn expr(
    c: &Checked, facts: &Facts, id: ExprId, d: u8, budget: &mut usize, caller: bool,
) -> bool {
    read_expr(c, facts, id, d, budget, if caller { Scope::Caller } else { Scope::Callee })
}

// A cast or slice bound must leave later split points unchanged.
pub(super) fn scalar_operand(c: &Checked, facts: &Facts, id: ExprId, budget: &mut usize) -> bool {
    read_expr(c, facts, id, 0, budget, Scope::Operand)
}

fn read_expr(
    c: &Checked, facts: &Facts, id: ExprId, d: u8, budget: &mut usize, scope: Scope,
) -> bool {
    if d > 24 || *budget == 0 { return false; }
    *budget -= 1;
    let n = d + 1;
    let expr = c.program.arena.get_expr(id).0;
    if matches!(scope, Scope::Operand) {
        let plan = &c.drops.implicit;
        if plan.temps.contains_key(&id) || plan.discarded.contains_key(&id) { return false; }
        if matches!(expr, Expr::Float(_)) { return true; }
        if !matches!(expr, Expr::Ident(_) | Expr::Field { .. } | Expr::Index { .. }
            | Expr::Slice { .. } | Expr::Cast { .. } | Expr::Str(_)) && !is_scalar_ty(c, c.ty_of(id)) { return false; }
    }
    let mut child = |e| read_expr(c, facts, e, n, budget, scope);
    match expr {
        Expr::Int(_) | Expr::Bool(_) | Expr::Char(_) | Expr::Str(_) | Expr::Ident(_) => true,
        Expr::None => copied_option(c, facts, c.ty_of(id), scope, budget),
        Expr::Call { .. } | Expr::Cast { .. } if matches!(scope, Scope::Observer) => false,
        Expr::ChainedCmp { vals, .. } => vals.iter().all(|e| child(*e)),
        Expr::InList { val, items } => child(*val)
            && items.iter().all(|e| child(*e)),
        Expr::Field { base, .. } | Expr::Unary { inner: base, .. } | Expr::Cast { inner: base, .. } =>
            child(*base),
        Expr::Binary { lhs, rhs, .. } | Expr::Index { base: lhs, idx: rhs, .. } =>
            child(*lhs) && child(*rhs),
        Expr::Slice { base, start, end } => (matches!(scope, Scope::Operand)
            || matches!(scope, Scope::Callee) && c.ty_of(*base) == c.types.str_ && c.ty_of(id) == c.types.str_)
            && child(*base) && start.is_none_or(&mut child) && end.is_none_or(child),
        Expr::IfExpr { cond_bind, cond, then_body, elifs, else_body } =>
            !matches!(scope, Scope::Caller) && elifs.is_empty() && child(*cond)
                && (cond_bind.is_none() || copied_option(c, facts, c.ty_of(*cond), scope, budget))
                && read_block(c, facts, then_body, n, budget, scope)
                && read_block(c, facts, else_body, n, budget, scope),
        Expr::Call { callee, args, .. } => child(*callee) && args.iter().all(|a| child(a.value))
            && reads_only(c, facts, id, n, budget, scope),
        _ => false,
    }
}

// A with binding evaluates its initializer like a local assignment.
// Check subsequent uses through their own resolved fields and calls.
fn read_binding(c: &Checked, facts: &Facts, id: ExprId, d: u8, budget: &mut usize, scope: Scope) -> bool {
    let ty = c.ty_of(id);
    if matches!(scope, Scope::Observer) && !is_scalar_ty(c, ty) { return false; }
    if facts.moves(ty) || facts.owns(ty) { return false; }
    let value = match *c.program.arena.get_expr(id).0 { Expr::AddrOf(inner) => inner, _ => id };
    read_expr(c, facts, value, d, budget, scope)
}

// Indexed loops copy each scalar. A user iterator may write through next().
fn scalar_iteration(c: &Checked, sid: crate::ast::StmtId, iter: ExprId) -> bool {
    let Some(&item) = c.stmt_var_ty.get(&sid) else { return false };
    if !is_scalar_ty(c, item) { return false; }
    let ty = c.ty_of(iter);
    match c.types.get(ty) {
        Ty::Struct(_) => matches!(c.vec_buf_elem(ty), Some((_, false, elem)) if elem == item),
        Ty::Ptr { .. } => false,
        _ => c.types.elem_ty(ty) == Some(item),
    }
}

fn read_block(
    c: &Checked, facts: &Facts, body: &[crate::ast::StmtId], d: u8, budget: &mut usize, scope: Scope,
) -> bool {
    use crate::ast::Stmt;
    if d > 24 || body.len() > *budget { return false; }
    *budget -= body.len();
    let n = d + 1;
    body.iter().all(|&s| match c.program.arena.get_stmt(s).0 {
        Stmt::Expr(e) | Stmt::Return(Some(e)) => read_expr(c, facts, *e, n, budget, scope),
        Stmt::If { cond_bind, cond, then_body, elifs, else_body } =>
            elifs.is_empty() && read_expr(c, facts, *cond, n, budget, scope)
                && (cond_bind.is_none() || copied_option(c, facts, c.ty_of(*cond), scope, budget))
                && read_block(c, facts, then_body, n, budget, scope)
                && read_block(c, facts, else_body, n, budget, scope),
        _ if matches!(scope, Scope::Operand) => false,
        Stmt::With(e) => read_binding(c, facts, *e, n, budget, scope),
        Stmt::DeclVar { value: Some(e), .. } => c.stmt_var_ty.get(&s).is_some_and(|&ty| {
            !facts.moves(ty) && !facts.owns(ty) && read_binding(c, facts, *e, n, budget, scope)
        }),
        Stmt::Assign { target, value, .. } => {
            matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
                && matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_))
                && read_binding(c, facts, *value, n, budget, scope)
        }
        Stmt::IncDec { target, .. } => is_scalar_ty(c, c.ty_of(*target))
            && matches!(c.expr_res.get(target), Some(ExprRes::Local(_)))
            && matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_)),
        Stmt::While { bind: None, cond, invs, body } => invs.is_empty()
            && read_expr(c, facts, *cond, n, budget, scope) && read_block(c, facts, body, n, budget, scope),
        Stmt::Break | Stmt::Continue => matches!(scope, Scope::Callee),
        Stmt::ForIter { iter, filter, invs, body, .. } => matches!(scope, Scope::Callee)
            && invs.is_empty() && scalar_iteration(c, s, *iter)
            && read_expr(c, facts, *iter, n, budget, scope)
            && filter.is_none_or(|e| read_expr(c, facts, e, n, budget, scope))
            && read_block(c, facts, body, n, budget, scope),
        Stmt::ForRange { start, end, filter: None, invs, body, .. } => invs.is_empty()
            && read_expr(c, facts, *start, n, budget, scope) && read_expr(c, facts, *end, n, budget, scope)
            && read_block(c, facts, body, n, budget, scope),
        _ => false,
    })
}

// A const byte slice has no nested pointers. Keep this fact local to read-only
// calls because a write to a sibling field can still change the backing bytes.
pub(super) fn byte_field(c: &Checked, cfg: &Scfg, ptr: ExprId, id: ExprId) -> bool {
    let ty = c.ty_of(id);
    if !matches!(c.types.get(ty), Ty::Slice { inner, is_const: true } if *inner == c.types.u8_) { return false; }
    let Expr::Field { base, .. } = *c.program.arena.get_expr(id).0 else { return false };
    let Some(ExprRes::FieldAccess(sid, i)) = c.expr_res.get(&id) else { return false };
    let record = &c.types.structs[sid.0 as usize];
    !record.opaque && record.fields.get(*i).is_some_and(|f| f.ty == ty)
        && matches!(c.program.arena.get_expr(base).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) && c.ty_of(base) == c.ty_of(ptr)
        && expr_key(c, cfg, base, 0) == expr_key(c, cfg, ptr, 0)
}
