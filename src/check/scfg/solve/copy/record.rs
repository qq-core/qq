//! Completed string table reads in record initializers.
use super::*;

// A single string initializer can finish the table read before binding a local record.
// Keep the table loan for sibling operands, conversions, projected stores and call arguments.
pub(super) fn completed(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, src: u64) -> bool {
    if st.saturated || op.flags != 0 || op.kind != SC_COPY || op.dst >= cfg.places.len() as u32
        || cfg.places[op.dst as usize].projection_len != 0 { return false; }
    let arena = &c.program.arena;
    let Some((Expr::Index { base, checked: false, .. }, _)) = arena.exprs.get(op.origin_expr as usize)
        else { return false };
    if c.ty_of(ExprId(op.origin_expr)) != c.types.str_ { return false; }
    let Some([field, record, bind, ..]) = cfg.ops.get(st.current_op as usize..) else { return false };
    if field.kind != SC_COPY || field.subkind != 0 || field.place != SC_NO || field.flags != 0
        || field.block != op.block || field.src != op.dst || field.origin_expr != op.origin_expr
        || record.kind != SC_ASSIGN || record.src != SC_NO || record.block != op.block
        || root_key(cfg, field.dst) != place_key(cfg, record.dst) { return false; }
    let Some(p) = cfg.places.get(field.dst as usize) else { return false };
    if p.root_kind != SC_ROOT_TEMP || p.projection_len != 1 { return false; }
    let Some(pr) = cfg.projections.get(p.projection_start as usize) else { return false };
    if pr.kind != SC_PROJ_FIELD || pr.origin_expr != record.origin_expr { return false; }
    let Some((Expr::StructLit { fields, .. }, _)) = arena.exprs.get(pr.origin_expr as usize) else { return false };
    let [init] = fields.as_slice() else { return false };
    let Ty::Struct(sid) = c.types.get(c.ty_of(ExprId(pr.origin_expr))) else { return false };
    let info = &c.types.structs[sid.0 as usize];
    if init.value.0 != op.origin_expr || info.fields.get(pr.value as usize).is_none_or(|f| f.ty != c.types.str_) {
        return false;
    }
    let local = bind.kind == SC_ASSIGN && bind.subkind == 1
        || bind.kind == SC_COPY && bind.subkind == 0 && bind.place == SC_NO;
    if !local || bind.block != op.block || bind.flags != 0 || bind.src != record.dst
        || bind.origin_expr != record.origin_expr { return false; }
    let Some(dest) = cfg.places.get(bind.dst as usize) else { return false };
    dest.root_kind == SC_ROOT_LOCAL && dest.projection_len == 0
        && matches!(c.vec_buf_elem(c.ty_of(*base)), Some((_, true, t)) if t == c.types.str_)
        && table_anchor(c, cfg, st, src, *base)
        && incoming_parameter(c, cfg, st, *base, alias::expr_key(c, cfg, *base, 0))
}
