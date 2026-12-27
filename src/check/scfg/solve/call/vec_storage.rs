use super::*;
use super::super::super::super::safety_util::std_short_name;

pub(super) fn local_vector_storage(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp,
        expression: Option<ExprId>) -> bool {
    // Direct methods on a local Vec retain values in its owned element storage.
    let Some(id) = expression else { return false };
    if root_kind(root_key(cfg, op.place)) != SC_ROOT_LOCAL
        || !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_)) { return false; }
    let Some((sid, false, _)) = c.vec_buf_elem(c.ty_of(id)) else { return false; };
    let record = &c.types.structs[sid.0 as usize];
    if std_short_name(&c.program.modules, record.module) != Some("vec") { return false; }
    let backing = compose_field(root_key(cfg, op.place), 0);
    if st.deps.iter().any(|d| field_tag(d.place) != 0 && overlap(d.place, backing)) { return false; }
    super::direct_call_id(c, op.origin_expr).is_some_and(|fid| {
        let function = &c.fns[fid as usize];
        function.recv == Some(sid) && function.module == record.module
    })
}
