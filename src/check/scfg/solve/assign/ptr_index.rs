use super::*;

fn prefix_place_key(root: u64, ps: &[ScfgProjection]) -> u64 {
    ps.iter().fold(root, |acc, pr| match pr.kind {
        SC_PROJ_FIELD => compose_field(acc, u64::from(pr.value)),
        SC_PROJ_DEREF => acc | (1 << 52),
        _ => acc,
    })
}

#[derive(Clone, Copy)]
pub(super) struct Prefix {
    pub(super) key: u64,
    pub(super) exact: bool,
    pub(super) direct: bool,
}

fn push(out: &mut Vec<Prefix>, prefix: Prefix) {
    if let Some(existing) = out.iter_mut().find(|item| item.key == prefix.key) {
        existing.exact &= prefix.exact;
        existing.direct |= prefix.direct;
    } else {
        out.push(prefix);
    }
}

pub(super) fn direct_alias(prefix: Prefix) -> Option<Dep> {
    prefix.direct.then(|| Dep {
        place: prefix.key,
        target: prefix.key | if prefix.exact { 0 } else { 1 << 52 },
        conditional: !prefix.exact,
        address: true,
        ..Dep::default()
    })
}

fn pointer_ty(c: &Checked, expr: ExprId) -> bool {
    matches!(c.types.get(c.ty_of(expr)), Ty::Ptr { .. })
}

fn field(c: &Checked, expr: ExprId) -> Option<u64> {
    match c.expr_res.get(&expr) {
        Some(ExprRes::FieldAccess(_, index)) => Some(*index as u64),
        _ => None,
    }
}

fn address_target(c: &Checked, expr: ExprId, depth: u8) -> Option<ExprId> {
    if depth >= 16 { return None; }
    match c.program.arena.get_expr(expr).0 {
        Expr::AddrOf(inner) => Some(*inner),
        Expr::Try(inner) | Expr::Cast { inner, .. } => address_target(c, *inner, depth + 1),
        _ => None,
    }
}

fn uncertain_address(c: &Checked, expr: ExprId, depth: u8) -> bool {
    if depth >= 16 { return true; }
    match c.program.arena.get_expr(expr).0 {
        Expr::Index { base, idx, .. } if pointer_ty(c, *base) =>
            !matches!(c.program.arena.get_expr(*idx).0, Expr::Int(0))
                || uncertain_address(c, *base, depth + 1),
        Expr::Index { .. } => true,
        Expr::Field { base, .. } | Expr::Deref(base) | Expr::Try(base) | Expr::AddrOf(base) =>
            uncertain_address(c, *base, depth + 1),
        Expr::Cast { inner, .. } => uncertain_address(c, *inner, depth + 1),
        _ => false,
    }
}

fn dereference(c: &Checked, cfg: &Scfg, deps: &[Dep], base: ExprId, depth: u8) -> Vec<Prefix> {
    if let Some(inner) = address_target(c, base, 0) {
        return resolve(c, cfg, deps, inner, depth + 1);
    }
    let mut places = Vec::new();
    for source in resolve(c, cfg, deps, base, depth + 1) {
        for dep in deps.iter().filter(|dep| dep.place == source.key && dep.physical()) {
            push(&mut places, Prefix {
                key: dep.target,
                exact: source.exact && dep.address && !dep.conditional && dep.generation == 0,
                direct: false,
            });
        }
    }
    places
}

fn resolve(c: &Checked, cfg: &Scfg, deps: &[Dep], expr: ExprId, depth: u8) -> Vec<Prefix> {
    if depth >= 16 { return Vec::new(); }
    let mut places = Vec::new();
    match c.program.arena.get_expr(expr).0 {
        Expr::AddrOf(inner) | Expr::Try(inner) => return resolve(c, cfg, deps, *inner, depth + 1),
        Expr::Cast { inner, .. } => return resolve(c, cfg, deps, *inner, depth + 1),
        Expr::Deref(base) => return dereference(c, cfg, deps, *base, depth + 1),
        Expr::Index { base, idx, .. } if pointer_ty(c, *base) => {
            places = dereference(c, cfg, deps, *base, depth + 1);
            if !matches!(c.program.arena.get_expr(*idx).0, Expr::Int(0)) {
                for place in &mut places { place.exact = false; }
            }
        }
        Expr::Index { base, .. } if matches!(c.types.get(c.ty_of(*base)), Ty::Slice { .. }) => {
            return Vec::new();
        }
        Expr::Field { base, .. } => {
            let Some(index) = field(c, expr) else { return Vec::new() };
            places = if pointer_ty(c, *base) {
                dereference(c, cfg, deps, *base, depth + 1)
            } else {
                resolve(c, cfg, deps, *base, depth + 1)
            };
            for place in &mut places { place.key = compose_field(place.key, index); }
        }
        _ => {
            let key = alias::expr_key(c, cfg, expr, 0);
            if key != u64::MAX { places.push(Prefix { key, exact: true, direct: false }); }
        }
    }
    places
}

pub(super) fn prefixes(
    c: &Checked,
    cfg: &Scfg,
    deps: &[Dep],
    eid: crate::ast::ExprId,
    dst_root: u64,
    before: &[ScfgProjection],
) -> Option<Vec<Prefix>> {
    let base = match &c.program.arena.exprs.get(eid.0 as usize)?.0 {
        Expr::Field { base, .. } | Expr::Deref(base) | Expr::Index { base, .. }
            if pointer_ty(c, *base) => *base,
        Expr::Ident(_) if matches!(c.expr_res.get(&eid), Some(ExprRes::WithField(..))) => {
            return Some(vec![Prefix { key: dst_root, exact: true, direct: false }]);
        }
        _ => return None,
    };
    let mut places = resolve(c, cfg, deps, base, 0);
    if let Some(inner) = address_target(c, base, 0) {
        if places.is_empty() { return None; }
        let uncertain = uncertain_address(c, inner, 0);
        for place in &mut places {
            place.direct = true;
            place.exact &= !uncertain;
        }
    }
    if places.is_empty() {
        let key = alias::expr_key(c, cfg, base, 0);
        let key = if key != u64::MAX {
            key
        } else if root_kind(dst_root) == SC_ROOT_TEMP {
            prefix_place_key(dst_root, before)
        } else {
            u64::MAX
        };
        if key != u64::MAX { places.push(Prefix { key, exact: true, direct: false }); }
    }
    (!places.is_empty()).then_some(places)
}

pub(super) fn precise_index(c: &Checked, projection: ScfgProjection) -> bool {
    let Some((Expr::Index { base, idx, .. }, _)) = c.program.arena.exprs.get(projection.origin_expr as usize) else {
        return false;
    };
    pointer_ty(c, *base) && matches!(c.program.arena.get_expr(*idx).0, Expr::Int(0))
}

// A bare receiver field load can anchor a pointer value to its slot. A scalar
// write through that value leaves the slot and the allocation intact.
pub(super) fn scalar_backing(c: &Checked, cfg: &Scfg, d: Dep) -> bool {
    if !d.address { return true; }
    let receiver = u64::from(SC_ROOT_PARAM) << 56;
    if d.kind != 1 || d.generation != 0 || d.storage.is_some() || d.target == receiver
        || root_only(d.target) != receiver || d.target & (1 << 52) != 0 { return false; }
    cfg.ops.iter().any(|op| {
        if op.kind != SC_COPY || op.span != d.origin || op.src != op.place
            || place_key(cfg, op.src) != d.target { return false; }
        let expr = ExprId(op.origin_expr);
        matches!(c.expr_res.get(&expr), Some(ExprRes::SelfField(_, field))
            if compose_field(receiver, *field as u64) == d.target)
            && matches!(c.types.get(c.ty_of(expr)), Ty::Ptr { inner, .. } if is_scalar_ty(c, *inner))
    })
}

// An integer offset changes a scalar pointer's position and preserves its backing.
pub(super) fn parameter_offset(c: &Checked, id: u32) -> bool {
    let Some((Expr::Binary { op: crate::ast::BinOp::Add | crate::ast::BinOp::Sub, lhs, rhs }, _)) =
        c.program.arena.exprs.get(id as usize) else { return false; };
    let ty = c.ty_of(ExprId(id));
    c.ty_of(*lhs) == ty && matches!(c.types.get(ty), Ty::Ptr { .. })
        && matches!(c.types.get(c.ty_of(*rhs)), Ty::Int { .. })
}

pub(super) fn copied_parameter(
    c: &Checked, cfg: &Scfg, addressed: &[u64], key: u64, parameter: u64, depth: u8, known: &mut Vec<(u64, bool)>,
) -> bool {
    if addressed.contains(&key) { return false; }
    if key == parameter { return true; }
    if key == u64::MAX || key != root_only(key) || depth == 0 { return false; }
    if let Some((_, result)) = known.iter().find(|(k, _)| *k == key) { return *result; }
    let slot = known.len();
    known.push((key, false));
    let mut defs = cfg.ops.iter().filter(|op| matches!(op.kind, SC_ASSIGN | SC_COPY | SC_MOVE | SC_BORROW | SC_CALL)
        && place_key(cfg, op.dst) == key
        && cfg.places.get(op.dst as usize).is_some_and(|p| p.projection_len == 0));
    let Some(def) = defs.next() else { return false };
    if defs.next().is_some() { return false; }
    let expression = c.program.arena.exprs.get(def.origin_expr as usize).map(|(e, _)| e);
    let result = match (def.kind, def.subkind, expression) {
        (SC_CALL, 3 | 4, _) | (SC_COPY | SC_BORROW, _, Some(Expr::Ident(_)))
        | (SC_ASSIGN, 1, Some(Expr::Ident(_))) =>
            copied_parameter(c, cfg, addressed, place_key(cfg, def.src), parameter, depth - 1, known),
        (SC_ASSIGN, _, _) if parameter_offset(c, def.origin_expr) =>
            copied_parameter(c, cfg, addressed, place_key(cfg, def.src), parameter, depth - 1, known),
        (SC_ASSIGN, _, Some(Expr::ArrayLit(items))) if items.len() == 1 => {
            let id = items[0];
            matches!(c.program.arena.get_expr(id).0, Expr::Ident(_))
                && alias::expr_key(c, cfg, id, 0) == parameter
        }
        _ => false,
    };
    known[slot].1 = result;
    result
}
