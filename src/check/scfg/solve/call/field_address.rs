//! Resolve a field address relative to the evaluated caller operand.
use super::*;
use super::super::super::summary::{FnSummary, field_writes::project_write};
use crate::ast::{AssignOp, Stmt};

fn literal(c: &Checked, id: ExprId) -> Option<u32> {
    let Expr::Int(n) = *c.program.arena.get_expr(id).0 else { return None; };
    u32::try_from(n).ok()
}

fn unique_source(st: &State, key: u64) -> Option<Dep> {
    let mut deps = st.source_deps(key);
    let d = *deps.next()?;
    (deps.next().is_none() && d.physical() && d.storage.is_none() && !d.conditional && d.generation == 0
        && matches!(root_kind(d.target), SC_ROOT_LOCAL | SC_ROOT_PARAM)).then_some(d)
}

fn argument(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp,
    wanted: u32, slice: bool, indirect: bool) -> Option<(u64, Option<u32>)> {
    let (src, arg) = slot(c, cfg, op, wanted);
    cfg.places.get(src as usize)?;
    let arg = arg?;
    if !slice && !parameter::precise(c, cfg, st, src, arg) { return None; }
    let d = unique_source(st, place_key(cfg, src))?;
    // A slice lends its table. The returned pointer borrows one slot in it.
    if !(d.closes_target() || slice && d.kind == TABLE) { return None; }
    if indirect {
        if !d.address || !d.closes_target() { return None; }
        let source = unique_source(st, d.target)?;
        if source.kind != TABLE { return None; }
        // The descriptor can hold a subslice with an unknown starting index.
        return Some((source.target, None));
    }
    let offset = if slice {
        match *c.program.arena.get_expr(arg).0 {
            Expr::Slice { base, start, .. } if matches!(c.types.get(c.ty_of(base)), Ty::Array { .. })
                && expr_key(c, cfg, base, 0) == d.target => start.map_or(Some(0), |id| literal(c, id)),
            _ => None,
        }
    } else { Some(0) };
    Some((d.target, offset))
}

pub(super) fn returned(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp,
                       sum: &Summary, cs: &FnSummary, callee: Option<u32>) -> bool {
    if st.saturated || st.trust != 0 || cs.ret_b == 0 || cs.ret_a != 0 || cs.ret_all { return false; }
    let Some(fid) = callee else { return false; };
    let f = &c.fns[fid as usize];
    let Ty::Ptr { inner, .. } = c.types.get(f.ret) else { return false; };
    if f.fallible || !f.errs.is_empty() || f.has_trust || f.has_arena_trust { return false; }
    let Some((body_fid, _, req, ens, body)) = c.fn_bodies.get(fid as usize) else { return false; };
    let Some((stmt, prefix)) = body.split_last() else { return false; };
    // A scalar binding or discard cannot rebind the pointer used by the return.
    for &sid in prefix {
        let rhs = match c.program.arena.get_stmt(sid).0 {
            Stmt::DeclVar { value: Some(v), .. } => *v,
            Stmt::Assign { target, value, op: AssignOp::Set }
                if matches!(c.program.arena.get_expr(*target).0, Expr::Ident(n)
                    if n == "_" || c.stmt_var_ty.contains_key(&sid)) => *value,
            _ => return false,
        };
        if !is_scalar_ty(c, c.ty_of(rhs)) || !parameter::inert(c, rhs) { return false; }
    }
    if *body_fid != f.id || !req.is_empty() || !ens.is_empty() { return false; }
    let (Stmt::Expr(value) | Stmt::Return(Some(value))) = *c.program.arena.get_stmt(*stmt).0 else { return false; };
    let Expr::AddrOf(field) = *c.program.arena.get_expr(value).0 else { return false; };
    let ty = c.ty_of(field);
    if expr_ty(c, op.origin_expr) != Some(f.ret) || *inner != ty || c.ty_of(value) != f.ret { return false; }
    let (base, index) = if let Expr::Index { base, idx, .. } = *c.program.arena.get_expr(field).0 {
        if !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. } | Ty::Slice { .. }) { return false; }
        (base, Some(idx))
    } else { (field, None) };
    let slice = index.is_some() && matches!(c.types.get(c.ty_of(base)), Ty::Slice { .. });
    let param = match *c.program.arena.get_expr(base).0 {
        Expr::Deref(inner) if slice => inner,
        _ => base,
    };
    let (name, path) = if slice {
        let Some(ExprRes::Local(name)) = c.expr_res.get(&param) else { return false; };
        (name.as_str(), 0)
    } else {
        let Some(path) = parameter::returned_field_path(c, base) else { return false; };
        path
    };
    let (root, offset) = if name == "self" {
        let Some(recv) = receiver(c, op) else { return false; };
        if slice || f.recv.is_none() || cs.ret_b != 1 { return false; }
        let ptr = matches!(c.types.get(c.ty_of(recv)), Ty::Ptr { .. });
        let Some((keys, first, true)) =
            assign::selection(c, cfg, &st.deps, op.place, false, ptr) else { return false; };
        let [root] = keys[first..] else { return false; };
        if root_kind(root) != SC_ROOT_LOCAL { return false; }
        (root, Some(0))
    } else {
        let Some(i) = f.param_index(name) else { return false; };
        let slot = i + 1;
        if cs.ret_b != slot_bit(slot) || slot >= 63 && (cs.wide == 0 || !sum.slot_facts(*cs, slot).ret_b)
            || f.default_of(i).is_some()
            || !slice && !matches!(c.types.get(f.params[i].1), Ty::Ptr { .. }) { return false; }
        if slice && f.params[i].1 != c.ty_of(param) { return false; }
        let Some(root) = argument(c, cfg, st, op, slot as u32, slice, base != param) else { return false; };
        root
    };
    let storage = index.map(|id| storage::StorageRef::element(offset.and_then(|n| n.checked_add(literal(c, id)?))));
    let target = project_write(root, path);
    if saturated_path(target) || target & (1 << 52) != 0 { return false; }
    let dst = place_key(cfg, op.dst);
    let backing: Vec<_> = st.source_deps(target).filter(|d| d.kind == 3).copied().collect();
    st.mark_addressed(target);
    let _ = add_dep(st, Dep {
        place: dst, target, origin: op.span, kind: 1, address: storage.is_none(), storage, ..Dep::default()
    });
    for d in backing { let _ = add_dep(st, Dep { place: dst, ..d }); }
    true
}

// Preserve the index of a receiver when a view borrows that element.
// A computed index or a rebound base cannot distinguish sibling loans.
pub(super) fn indexed_view(c: &Checked, cfg: &Scfg, st: &mut State, recv: ExprId, dst: u64) {
    let Expr::Index { base, idx, .. } = *c.program.arena.get_expr(recv).0 else { return; };
    let Some(index) = literal(c, idx) else { return; };
    if !matches!(c.types.get(c.ty_of(base)), Ty::Array { .. } | Ty::Slice { .. }) { return; }
    let key = expr_key(c, cfg, base, 0);
    if saturated_path(key) || !storage::stable_parameter(cfg, root_only(key)) { return; }
    for d in &mut st.deps {
        if d.place == dst && d.target == key && d.closes_target() && d.storage.is_none() {
            d.storage = Some(storage::StorageRef::element(Some(index)));
        }
    }
}
