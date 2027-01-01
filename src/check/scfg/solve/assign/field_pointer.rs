//! Exact copies of pointers loaded from incoming fields.
use super::*;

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

// A store can change the pointer slot or a table entry without changing a saved pointer.
pub(super) fn store_copies(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, target: u64) -> Vec<u64> {
    let Some(p) = cfg.places.get(op.dst as usize) else { return Vec::new() };
    let start = p.projection_start as usize;
    let path = cfg.projections.get(start..).and_then(|tail| tail.get(..p.projection_len as usize));
    let Some([field, rest @ ..]) = path else { return Vec::new() };
    let mode = match (field.kind, rest) {
        (SC_PROJ_FIELD, []) if incoming_field(c, cfg, st, field.origin_expr, target) => Load::Exact,
        (SC_PROJ_FIELD, [index, tail]) if index.kind == SC_PROJ_INDEX && tail.kind == SC_PROJ_FIELD
            && root_only(target) == (SC_ROOT_PARAM as u64) << 56 && target & (1 << 52) == 0 => Load::Indexed,
        _ => return Vec::new(),
    };
    expr_ty(c, field.origin_expr).map_or_else(Vec::new, |ty| find(c, cfg, st, target, ty, mode))
}

// A load of a pointer has different effects from borrowing its slot or backing.
pub(in crate::check::scfg::solve) fn copied_field_pointers(
    c: &Checked, cfg: &Scfg, st: &State, target: u64, ty: crate::types::TyId, projected: bool,
) -> Vec<u64> {
    find(c, cfg, st, target, ty, if projected { Load::Projected } else { Load::Exact })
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
    copied_field_pointers(c, cfg, st, key, ty, false)
}

enum Load { Exact, Indexed, Sibling, Projected }

// A copied record can contain inline storage. When checking auxiliary
// handles, also follow pointers and visit each recursive payload once.
pub(super) fn contains(c: &Checked, ty: crate::types::TyId, record: crate::types::TyId,
                       fuel: &mut u16, mut seen: Option<&mut Vec<crate::types::TyId>>) -> bool {
    if ty == record || *fuel == 0 { return true; }
    let kind = c.types.get(ty);
    if let Some(path) = &mut seen && matches!(kind, Ty::Struct(_) | Ty::Enum(_)) {
        if path.contains(&ty) { return false; }
        path.push(ty);
    }
    match *kind {
        Ty::Iface(_) | Ty::Error | Ty::Closure { .. } if seen.is_some() => true,
        Ty::Ptr { inner, .. } | Ty::Slice { inner, .. } if seen.is_some() => {
            *fuel -= 1;
            contains(c, inner, record, fuel, seen)
        }
        Ty::Array { inner, .. } | Ty::Opt(inner) => {
            *fuel -= 1;
            contains(c, inner, record, fuel, seen)
        }
        Ty::Struct(sid) => {
            *fuel -= 1;
            c.types.structs[sid.0 as usize].fields.iter().any(|f| contains(c, f.ty, record, fuel, seen.as_deref_mut()))
        }
        Ty::Enum(e) => {
            *fuel -= 1;
            seen.is_none() || c.types.enums[e.0 as usize].variants.iter().flat_map(|v| &v.fields)
                .any(|(_, ty, _)| contains(c, *ty, record, fuel, seen.as_deref_mut()))
        }
        _ => false,
    }
}

// Resolve the pointer used directly as a receiver or as the base of a field.
pub(in crate::check::scfg::solve) fn projected_owner(c: &Checked, cfg: &Scfg, st: &State, id: ExprId,
                                                     prefix: Option<u64>) -> Option<u64> {
    if st.saturated || st.deps.is_empty() { return None; }
    let base = match &c.program.arena.exprs.get(id.0 as usize)?.0 {
        Expr::Field { base, .. } if prefix.is_some() || matches!(c.types.get(c.ty_of(id)), Ty::Struct(_)) => *base,
        Expr::Call { .. } if prefix.is_none() => id,
        _ => return None,
    };
    let ptr = c.ty_of(base);
    if !matches!(c.types.get(ptr), Ty::Ptr { is_const: false, .. }) { return None; }
    let (key, source) = match c.program.arena.get_expr(base).0 {
        Expr::Ident(_) => (alias::expr_key(c, cfg, base, 0), None),
        Expr::Call { .. } => {
            let before = cfg.ops.get(..st.current_op.checked_sub(1)? as usize)?;
            let call = before.iter().rev().find(|op| op.origin_expr == base.0 && op.kind == SC_CALL)?;
            (place_key(cfg, call.dst), Some(place_key(cfg, call.place)))
        }
        _ => return None,
    };
    if prefix.is_some_and(|p| p != key) { return None; }
    let owner = active_owner(st, key)?;
    if source.is_some_and(|p| p != owner) { return None; }
    owner_pointer(c, cfg, owner, ptr).then_some(owner)
}

// Borrowing a field through a pointer does not expose the pointer slot.
fn slot_borrow(cfg: &Scfg, o: ScfgOp, key: u64) -> bool {
    if o.kind != SC_BORROW || root_key(cfg, o.place) != key { return false; }
    let p = cfg.places[o.place as usize];
    o.subkind == 3 || p.projection_len == 0 || cfg.projections[p.projection_start as usize].kind != SC_PROJ_FIELD
}

// A row pointer requires a direct borrow of the indexed field.
fn row_pointer(cfg: &Scfg, o: ScfgOp, d: Dep, field: u64) -> bool {
    if o.kind != SC_BORROW || o.subkind != 0 || o.span != d.origin
        || root_key(cfg, o.place) != root_only(d.target) { return false; }
    let p = cfg.places[o.place as usize];
    let i = p.projection_start as usize;
    p.projection_len == 2 && cfg.projections[i].kind == SC_PROJ_FIELD
        && u64::from(cfg.projections[i].value) == field && cfg.projections[i + 1].kind == SC_PROJ_INDEX
}

// Resolve a scalar write through a record pointer or a borrowed vector row.
fn sibling_record(c: &Checked, cfg: &Scfg, op: ScfgOp, d: Dep) -> Option<crate::types::TyId> {
    if d.address || d.conditional || d.generation != 0 || d.kind > 1 || d.storage.is_some()
        || root_kind(d.target) != SC_ROOT_PARAM || d.target & (1 << 52) != 0 { return None; }
    let tag = field_tag(d.target);
    let slot = (d.target & 0x00ff_ffff) as usize;
    if tag == 0 || parent_tag(tag) != 0 || slot == 0 || root_kind(d.place) != SC_ROOT_LOCAL
        || d.place != root_key(cfg, op.dst) { return None; }
    let p = cfg.function(c)?.params.get(slot - 1)?;
    let (sid, true) = c.types.struct_id_of(p.1)? else { return None };
    let field = last_field(tag);
    let ft = c.types.structs[sid.0 as usize].fields.get(field as usize)?.ty;
    let place = cfg.places.get(op.dst as usize)?;
    let i = place.projection_start as usize;
    let pr = cfg.projections.get(i)?;
    if pr.kind != SC_PROJ_FIELD { return None; }
    let (Expr::Field { base, .. }, _) = c.program.arena.exprs.get(pr.origin_expr as usize)? else { return None };
    if !matches!(c.program.arena.get_expr(*base).0, Expr::Ident(_)) { return None; }
    let ty = c.ty_of(*base);
    let Ty::Ptr { inner, .. } = *c.types.get(ty) else { return None };
    if !matches!(c.types.get(inner), Ty::Struct(_)) { return None; }
    let row = c.vec_buf_elem(ft).is_some_and(|(_, ptr, elem)| !ptr && elem == inner);
    if !row && c.types.unwrap_opts(ft) != ty { return None; }
    let value = expr_ty(c, pr.origin_expr)?;
    match place.projection_len {
        1 if is_scalar_ty(c, value) => {}
        2 if cfg.projections[i + 1].kind == SC_PROJ_INDEX
            && matches!(c.types.get(value), Ty::Array { inner, .. } if is_scalar_ty(c, *inner)) => {}
        _ => return None,
    }
    let owner = root_only(d.target);
    let mut found = !row;
    for &o in &cfg.ops {
        if root_key(cfg, o.dst) == owner && cfg.places[o.dst as usize].projection_len == 0 { return None; }
        if o.kind == SC_SWAP && (root_key(cfg, o.src) == owner || root_key(cfg, o.place) == owner) { return None; }
        if slot_borrow(cfg, o, owner) { return None; }
        if !found && row_pointer(cfg, o, d, field) { found = true; }
    }
    found.then_some(ty)
}

// Only a direct pointer copy survives. Derived field loans still expire.
pub(super) fn scalar_siblings(c: &Checked, cfg: &Scfg, st: &State, op: ScfgOp, d: Dep) -> Option<Vec<u64>> {
    if st.saturated || st.is_addressed(d.place) { return None; }
    let ty = sibling_record(c, cfg, op, d)?;
    let saved = find(c, cfg, st, d.target, ty, Load::Sibling);
    (!saved.is_empty()).then_some(saved)
}

// An exact descendant write leaves the value loaded from the first pointer field intact.
pub(in crate::check::scfg::solve) fn descendant_pointer_copies(
    c: &Checked, cfg: &Scfg, st: &State, pid: u32, key: u64,
) -> Vec<u64> {
    if st.saturated || key & (1 << 52) != 0 { return Vec::new(); }
    let p = cfg.places[pid as usize];
    let start = p.projection_start as usize;
    let Some(path) = cfg.projections.get(start..start + p.projection_len as usize) else { return Vec::new(); };
    if path.len() < 2 || path.iter().any(|p| p.kind != SC_PROJ_FIELD) { return Vec::new(); }
    let field = path[0];
    let target = compose_field(root_only(key), u64::from(field.value));
    if !st.deps.iter().any(|d| d.target == target && root_kind(d.place) == SC_ROOT_LOCAL)
        || !incoming_field(c, cfg, st, field.origin_expr, target) { return Vec::new(); }
    expr_ty(c, field.origin_expr).map_or_else(Vec::new, |ty| copied_field_pointers(c, cfg, st, target, ty, false))
}

// Indexed writes preserve each proven table-pointer copy and may follow a cast.
fn find(c: &Checked, cfg: &Scfg, st: &State, target: u64, ty: crate::types::TyId, mode: Load) -> Vec<u64> {
    if st.saturated || !matches!(c.types.get(ty), Ty::Ptr { .. }) { return Vec::new(); }
    let mut saved = Vec::new();
    let indexed = matches!(mode, Load::Indexed);
    'candidate: for (n, d) in st.deps.iter().enumerate() {
        let key = d.place;
        if matches!(mode, Load::Sibling) {
            if root_only(d.target) != root_only(target) || field_tag(d.target) == field_tag(target)
                || field_tag(d.target) == 0 || parent_tag(field_tag(d.target)) != 0
                || d.target & (1 << 52) != 0 { continue; }
        } else if d.target != target { continue; }
        let addressed = st.is_addressed(key);
        if root_kind(key) != SC_ROOT_LOCAL || root_only(key) != key || d.kind > 1
            || d.conditional || d.generation != 0 || !d.physical() || d.storage.is_some()
            || (addressed && !matches!(mode, Load::Sibling | Load::Projected))
            || st.deps.iter().enumerate().any(|(i, other)| i != n && other.place == key) { continue; }
        let mut def = None;
        for (i, o) in cfg.ops.iter().enumerate() {
            if o.kind == SC_SWAP && (root_key(cfg, o.src) == key || root_key(cfg, o.place) == key) {
                continue 'candidate;
            }
            if addressed && slot_borrow(cfg, *o, key) { continue 'candidate; }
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
        if load.kind != SC_COPY || load.dst != src || load.span != d.origin || place_key(cfg, load.place) != d.target
            || cfg.places[load.place as usize].projection_len != 1 { continue; }
        let Some(read) = expr_ty(c, load.origin_expr) else { continue };
        if matches!(mode, Load::Sibling) {
            let (Ty::Ptr { inner, .. }, Ty::Ptr { inner: written, .. }) =
                (c.types.get(read), c.types.get(ty)) else { continue };
            if d.address || !matches!(c.types.get(*inner), Ty::Struct(_))
                || direct_field_base(c, cfg, load.origin_expr, d.target).is_none()
                || contains(c, *inner, *written, &mut 512, None) { continue; }
        } else if read != ty
            || !indexed && (d.address || direct_field_base(c, cfg, load.origin_expr, target).is_none()) {
            continue;
        }
        saved.push(key);
    }
    saved
}
