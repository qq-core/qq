//! Address and lifetime of a borrowed element in an owned vector.
use super::*;
use crate::ast::{AssignOp, Stmt};
use crate::check::safety_util::std_short_name;
use crate::types::TyId;

fn length_of(key: u64) -> Option<u64> {
    let tag = field_tag(key);
    if key & (1 << 52) != 0 || tag == 0 || last_field(tag) != 0 { return None; }
    Some(compose_field(root_only(key) | (parent_tag(tag) << 24), 1))
}

fn region_length(d: Dep) -> Option<u64> {
    if d.kind != 1 || !d.address || !d.conditional || d.epoch || d.storage.is_some() { return None; }
    length_of(d.target)
}

// Preserve the region loan when a later borrow selects the loaded storage.
pub(in super::super) fn load_source(st: &State, d: Dep) -> bool {
    region_length(d).is_some_and(|len| st.deps.iter().any(|a| a.place == d.place && a.epoch && a.target == len))
}

fn close_place(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId) -> Option<u64> {
    if st.trust != 0 || st.saturated { return None; }
    let place = match *c.program.arena.get_expr(id).0 {
        Expr::Deref(base) if matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. }) => expr_key(c, cfg, base, 0),
        _ if matches!(c.types.get(c.ty_of(id)), Ty::Ptr { .. }) => place_key(cfg, pid),
        _ => return None,
    };
    (place != u64::MAX).then_some(place)
}

pub(in super::super) fn close_owner(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId) -> Option<u64> {
    let place = close_place(c, cfg, st, pid, id)?;
    let mut owners = st.deps.iter().filter(|d| d.place == place && root_kind(d.target) == SC_ROOT_LOCAL
        && load_source(st, **d)).map(|d| root_only(d.target));
    let owner = owners.next()?;
    owners.all(|key| key == owner).then_some(owner)
}

// Only recorded local regions can justify skipping effects of an ambiguous close.
pub(in super::super) fn multiple_close_owners(c: &Checked, cfg: &Scfg, st: &State, pid: u32, id: ExprId) -> bool {
    let Some(place) = close_place(c, cfg, st, pid, id) else { return false; };
    let mut owner = None;
    let mut multiple = false;
    for &d in st.deps.iter().filter(|d| d.place == place && d.physical()) {
        if selected(st, d, place, place).is_none() { return false; }
        let root = root_only(d.target);
        multiple |= owner.is_some_and(|other| other != root);
        owner = Some(root);
    }
    multiple
}

pub(in super::super) fn identity_reborrow(c: &Checked, cfg: &Scfg, op: ScfgOp, source: u64) -> bool {
    let Some(p) = cfg.places.get(op.place as usize) else { return false; };
    if p.projection_len != 1 || cfg.projections[p.projection_start as usize].kind != SC_PROJ_DEREF { return false; }
    let Some((Expr::AddrOf(inner), _)) = c.program.arena.exprs.get(op.origin_expr as usize) else { return false; };
    let Expr::Deref(ptr) = *c.program.arena.get_expr(*inner).0 else { return false; };
    matches!(c.program.arena.get_expr(ptr).0, Expr::Ident(_))
        && matches!(c.types.get(c.ty_of(ptr)), Ty::Ptr { .. }) && expr_key(c, cfg, ptr, 0) == source
}

fn valid_owner(st: &State, owner: u64) -> bool {
    (compose_field(owner, 0) | compose_field(owner, 1)) & (1 << 52) == 0
        && !st.deps.iter().any(|d| overlap(d.place, owner))
}

fn inline_base(c: &Checked, mut expr: ExprId) -> Option<ExprId> {
    while let Expr::Field { base, .. } = *c.program.arena.get_expr(expr).0 {
        if matches!(c.types.get(c.ty_of(expr)), Ty::Ptr { .. }) { return None; }
        expr = base;
    }
    matches!(c.program.arena.get_expr(expr).0, Expr::Ident(_)).then_some(expr)
}

// Verify the two expressions that initialize this pointer. A returned-borrow
// mask alone can name the source of a view without naming the exact address.
fn direct_choice(c: &Checked, cfg: &Scfg, st: &State, id: ExprId, key: u64) -> Option<(u64, ScfgSpan)> {
    if key != root_only(key) || st.is_addressed(key) || inline_base(c, id)? != id { return None; }
    let mut initializer = None;
    for op in &cfg.ops {
        if op.kind == SC_SWAP && (root_key(cfg, op.place) == key || root_key(cfg, op.src) == key) { return None; }
        if root_key(cfg, op.dst) != key || !matches!(op.kind,
            SC_ASSIGN | SC_COPY | SC_MOVE | SC_BORROW | SC_CALL | SC_UNINIT) { continue; }
        if initializer.is_some() || place_key(cfg, op.dst) != key
            || !(op.kind == SC_ASSIGN && op.subkind == op_code(AssignOp::Set) && op.flags == 0
                || op.kind == SC_COPY && op.subkind == 0 && op.flags == 0 && op.place == SC_NO) { return None; }
        initializer = Some(ExprId(op.origin_expr));
    }
    let rhs = initializer?;
    let arena = &c.program.arena;
    let (Expr::IfExpr { cond_bind: None, then_body, elifs, else_body, .. }, _) = arena.exprs.get(rhs.0 as usize)? else { return None; };
    let ([left], [right], []) = (then_body.as_slice(), else_body.as_slice(), elifs.as_slice()) else { return None; };
    let (Stmt::Expr(left), Stmt::Expr(right)) = (arena.get_stmt(*left).0, arena.get_stmt(*right).0) else { return None; };
    let (address, allocation, target) = match (arena.get_expr(*left).0, arena.get_expr(*right).0) {
        (Expr::AddrOf(target), Expr::Call { .. }) => (*left, *right, *target),
        (Expr::Call { .. }, Expr::AddrOf(target)) => (*right, *left, *target),
        _ => return None,
    };
    if c.ty_of(address) != c.ty_of(id) || c.ty_of(allocation) != c.ty_of(id) { return None; }
    let target_ty = c.ty_of(target);
    let (_, false, _) = c.vec_buf_elem(target_ty)? else { return None; };
    let root = inline_base(c, target)?;
    if matches!(c.types.get(c.ty_of(root)), Ty::Ptr { .. })
        || !matches!(c.expr_res.get(&root), Some(ExprRes::Local(_))) { return None; }
    let owner = expr_key(c, cfg, target, 0);
    if root_kind(owner) != SC_ROOT_LOCAL || !valid_owner(st, owner) { return None; }
    let mut exact = None;
    let mut region = false;
    for op in &cfg.ops {
        if op.kind == SC_BORROW && op.origin_expr == address.0 && place_key(cfg, op.place) == owner {
            if exact.is_some() { return None; }
            exact = Some(op.span);
        }
        if op.kind == SC_CALL && op.origin_expr == allocation.0
            && accessor(c, direct_call_id(c, allocation.0), receiver(c, *op)).is_some_and(|(_, elem)| elem == target_ty) {
            region = true;
        }
    }
    if !region { return None; }
    Some((owner, exact?))
}

fn selected(st: &State, d: Dep, key: u64, root: u64) -> Option<u64> {
    if d.place != root || d.generation != 0 || root_kind(d.target) != SC_ROOT_LOCAL { return None; }
    let len = region_length(d)?;
    if !st.deps.iter().any(|a| a.place == root && a.epoch && a.generation == 0 && a.target == len) { return None; }
    copy_dep_place(key, d.target, root)
}

fn attach(st: &mut State, dst: u64, owner: u64, origin: ScfgSpan) {
    // All indices share this region. It cannot prove a definite store.
    let _ = add_dep(st, Dep { place: dst, target: compose_field(owner, 0), origin, kind: 1, address: true, conditional: true, ..Dep::default() });
    let _ = add_dep(st, Dep { place: dst, target: compose_field(owner, 1), origin, epoch: true, ..Dep::default() });
}

pub(super) fn accessor(c: &Checked, callee: Option<u32>, recv: Option<ExprId>) -> Option<(bool, TyId)> {
    let f = c.fns.get(callee? as usize)?;
    let (sid, pointer, elem) = c.vec_buf_elem(c.ty_of(recv?))?;
    (f.recv == Some(sid) && f.module == c.types.structs[sid.0 as usize].module
        && matches!(f.name.split('$').next(), Some("at" | "at_mut" | "ref" | "ref_mut"))
        && std_short_name(&c.program.modules, f.module) == Some("vec")).then_some((pointer, elem))
}

pub(super) fn returned(c: &Checked, cfg: &Scfg, st: &mut State, op: ScfgOp, callee: Option<u32>,
                       recv: Option<ExprId>, dst: u64) -> bool {
    if st.saturated || st.trust != 0 { return false; }
    let Some((pointer, elem)) = accessor(c, callee, recv) else { return false; };
    let Some(id) = recv else { return false; };
    if c.types.layout(elem).size == 0 { return false; }
    let Some(ty) = expr_ty(c, op.origin_expr) else { return false; };
    if !matches!(c.types.get(c.types.unwrap_opts(ty)), Ty::Ptr { inner, .. } if *inner == elem) { return false; }
    let (receiver, key, explicit) = match *c.program.arena.get_expr(id).0 {
        Expr::Deref(inner) if matches!(c.program.arena.get_expr(inner).0, Expr::Ident(_))
            && matches!(c.types.get(c.ty_of(inner)), Ty::Ptr { .. }) => (inner, expr_key(c, cfg, inner, 0), true),
        _ => (id, place_key(cfg, op.place), false),
    };
    if root_kind(key) != SC_ROOT_LOCAL || key & (1 << 52) != 0 || expr_key(c, cfg, receiver, 0) != key { return false; }
    let Some(base) = inline_base(c, receiver) else { return false; };
    let indirect = explicit || pointer || matches!(c.types.get(c.ty_of(base)), Ty::Ptr { .. });
    if !indirect {
        if !valid_owner(st, key) { return false; }
        attach(st, dst, key, op.span);
        let _ = add_dep(st, Dep { place: dst, target: root_only(key), origin: op.span, kind: 3, address: true, ..Dep::default() });
        return true;
    }
    let root = root_only(key);
    let mut found_region = false;
    let mut direct = None;
    // Keep every possible region and prove any direct receiver separately.
    for d in st.source_deps(root).filter(|d| d.physical()) {
        if selected(st, *d, key, root).is_some_and(|owner| valid_owner(st, owner)) {
            found_region = true;
        } else if direct.is_none() && d.place == root && d.kind == 1 && d.address && d.conditional
            && d.generation == 0 && !d.carried && d.storage.is_none() {
            direct = Some(*d);
        } else { return false; }
    }
    if !found_region { return false; }
    let direct = match direct {
        Some(d) if direct_choice(c, cfg, st, receiver, key) == Some((d.target, d.origin)) => Some(d.target),
        Some(_) => return false,
        None => None,
    };
    for i in 0..st.deps.len() {
        let d = st.deps[i];
        if d.place != root { continue; }
        if d.physical() {
            if direct == Some(d.target) {
                attach(st, dst, d.target, op.span);
                let _ = add_dep(st, Dep { place: dst, kind: 3, ..d });
            } else if let Some(owner) = copy_dep_place(key, d.target, root) { attach(st, dst, owner, op.span); }
        } else { let _ = add_dep(st, Dep { place: dst, ..d }); }
    }
    true
}
