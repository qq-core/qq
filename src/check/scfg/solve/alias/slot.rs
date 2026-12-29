//! Element addresses and the bindings that preserve them.
use super::*;
use crate::ast::Stmt;

// Distinct slot addresses can be disjoint even when references loaded from them alias.
pub(super) fn indexed_slot(c: &Checked, cfg: &Scfg, eid: ExprId) -> Option<(u64, u64)> {
    let mut id = match *c.program.arena.get_expr(eid).0 {
        Expr::AddrOf(inner) => inner,
        Expr::Index { .. } => eid,
        _ => return None,
    };
    for _ in 0..16 {
        match *c.program.arena.get_expr(id).0 {
            Expr::Field { base, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Struct(_))
                && matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) => id = base,
            Expr::Index { base, idx, .. } => {
                let Expr::Int(n) = *c.program.arena.get_expr(idx).0 else { return None };
                if !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. } | Ty::Slice { .. } | Ty::Bytes)
                    && c.vec_buf_elem(c.ty_of(base)).is_none() { return None; }
                // The descriptor must be a root or one of its inline fields.
                if !matches!(c.program.arena.get_expr(base).0, Expr::Ident(_) | Expr::Field { .. }) { return None; }
                table::fields(c, base)?;
                let key = expr_key(c, cfg, base, 0);
                return (key & (1 << 52) == 0).then_some((key, n));
            }
            _ => return None,
        }
    }
    None
}

pub(super) fn distinct_slots(c: &Checked, cfg: &Scfg, st: &State, a: &AliasPlace, b: &AliasPlace) -> bool {
    let slot = |p: &AliasPlace| {
        let id = p.expr?;
        indexed_slot(c, cfg, id).or_else(|| {
            if a.key != b.key { return None; }
            indexed_slot(c, cfg, saved_slot(c, cfg, st, id, p.key)?)
        })
    };
    slot(a).zip(slot(b)).is_some_and(|((a, i), (b, j))| a == b && i != j)
}

pub(super) fn binding(c: &Checked, cfg: &Scfg, st: &State, id: ExprId) -> Option<ExprId> {
    value_binding(c, cfg, st, id, false)
}

// A method on a copied pointer can change the record without replacing
// the pointer. Only a lookup of the pointer value can ignore those writes.
pub(super) fn value_binding(c: &Checked, cfg: &Scfg, st: &State, id: ExprId, pointer: bool) -> Option<ExprId> {
    let local = expr_key(c, cfg, id, 0);
    let indirect = pointer && matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. });
    if root_kind(local) != SC_ROOT_LOCAL || st.is_addressed(local) || !indirect && !write::local_copy(cfg, local) {
        return None;
    }
    let mut binding = None;
    for o in &cfg.ops {
        if o.kind == SC_SWAP && (root_key(cfg, o.src) == local || root_key(cfg, o.place) == local) { return None; }
        if indirect && o.kind == SC_BORROW && root_key(cfg, o.place) == local
            && cfg.places[o.place as usize].projection_len == 0 { return None; }
        if root_key(cfg, o.dst) != local { continue; }
        let dst = &cfg.places[o.dst as usize];
        if dst.projection_len != 0 {
            if indirect && o.kind == SC_ASSIGN
                && cfg.projections.get(dst.projection_start as usize)?.kind == SC_PROJ_FIELD {
                continue;
            }
            return None;
        }
        let typed = o.kind == SC_COPY && o.subkind == 0 && o.place == SC_NO && o.flags == 0;
        if !typed && (o.kind != SC_ASSIGN || o.subkind != op_code(crate::ast::AssignOp::Set))
            || o.origin_expr == SC_NO || binding.is_some() {
            return None;
        }
        let source = ExprId(o.origin_expr);
        if c.ty_of(source) != c.ty_of(id) { return None; }
        binding = Some(source);
    }
    binding
}

// Recover a saved element address only for a stable incoming array or slice.
// In particular, a function returning a pointer need not return its input.
fn saved_slot(c: &Checked, cfg: &Scfg, st: &State, mut id: ExprId, key: u64) -> Option<ExprId> {
    let arena = &c.program.arena;
    if st.saturated || root_kind(key) != SC_ROOT_PARAM || key != root_only(key) { return None; }
    for _ in 0..8 {
        if matches!(arena.get_expr(id).0, Expr::Ident(_)) {
            id = binding(c, cfg, st, id)?;
            continue;
        }
        if let Expr::Call { callee, args, .. } = arena.get_expr(id).0 {
            let ExprRes::Fn(fid) = c.expr_res.get(callee)? else { return None };
            let sig = c.fns.get(fid.0 as usize)?;
            let [(name, ty, false)] = sig.params.as_slice() else { return None };
            let [arg] = args.as_slice() else { return None };
            let (f, _, req, ens, body) = c.fn_bodies.get(fid.0 as usize)?;
            if f != fid || sig.recv.is_some() || sig.recv_enum.is_some() || sig.fallible || sig.has_trust
                || sig.has_arena_trust || sig.declared_effects.0 | sig.inferred_effects.0 != 0
                || sig.ret != *ty || c.ty_of(arg.value) != *ty
                || !req.is_empty() || !ens.is_empty() || body.len() != 1 { return None; }
            let (Stmt::Expr(e) | Stmt::Return(Some(e))) = arena.get_stmt(body[0]).0 else { return None };
            if !matches!(c.expr_res.get(e), Some(ExprRes::Local(n)) if n == name) { return None; }
            id = arg.value;
            continue;
        }
        break;
    }
    let Expr::AddrOf(elem) = *arena.get_expr(id).0 else { return None };
    let Expr::Index { base, .. } = *arena.get_expr(elem).0 else { return None };
    if !matches!(arena.get_expr(base).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&base), Some(ExprRes::Local(_))) || expr_key(c, cfg, base, 0) != key
        || !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. } | Ty::Slice { .. })
        || write::storage(c, c.ty_of(elem)) & !write::BYTE != 0 { return None; }
    table::stable_input(c, cfg, key).then_some(id)
}
