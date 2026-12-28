//! Resolve the storage of a view descriptor returned by address.
use super::*;
use super::super::super::summary::FnSummary;
use crate::ast::Stmt;

pub(super) fn returned(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, cs: &FnSummary,
                       callee: Option<u32>, recv: Option<ExprId>) -> bool {
    if st.saturated || st.trust != 0 || cs.ret_b != 1 || cs.ret_a != 0 || cs.ret_all || cs.wide != 0 { return false; }
    let (Some(fid), Some(recv)) = (callee, recv) else { return false; };
    let f = &c.fns[fid as usize];
    let Some(sid) = f.recv else { return false; };
    if !f.params.is_empty() || f.fallible || !f.errs.is_empty() || f.has_trust || f.has_arena_trust { return false; }
    let Some((body_fid, _, req, ens, body)) = c.fn_bodies.get(fid as usize) else { return false; };
    let [stmt] = body.as_slice() else { return false; };
    if *body_fid != f.id || !req.is_empty() || !ens.is_empty() { return false; }
    let (Stmt::Expr(value) | Stmt::Return(Some(value))) = *c.program.arena.get_stmt(*stmt).0 else { return false; };
    let Expr::AddrOf(field) = *c.program.arena.get_expr(value).0 else { return false; };
    let ty = c.ty_of(field);
    if expr_ty(c, op.origin_expr) != Some(f.ret) || !matches!(c.types.get(ty), Ty::Str | Ty::Bytes | Ty::Slice { .. })
        || !matches!(c.types.get(f.ret), Ty::Ptr { inner, .. } if *inner == ty)
        || c.ty_of(value) != f.ret { return false; }
    let i = match (c.program.arena.get_expr(field).0, c.expr_res.get(&field)) {
        (Expr::Ident(_), Some(ExprRes::SelfField(s, i))) if *s == sid => *i,
        (Expr::Field { base, .. }, Some(ExprRes::FieldAccess(s, i))) if *s == sid
            && matches!(c.expr_res.get(base), Some(ExprRes::Local(name)) if name == "self") => *i,
        _ => return false,
    };
    let ptr = matches!(c.types.get(c.ty_of(recv)), Ty::Ptr { .. });
    let Some((keys, first, true)) = assign::selection(c, cfg, &st.deps, op.place, false, ptr) else { return false; };
    let [root] = keys[first..] else { return false; };
    let target = compose_field(root, i as u64);
    if root_kind(target) != SC_ROOT_LOCAL || target & (1 << 52) != 0 { return false; }
    let dst = place_key(cfg, op.dst);
    let backing: Vec<_> = st.source_deps(target).filter(|d| d.kind == 3).copied().collect();
    st.mark_addressed(target);
    let _ = add_dep(st, Dep { place: dst, target, origin: op.span, kind: 1, address: true, ..Dep::default() });
    for d in backing { let _ = add_dep(st, Dep { place: dst, ..d }); }
    true
}
