//! Prove which parts of a value a callee can observe during an alias check.
use super::*;

// Prove that a copy can only inspect lengths and addresses. A callee
// that loads a descriptor from its output also reads the stored loan.
fn copy_value(c: &Checked, id: ExprId, depth: u8) -> bool {
    if depth > 12 { return false; }
    match *c.program.arena.get_expr(id).0 {
        Expr::Int(_) => true,
        Expr::Ident(_) => matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) && is_scalar_ty(c, c.ty_of(id)),
        Expr::Field { base, .. } => matches!(c.expr_res.get(&id), Some(ExprRes::SliceLen | ExprRes::SlicePtr))
            && matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))),
        Expr::Binary { lhs, rhs, .. } => copy_value(c, lhs, depth + 1) && copy_value(c, rhs, depth + 1),
        _ => false,
    }
}

fn copies_bytes(c: &Checked, fid: u32) -> bool {
    use crate::ast::{AssignOp, Stmt};
    let Some(f) = c.fns.get(fid as usize) else { return false };
    let [(dst, dt, false), (src, st, false)] = f.params.as_slice() else { return false };
    if *dt != c.types.bytes || f.recv.is_some() || f.recv_enum.is_some() || f.fallible || f.ret != c.types.u64_
        || !matches!(c.types.get(*st), Ty::Slice { inner, is_const: true } if *inner == c.types.u8_)
        || f.defaults.iter().any(Option::is_some) { return false; }
    let Some((id, _, reqs, ens, body)) = c.fn_bodies.get(fid as usize) else { return false };
    if *id != f.id || !reqs.is_empty() || !ens.is_empty() { return false; }
    let &[init, limit, copy, result] = body.as_slice() else { return false };
    let arena = &c.program.arena;
    let local = |id| match c.expr_res.get(&id) {
        Some(ExprRes::Local(name)) => Some(name),
        _ => None,
    };
    let field = |id, kind| {
        let Expr::Field { base, .. } = *arena.get_expr(id).0 else { return None };
        if !matches!((kind, c.expr_res.get(&id)),
            (true, Some(ExprRes::SlicePtr)) | (false, Some(ExprRes::SliceLen))) { return None; }
        local(base)
    };
    // The copy count must be bounded by both windows.
    let Stmt::Assign { target, op: AssignOp::Set, value: a } = *arena.get_stmt(init).0 else { return false };
    let Stmt::Assign { target: cap, op: AssignOp::Min, value: b } = *arena.get_stmt(limit).0 else { return false };
    let Some(count) = local(target) else { return false };
    if local(cap) != Some(count) || c.ty_of(target) != c.types.u64_
        || !matches!((field(a, false), field(b, false)), (Some(p), Some(q))
            if (p == dst && q == src) || (p == src && q == dst)) { return false; }
    let (Stmt::Expr(ret) | Stmt::Return(Some(ret))) = *arena.get_stmt(result).0 else { return false };
    if local(ret) != Some(count) { return false; }
    let Stmt::Trust { body, .. } = arena.get_stmt(copy).0 else { return false };
    let &[branch] = body.as_slice() else { return false };
    let Stmt::If { cond_bind: None, cond, then_body, elifs, else_body } = arena.get_stmt(branch).0
        else { return false };
    if !elifs.is_empty() || !else_body.is_empty() || !copy_value(c, *cond, 0) { return false; }
    let &[stmt] = then_body.as_slice() else { return false };
    let Stmt::Expr(e) = *arena.get_stmt(stmt).0 else { return false };
    let Expr::Call { args, .. } = arena.get_expr(e).0 else { return false };
    let [d, s, n] = args.as_slice() else { return false };
    let resolved = super::super::super::summary::resolved_call(c, e.0);
    matches!(resolved, Some(ExprRes::Builtin(Builtin::MemCopy))) && local(n.value) == Some(count)
        && field(d.value, true) == Some(dst) && field(s.value, true) == Some(src)
}

// A nested write in a slice bound must not be hidden by the copy proof.
fn window(c: &Checked, id: ExprId) -> Option<ExprId> {
    let Expr::Slice { base, start, end } = *c.program.arena.get_expr(id).0 else { return None };
    [start, end].into_iter().flatten().all(|e| copy_value(c, e, 0)).then_some(base)
}

// A slice of a stable byte view cannot point into a later inline
// array. Local aliases must have a single source, including on back edges.
fn input_bytes(c: &Checked, cfg: &Scfg, st: &State, mut id: ExprId) -> bool {
    for _ in 0..8 {
        if let Some(base) = window(c, id) { id = base; continue; }
        let ty = c.ty_of(id);
        if ty != c.types.str_
            && !matches!(c.types.get(ty), Ty::Slice { is_const: true, inner } if *inner == c.types.u8_) {
            return false;
        }
        if !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) { return false; }
        let key = expr_key(c, cfg, id, 0);
        if root_kind(key) == SC_ROOT_PARAM { return copy::incoming_parameter(c, cfg, st, id, key); }
        if root_kind(key) != SC_ROOT_LOCAL || key != root_only(key) || st.is_addressed(key) { return false; }
        let mut binding = None;
        for o in &cfg.ops {
            if o.kind == SC_SWAP && (root_key(cfg, o.src) == key || root_key(cfg, o.place) == key) { return false; }
            if root_key(cfg, o.dst) != key { continue; }
            if o.origin_expr == SC_NO || binding.is_some() || cfg.places[o.dst as usize].projection_len != 0 {
                return false;
            }
            let source = ExprId(o.origin_expr);
            // A typed declaration copies the descriptor from a slice or a named view.
            let typed = o.kind == SC_COPY && o.subkind == 0 && o.place == SC_NO && o.flags == 0
                && c.ty_of(source) == ty
                && matches!(c.program.arena.get_expr(source).0, Expr::Slice { .. } | Expr::Ident(_));
            if !typed && (o.kind != SC_ASSIGN || o.subkind != op_code(crate::ast::AssignOp::Set)) {
                return false;
            }
            binding = Some(source);
        }
        let Some(value) = binding else { return false };
        id = value;
    }
    false
}

fn copy_args(c: &Checked, call: u32) -> Option<(ExprId, ExprId)> {
    let mut args = actual_args(c, call);
    let (a, b) = (args.next()?, args.next()?);
    if args.next().is_some() { return None; }
    let (dst, src) = match (a.param?, b.param?) {
        (0, 1) => (a, b),
        (1, 0) => (b, a),
        _ => return None,
    };
    let base = window(c, dst.expr)?;
    matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))).then_some((base, src.expr))
}

pub(super) fn byte_windows(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp) -> bool {
    if st.saturated || op.place != SC_NO { return false; }
    let Some(ExprRes::Fn(fid)) = super::super::super::summary::resolved_call(c, op.origin_expr) else { return false };
    let Some((base, src)) = copy_args(c, op.origin_expr) else { return false };
    let Some(f) = cfg.function(c) else { return false };
    if f.has_trust || f.has_arena_trust
        || (f.declared_effects.0 | f.inferred_effects.0) & crate::types::Effects::MEM.0 != 0
        || !copies_bytes(c, fid.0) || !input_bytes(c, cfg, st, src) { return false; }
    let key = expr_key(c, cfg, base, 0);
    let ty = c.ty_of(base);
    // An incoming view cannot reach storage allocated in this frame.
    root_kind(key) == SC_ROOT_LOCAL && key == root_only(key)
        && matches!(c.types.get(ty), Ty::Array { inner, .. } if *inner == c.types.u8_)
}
