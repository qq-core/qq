use super::*;
use super::super::super::super::safety_util::std_short_name;

pub(super) fn vector_method(c: &Checked, callee: Option<u32>, id: ExprId) -> Option<(&str, bool, crate::types::TyId)> {
    let f = c.fns.get(callee? as usize)?;
    let (sid, pointer, elem) = c.vec_buf_elem(c.ty_of(id))?;
    let record = &c.types.structs[sid.0 as usize];
    (f.recv == Some(sid) && f.module == record.module && record.generic_origin.is_some()).then_some((&f.name, pointer, elem))
}

pub(super) fn local_vector_storage(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp,
        expression: Option<ExprId>) -> bool {
    // Direct methods on a local Vec retain values in its owned element storage.
    let Some(id) = expression else { return false };
    if root_kind(root_key(cfg, op.place)) != SC_ROOT_LOCAL
        || !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_)) { return false; }
    let Some((_, false, _)) = vector_method(c, direct_call_id(c, op.origin_expr), id) else { return false };
    let backing = compose_field(root_key(cfg, op.place), 0);
    !st.deps.iter().any(|d| field_tag(d.place) != 0 && overlap(d.place, backing))
}

// An owned string table can borrow the caller's text without sharing its buckets.
// Prove a fresh binding and check all uses, including aliases created after the store.
pub(super) fn local_key_storage(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp,
        edge: super::super::super::summary::StoreEdge, receiver: Option<ExprId>, stored: &[Dep]) -> bool {
    let Some(id) = receiver else { return false };
    let key = root_key(cfg, op.place);
    if edge.dst_slot != 0 || edge.src_slot != 1 || edge.src_path != 0 || edge.borrow_src || edge.arena_src
        || st.saturated || root_kind(key) != SC_ROOT_LOCAL || st.is_addressed(key)
        || cfg.places[op.place as usize].projection_len != 0
        || !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) || alias::expr_key(c, cfg, id, 0) != key
        || direct_call_id(c, op.origin_expr) != Some(edge.fid) { return false; }
    let ty = c.ty_of(id);
    let Ty::Struct(sid) = *c.types.get(ty) else { return false };
    let record = &c.types.structs[sid.0 as usize];
    if record.name != "StrMap" || std_short_name(&c.program.modules, record.module) != Some("map") { return false; }
    let method = &c.fns[edge.fid as usize];
    if method.params.first().is_none_or(|p| p.1 != c.types.str_) { return false; }
    if stored.is_empty() || stored.iter().any(|d| d.generation != 0 || d.storage.is_some() || d.kind > 1
        || d.epoch || d.carried || d.target == key || d.target != root_only(d.target)
        || !matches!(root_kind(d.target), SC_ROOT_LOCAL | SC_ROOT_PARAM)) { return false; }
    let mut bound = false;
    for (i, r) in cfg.ops.iter().enumerate() {
        if root_key(cfg, r.dst) == key {
            let Some(init) = cfg.ops.get(i.wrapping_sub(1)) else { return false };
            if bound || r.kind != SC_MOVE || r.flags != 0 || r.subkind != 0 || r.target != 0 || r.dst != r.place
                || cfg.places[r.dst as usize].projection_len != 0 || root_kind(root_key(cfg, r.src)) != SC_ROOT_TEMP
                || init.kind != SC_CALL || init.block != r.block || init.dst != r.src || init.origin_expr != r.origin_expr {
                return false;
            }
            let Some(fid) = direct_call_id(c, init.origin_expr) else { return false };
            let f = &c.fns[fid as usize];
            if f.module != record.module || f.recv.is_some() || f.recv_enum.is_some() || f.ret != ty || f.fallible
                || !f.params.iter().all(|p| is_scalar_ty(c, p.1)) { return false; }
            bound = true;
            continue;
        }
        if root_key(cfg, r.src) != key && root_key(cfg, r.place) != key { continue; }
        if !bound { return false; }
        if r.kind == SC_DROP { continue; }
        if matches!(r.kind, SC_CALL | SC_CLOSE) {
            let Some(fid) = direct_call_id(c, r.origin_expr) else { return false };
            let f = &c.fns[fid as usize];
            if f.recv != Some(sid) || f.module != record.module || !crate::check::fstr::independent_result(&c.types, f)
                || f.params.iter().any(|p| p.1 != c.types.str_ && !is_scalar_ty(c, p.1)) {
                return false;
            }
            continue;
        }
        // Receiver evaluation copies the local and then selects a method or scalar field.
        if r.kind != SC_COPY || r.flags != 0 || root_kind(root_key(cfg, r.dst)) != SC_ROOT_TEMP {
            return false;
        }
        let e = ExprId(r.origin_expr);
        if r.subkind == 1 && matches!(c.expr_res.get(&e), Some(ExprRes::FieldAccess(..))) && is_scalar_ty(c, c.ty_of(e)) {
            continue;
        }
        if r.subkind != 0 { return false; }
        if r.src == r.place {
            if !cfg.ops.get(i + 1).is_some_and(|next| next.kind == SC_COPY && next.src == r.dst
                && root_key(cfg, next.place) == key && next.block == r.block) { return false; }
        } else if !matches!(c.expr_res.get(&e), Some(ExprRes::MethodCall { .. })) {
            return false;
        }
    }
    bound
}
