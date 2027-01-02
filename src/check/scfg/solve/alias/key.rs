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

// A field read copies the containing record first. Follow that value only
// across consecutive field selections in the same block.
pub(in super::super) fn reported_view(
    c: &Checked, cfg: &Scfg, st: &State, facts: &Facts, out: &[Diag],
) -> Option<u32> {
    if !cfg.cutover || st.saturated || st.closed.is_empty() || out.is_empty() { return None; }
    let index = st.current_op.checked_sub(1)? as usize;
    let mut ops = cfg.ops.get(index..)?.iter();
    let current = ops.next()?;
    // A length or pointer reads the selected descriptor. It has no independent
    // backing on the record, but its source still needs the normal read checks.
    let member = matches!(c.expr_res.get(&ExprId(current.origin_expr)),
        Some(ExprRes::SliceLen | ExprRes::SlicePtr));
    let mut op = if member {
        let prev = cfg.ops.get(index.checked_sub(1)?)?;
        if current.flags != 0 || current.subkind != 1 || prev.block != current.block || prev.dst != current.src {
            return None;
        }
        let Expr::Field { base, .. } = *c.program.arena.get_expr(ExprId(current.origin_expr)).0 else { return None };
        if base.0 != prev.origin_expr || !is_slice_or_str_expr(c, prev.origin_expr) { return None; }
        prev
    } else { current };
    while op.kind == SC_COPY && op.flags == 0 && op.subkind <= 1 {
        if cfg.places.get(op.place as usize)?.root_kind != SC_ROOT_LOCAL { return None; }
        if is_slice_or_str_expr(c, op.origin_expr) {
            let key = place_key(cfg, op.place);
            let root = root_only(key);
            let read = if member {
                let slot = place_key(cfg, current.place);
                if !overlap(key, slot) || field_tag(slot) <= field_tag(key) || slot & (1 << 52) != 0 { return None; }
                current.src
            } else { op.place };
            return (op.src != op.place && op.src != SC_NO && !st.is_addressed(root)
                && inline_view(c, cfg, facts, op) && reported_field(st, key, out)
                && write::local_copy(cfg, root)).then_some(read);
        }
        if op.subkind != 0 || cfg.places.get(op.dst as usize)?.root_kind != SC_ROOT_TEMP
            || !matches!(c.types.get(expr_ty(c, op.origin_expr)?), Ty::Struct(_)) { return None; }
        let next = ops.next()?;
        if next.block != op.block || next.src != op.dst { return None; }
        let (Expr::Field { base, .. }, _) = c.program.arena.exprs.get(next.origin_expr as usize)? else { return None };
        if base.0 != op.origin_expr { return None; }
        op = next;
    }
    None
}

fn inline_view(c: &Checked, cfg: &Scfg, facts: &Facts, op: &ScfgOp) -> bool {
    let p = &cfg.places[op.place as usize];
    if p.projection_len == 0 { return false; }
    let start = p.projection_start as usize;
    let Some(path) = cfg.projections.get(start..start + p.projection_len as usize) else { return false };
    let mut id = ExprId(op.origin_expr);
    for pr in path.iter().rev() {
        let Some(ExprRes::FieldAccess(owner, index)) = c.expr_res.get(&id) else { return false };
        if pr.kind != SC_PROJ_FIELD || pr.value != *index as u32 { return false; }
        let Expr::Field { base, .. } = *c.program.arena.get_expr(id).0 else { return false };
        let ty = c.ty_of(base);
        if !matches!(c.types.get(ty), Ty::Struct(s) if s == owner) || facts.moves(ty) { return false; }
        id = base;
    }
    matches!(c.program.arena.get_expr(id).0, Expr::Ident(_))
        && matches!(c.expr_res.get(&id), Some(ExprRes::Local(_)))
        && expr_key(c, cfg, id, 0) == root_key(cfg, op.place)
}

// A complete projection identifies each enclosing loan with one of the
// fields, including the temporary whose cleanup has already been reported.
fn reported_field(st: &State, key: u64, out: &[Diag]) -> bool {
    let root = root_only(key);
    let mut exact = false;
    let mut reported = false;
    for &d in &st.deps {
        if root_only(d.place) != root { continue; }
        if (d.place | d.target) & (1 << 52) != 0 { return false; }
        let temporary = d.place != root && root_kind(d.target) == SC_ROOT_TEMP && d.lifetime() && !d.conditional
            && read_event(&st.closed, d.target).is_some_and(|closed| {
                diagnostic_sites::retained_reported(out, d.target, closed)
            });
        if d.place == key {
            if !temporary && (d.conditional || !d.physical() || root_kind(d.target) != SC_ROOT_LOCAL
                || !st.deps.contains(&Dep { place: root, ..d })) { return false; }
            exact = true;
            reported |= temporary;
            continue;
        }
        if !overlap(d.place, key) {
            reported |= temporary;
            continue;
        }
        if field_tag(d.place) >= field_tag(key) || !st.deps.iter().any(|f| {
            f.target == d.target && field_tag(f.place) > field_tag(d.place) && overlap(f.place, d.place)
                && (f.place == key || !overlap(f.place, key)) && *f == Dep { place: f.place, ..d }
        }) { return false; }
    }
    exact && reported
}
