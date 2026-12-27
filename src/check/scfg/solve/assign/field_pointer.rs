//! Exact copies of pointers loaded from incoming fields.
use super::*;

pub(super) fn rebound_field(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, target: u64) -> Vec<u64> {
    let Some(p) = cfg.places.get(op.dst as usize).filter(|p| p.projection_len == 1) else { return Vec::new() };
    let Some(field) = cfg.projections.get(p.projection_start as usize) else { return Vec::new() };
    if field.kind != SC_PROJ_FIELD || !incoming_field(c, cfg, st, field.origin_expr, target) { return Vec::new(); }
    expr_ty(c, field.origin_expr).map_or_else(Vec::new, |ty| copied_field_pointers(c, cfg, st, target, ty))
}

fn direct_field_base(c: &Checked, cfg: &Scfg, expr: u32, key: u64) -> Option<ExprId> {
    let id = ExprId(expr);
    let (Expr::Field { base, .. }, _) = c.program.arena.exprs.get(expr as usize)? else { return None };
    (matches!(c.expr_res.get(&id), Some(ExprRes::FieldAccess(..))) && alias::expr_key(c, cfg, id, 0) == key
        && matches!(c.program.arena.get_expr(*base).0, Expr::Ident(_))
        && alias::expr_key(c, cfg, *base, 0) == root_only(key)).then_some(*base)
}

fn incoming_field(c: &Checked, cfg: &Scfg, st: &State, expr: u32, key: u64) -> bool {
    root_kind(key) == SC_ROOT_PARAM && (1..=31).contains(&field_tag(key)) && !saturated_path(key)
        && direct_field_base(c, cfg, expr, key).is_some_and(|base| copy::incoming_parameter(c, cfg, st, base, root_only(key)))
}

pub(super) fn indexed_pointers(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, target: u64) -> Vec<u64> {
    if root_only(target) != (SC_ROOT_PARAM as u64) << 56 || target & (1 << 52) != 0 { return Vec::new(); }
    let Some(p) = cfg.places.get(op.dst as usize).filter(|p| p.projection_len == 3) else { return Vec::new() };
    let start = p.projection_start as usize;
    let Some([field, index, tail]) = cfg.projections.get(start..start + 3) else { return Vec::new() };
    if (field.kind, index.kind, tail.kind) != (SC_PROJ_FIELD, SC_PROJ_INDEX, SC_PROJ_FIELD) { return Vec::new(); }
    let Some(ty) = expr_ty(c, field.origin_expr) else { return Vec::new() };
    let mut saved = Vec::new();
    find(c, cfg, st, target, ty, &mut saved, true);
    saved
}

// A load of a pointer has different effects from borrowing its slot or backing.
fn copied_field_pointers(c: &Checked, cfg: &Scfg, st: &State, target: u64, ty: crate::types::TyId) -> Vec<u64> {
    let mut saved = Vec::new();
    find(c, cfg, st, target, ty, &mut saved, false);
    saved
}

// Mutating a Vec can expire a backing loan while its header stays in place.
pub(in crate::check::scfg::solve) fn vector_header_copies(
    c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, expression: ExprId, key: u64, arena: bool,
) -> Vec<u64> {
    if arena { return Vec::new(); }
    let ty = c.ty_of(expression);
    let Some((sid, true, _)) = c.vec_buf_elem(ty) else { return Vec::new() };
    let module = c.types.structs[sid.0 as usize].module;
    if crate::check::safety_util::std_short_name(&c.program.modules, module) != Some("vec")
        || !super::super::super::summary::direct_call_id(c, op.origin_expr)
            .is_some_and(|fid| c.fns[fid as usize].module == module)
        || !incoming_field(c, cfg, st, expression.0, key) { return Vec::new(); }
    copied_field_pointers(c, cfg, st, key, ty)
}

// Indexed writes preserve each proven table-pointer copy and may follow a cast.
fn find(c: &Checked, cfg: &Scfg, st: &State, target: u64, ty: crate::types::TyId,
        saved: &mut Vec<u64>, indexed: bool) {
    if st.saturated || !matches!(c.types.get(ty), Ty::Ptr { .. }) { return; }
    'candidate: for (n, d) in st.deps.iter().enumerate() {
        let key = d.place;
        if root_kind(key) != SC_ROOT_LOCAL || root_only(key) != key || d.target != target || d.kind > 1
            || d.conditional || d.generation != 0 || !d.physical() || d.storage.is_some() || st.is_addressed(key)
            || st.deps.iter().enumerate().any(|(i, other)| i != n && other.place == key) { continue; }
        let mut def = None;
        for (i, o) in cfg.ops.iter().enumerate() {
            if o.kind == SC_SWAP && (root_key(cfg, o.src) == key || root_key(cfg, o.place) == key) {
                continue 'candidate;
            }
            if root_key(cfg, o.dst) != key || cfg.places[o.dst as usize].projection_len != 0 { continue; }
            if def.replace(i).is_some() {
                continue 'candidate;
            }
        }
        let Some(i) = def else { continue };
        let set = cfg.ops[i];
        if set.kind != SC_ASSIGN || set.subkind != 1 || i == 0 { continue; }
        let mut src = set.src;
        let mut load = cfg.ops[i - 1];
        if indexed && load.kind == SC_ASSIGN && load.subkind == 0 && load.dst == src && i >= 2
            && matches!(c.program.arena.exprs.get(load.origin_expr as usize), Some((Expr::Cast { .. }, _)))
            && expr_ty(c, load.origin_expr).is_some_and(|t| matches!(c.types.get(t), Ty::Ptr { .. })) {
            src = load.src;
            load = cfg.ops[i - 2];
        }
        if load.kind != SC_COPY || load.dst != src || load.span != d.origin || place_key(cfg, load.place) != target
            || cfg.places[load.place as usize].projection_len != 1 || expr_ty(c, load.origin_expr) != Some(ty) { continue; }
        if !indexed && (d.address || direct_field_base(c, cfg, load.origin_expr, target).is_none()) { continue; }
        saved.push(key);
    }
}
