//! Recover a single close receiver from local indexed storage in the entry block.
use super::*;
use crate::check::scfg::summary::{VecOp, direct_call_id, vec_op};
use crate::types::TyId;

// Bound the work per indexed close in generated and heavily unrolled functions.
const MAX_OPS: usize = 128;

#[derive(Clone, Copy)]
struct View {
    array: u64,
    start: u64,
    len: u64,
}

struct Binding {
    local: u64,
    view: View,
    literal: Option<ExprId>,
}

struct Write {
    array: u64,
    index: u64,
    value: ExprId,
}

fn local(c: &Checked, cfg: &Scfg, id: ExprId) -> Option<u64> {
    if !matches!(c.program.arena.get_expr(id).0, Expr::Ident(_))
        || !matches!(c.expr_res.get(&id), Some(ExprRes::Local(_))) {
        return None;
    }
    let place = *cfg.expr_places.get(&id.0)?;
    let key = root_key(cfg, place);
    (root_kind(key) == SC_ROOT_LOCAL).then_some(key)
}

fn number(c: &Checked, id: ExprId) -> Option<u64> {
    match *c.program.arena.get_expr(id).0 { Expr::Int(value) => Some(value), _ => None }
}

fn view(c: &Checked, cfg: &Scfg, bindings: &[Binding], id: ExprId, elem: TyId) -> Option<View> {
    let key = local(c, cfg, id)?;
    let b = bindings.iter().find(|b| b.local == key)?;
    match *c.types.get(c.ty_of(id)) {
        Ty::Array { inner, len } if elem == inner && b.literal.is_some() && len == b.view.len => Some(b.view),
        Ty::Slice { inner, .. } if elem == inner && b.literal.is_none() => Some(b.view),
        _ => None,
    }
}

fn binding(c: &Checked, cfg: &Scfg, bindings: &[Binding], dst: u64, id: ExprId, elem: TyId) -> Option<Binding> {
    let expr = c.program.arena.get_expr(id).0;
    let ty = c.types.get(c.ty_of(id));
    let (v, literal) = match (expr, ty) {
        (Expr::ArrayLit(items), Ty::Array { inner, len }) if elem == *inner && *len == items.len() as u64 => {
            (View { array: dst, start: 0, len: *len }, Some(id))
        }
        (Expr::Ident(_), Ty::Slice { inner, .. }) if elem == *inner => (view(c, cfg, bindings, id, elem)?, None),
        (Expr::Slice { base, start, end }, Ty::Slice { inner, .. }) if elem == *inner => {
            let v = view(c, cfg, bindings, *base, elem)?;
            let start = match start { Some(id) => number(c, *id)?, None => 0 };
            let end = match end { Some(id) => number(c, *id)?, None => v.len };
            if start > end || end > v.len { return None; }
            (View { start: v.start + start, len: end - start, ..v }, None)
        }
        _ => return None,
    };
    Some(Binding { local: dst, view: v, literal })
}

fn index(c: &Checked, cfg: &Scfg, pid: u32) -> Option<(ExprId, ExprId, u64)> {
    let p = cfg.places.get(pid as usize)?;
    if p.root_kind != SC_ROOT_LOCAL || p.projection_len != 1 { return None; }
    let pr = cfg.projections.get(p.projection_start as usize)?;
    if pr.kind != SC_PROJ_INDEX { return None; }
    let id = ExprId(pr.origin_expr);
    let (Expr::Index { base, idx, .. }, _) = c.program.arena.exprs.get(id.0 as usize)? else { return None };
    if idx.0 != pr.value || local(c, cfg, *base)? != root_key(cfg, pid) { return None; }
    Some((id, *base, number(c, *idx)?))
}

fn clear(bindings: &mut Vec<Binding>, writes: &mut Vec<Write>, key: u64) {
    bindings.retain(|b| b.local != key && b.view.array != key);
    writes.retain(|w| w.array != key);
}

fn slot(c: &Checked, cfg: &Scfg, ops: &[ScfgOp], base: ExprId, at: u64, elem: TyId) -> Option<ExprId> {
    let mut bindings = Vec::new();
    let mut writes = Vec::new();
    for &op in ops {
        if op.block != cfg.entry { return None; }
        match op.kind {
            SC_COPY | SC_BORROW if op.dst == SC_NO || root_kind(root_key(cfg, op.dst)) == SC_ROOT_TEMP => {}
            SC_CHECK_SEND | SC_CHECK_CLOSURE_RETURN => {}
            SC_ASSIGN | SC_MOVE => {
                // A replacement or discard can run a close body.
                if op.kind == SC_MOVE {
                    if op.target != 0 && op.target != SC_NO { return None; }
                    if let Some(src) = cfg.places.get(op.src as usize) && src.root_kind == SC_ROOT_LOCAL {
                        if src.projection_len != 0 { return None; }
                        clear(&mut bindings, &mut writes, root_key(cfg, op.src));
                    }
                }
                let dst = cfg.places.get(op.dst as usize)?;
                if dst.root_kind == SC_ROOT_TEMP {
                    if dst.projection_len != 0 { return None; }
                    continue;
                }
                if dst.root_kind != SC_ROOT_LOCAL { return None; }
                let value = ExprId(op.origin_expr);
                if dst.projection_len == 0 {
                    let key = root_key(cfg, op.dst);
                    let b = if op.kind == SC_ASSIGN && op.subkind == 1 && op.flags == 0
                        && op.origin_expr != SC_NO {
                        binding(c, cfg, &bindings, key, value, elem)
                    } else { None };
                    clear(&mut bindings, &mut writes, key);
                    bindings.extend(b);
                } else {
                    if op.kind != SC_ASSIGN || op.subkind != 1 || op.flags != 0 || op.origin_expr == SC_NO {
                        return None;
                    }
                    let (_, base, at) = index(c, cfg, op.dst)?;
                    let v = view(c, cfg, &bindings, base, elem)?;
                    if at >= v.len { return None; }
                    writes.push(Write { array: v.array, index: v.start + at, value });
                }
            }
            _ => return None,
        }
    }
    let v = view(c, cfg, &bindings, base, elem)?;
    if at >= v.len { return None; }
    let at = v.start + at;
    let literal = bindings.iter().find(|b| b.local == v.array)?.literal?;
    if let Some(w) = writes.iter().rev().find(|w| w.array == v.array && w.index == at) {
        return Some(w.value);
    }
    let Expr::ArrayLit(items) = c.program.arena.get_expr(literal).0 else { return None };
    items.get(at as usize).copied()
}

// Only pushes into a fresh local establish positions. Stop at a possible
// replacement, element write, or borrow of the vector.
fn vector_slot(c: &Checked, cfg: &Scfg, ops: &[ScfgOp], root: u64, at: u64) -> Option<ExprId> {
    let operation = |id| direct_call_id(c, id).map(|fid| vec_op(c, &c.fns[fid as usize]));
    let mut active = false;
    let mut n = 0;
    let mut value = None;
    for op in ops {
        if op.block != cfg.entry { return None; }
        if root_key(cfg, op.dst) == root {
            if active || op.kind != SC_MOVE || cfg.places[op.dst as usize].projection_len != 0
                || operation(op.origin_expr) != Some(VecOp::Fresh) { return None; }
            active = true;
        } else if active {
            match op.kind {
                SC_CALL => {
                    if place_key(cfg, op.place) != root || operation(op.origin_expr) != Some(VecOp::Push) {
                        return None;
                    }
                    let expr = c.program.arena.get_expr(ExprId(op.origin_expr)).0;
                    let Expr::Call { args, .. } = expr else { return None };
                    let [arg] = args.as_slice() else { return None };
                    if n == at { value = Some(arg.value); }
                    n += 1;
                }
                SC_CLOSE | SC_DROP | SC_SWAP | SC_TRUST => return None,
                SC_MOVE if root_key(cfg, op.src) == root => return None,
                SC_BORROW if root_key(cfg, op.place) == root => return None,
                _ => {}
            }
        }
    }
    value
}

// A pushed pointer remains a loan on the table when its position is unknown.
pub(super) fn pointer_targets(c: &Checked, st: &State, table: u64, subject: ExprId) -> Option<Vec<u64>> {
    let Expr::Index { base, .. } = *c.program.arena.get_expr(subject).0 else { return None };
    let (_, false, elem) = c.vec_buf_elem(c.ty_of(base))? else { return None };
    if c.ty_of(subject) != elem || !matches!(c.types.get(elem), Ty::Ptr { .. }) { return None; }
    let mut keys = Vec::new();
    for d in &st.deps {
        if d.place == table && d.closes_target() && d.storage.is_none() && d.target != table
            && !keys.contains(&d.target) { keys.push(d.target); }
    }
    (!keys.is_empty()).then_some(keys)
}

pub(super) fn owner(c: &Checked, cfg: &Scfg, current_op: u32, op: ScfgOp, subject: ExprId) -> Option<u64> {
    if op.block != cfg.entry || current_op == 0 || current_op as usize > MAX_OPS { return None; }
    let (id, base, at) = index(c, cfg, op.place)?;
    if id != subject { return None; }
    let elem = c.ty_of(subject);
    let Ty::Ptr { inner, is_const: false } = *c.types.get(elem) else { return None };
    if !matches!(c.types.get(inner), Ty::Struct(_) | Ty::Enum(_)) { return None; }
    let ops = cfg.ops.get(..current_op as usize - 1)?;
    let ty = c.ty_of(base);
    let value = match *c.types.get(ty) {
        Ty::Array { inner, .. } | Ty::Slice { inner, .. } if inner == elem => slot(c, cfg, ops, base, at, elem)?,
        _ if matches!(c.vec_buf_elem(ty), Some((_, false, t)) if t == elem) =>
            vector_slot(c, cfg, ops, root_key(cfg, op.place), at)?,
        _ => return None,
    };
    let Expr::AddrOf(target) = *c.program.arena.get_expr(value).0 else { return None };
    if c.ty_of(target) != inner { return None; }
    local(c, cfg, target)
}
