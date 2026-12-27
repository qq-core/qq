//! Resolve the place selected by an expression and its field path.
use super::*;

fn place_for_expr(cfg: &Scfg, eid: ExprId) -> u32 {
    if let Some(&place) = cfg.expr_places.get(&eid.0) { return place; }
    cfg.ops.iter().find_map(|op| {
        if op.origin_expr != eid.0 { return None; }
        let pid = match op.kind {
            SC_BORROW => op.place,
            SC_COPY | SC_MOVE | SC_ASSIGN => if op.place != SC_NO { op.place } else { op.src },
            _ => SC_NO,
        };
        (pid != SC_NO).then_some(pid)
    }).unwrap_or(SC_NO)
}

fn local_key(c: &Checked, cfg: &Scfg, eid: ExprId, name: &str) -> u64 {
    let root = root_key(cfg, place_for_expr(cfg, eid));
    if root != u64::MAX { return root; }
    if name == "self" { return (SC_ROOT_PARAM as u64) << 56; }
    if let Some(sig) = cfg.function(c)
        && let Some(i) = sig.params.iter().position(|p| p.0 == name) {
        return (SC_ROOT_PARAM as u64) << 56 | (i as u64 + 1);
    }
    u64::MAX
}

fn field_index(c: &Checked, cfg: &Scfg, eid: ExprId) -> Option<u64> {
    if let Some(ExprRes::FieldAccess(_, index)) = c.expr_res.get(&eid) { return Some(*index as u64); }
    let pid = place_for_expr(cfg, eid);
    let p = cfg.places.get(pid as usize)?;
    let start = p.projection_start as usize;
    let end = start.checked_add(p.projection_len as usize)?.min(cfg.projections.len());
    cfg.projections[start..end].iter().rev().find_map(|pr| {
        (pr.origin_expr == eid.0 && pr.kind == SC_PROJ_FIELD).then_some(pr.value as u64)
    })
}

// A storage pointer projects its backing. An ordinary field keeps its own index.
pub(in super::super) fn storage_pointer(c: &Checked, eid: ExprId, base: ExprId, name: &str) -> bool {
    name == "ptr" && match c.expr_res.get(&eid) {
        Some(ExprRes::SlicePtr) => true,
        Some(ExprRes::FieldAccess(_, 0)) => c.vec_buf_elem(c.ty_of(base)).is_some(),
        _ => false,
    }
}

/// Build a canonical key from the resolved root and field path.
pub(in super::super) fn expr_key(c: &Checked, cfg: &Scfg, eid: ExprId, _depth: u8) -> u64 {
    let mut cur = eid;
    let mut fields = [0; 16];
    let mut n = 0;
    for _ in 0..fields.len() {
        let expr = c.program.arena.get_expr(cur).0;
        match expr {
            Expr::AddrOf(inner) | Expr::Deref(inner) | Expr::Try(inner) => cur = *inner,
            Expr::Cast { inner, .. } => cur = *inner,
            Expr::Slice { base, .. } | Expr::Index { base, .. } => { n = 0; cur = *base; }
            Expr::Field { base, name } => {
                if storage_pointer(c, cur, *base, name) { n = 0; cur = *base; continue; }
                let Some(index) = field_index(c, cfg, cur) else { return u64::MAX };
                fields[n] = index; n += 1; cur = *base;
            }
            Expr::Ident(_) => {
                let root = match c.expr_res.get(&cur) {
                    Some(ExprRes::Global(g)) => (SC_ROOT_GLOBAL as u64) << 56 | g.0 as u64,
                    Some(ExprRes::Local(name)) => local_key(c, cfg, cur, name),
                    Some(ExprRes::SelfField(_, index)) => {
                        fields[n] = *index as u64;
                        n += 1;
                        (SC_ROOT_PARAM as u64) << 56
                    }
                    Some(ExprRes::WithField(name, _, index)) => {
                        fields[n] = *index as u64;
                        n += 1;
                        local_key(c, cfg, cur, name)
                    }
                    _ => return u64::MAX,
                };
                return fields[..n].iter().rev().fold(root, |key, &index| compose_field(key, index));
            }
            _ => return u64::MAX,
        }
    }
    u64::MAX
}
